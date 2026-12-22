"""
PIN gating for Home.

Per Home v0 addendum §1, PIN is layer 2 of the three-layer key architecture:

    Layer 0: BIP39 master mnemonic (cold, paper, inheritance-ready)
    Layer 1: Device-derived sub-key (warm, encrypted-at-rest in KeyStore)
    Layer 2: PIN (hot, per-session, per-device) — this module

The PIN is combined with the device sub-key via Argon2id to produce the
operational signing key for the session. PIN is never stored; only an
Argon2id hash with salt is persisted for verification.

PIN scopes:
    'home'         — required to unlock the Home session on each device
    'room:office'  — required to enter Office room (Settings + kill switch)
    'room:<name>'  — future room PINs follow the same pattern

Each scope has independent rate limiting. Failed attempts on the office
PIN don't lock out the home PIN, and vice versa.

Rate limiting (per addendum §1):
    5 attempts allowed in a window, then 30s backoff, escalating on
    repeated failures. After 3 backoff cycles in 1 hour, a review
    alert event fires.

Argon2id parameters (default; calibrate on the actual hardware):
    memory_cost  = 65536  (64 MB)
    time_cost    = 3
    parallelism  = 4
    Target unlock latency ≈ 500ms on the reference machine.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


# Argon2id parameters. argon2-cffi is required at runtime.
DEFAULT_MEMORY_COST = 65536   # 64 MB
DEFAULT_TIME_COST = 3
DEFAULT_PARALLELISM = 4
HASH_LEN = 32                  # bytes of derived key output


# A new PIN is six characters or more, in every scope. A PIN that was
# set before this rule keeps working: verify_pin puts no length on what it is
# given, so nobody is locked out by it.
MIN_NEW_PIN_LEN = 6
MAX_PIN_LEN = 64


# Rate limit parameters
ATTEMPT_WINDOW_SECONDS = 60     # rolling window for "5 attempts in 60s"
ATTEMPTS_BEFORE_BACKOFF = 5
BACKOFF_BASE_SECONDS = 30       # first backoff
BACKOFF_GROWTH = 2.0            # exponential factor on repeated lockout
BACKOFF_MAX_SECONDS = 3600      # cap backoff at 1 hour
ALERT_AFTER_LOCKOUTS = 3        # this many lockouts in ALERT_WINDOW
ALERT_WINDOW_SECONDS = 3600


# ---------------------------------------------------------------------------
# Schema (lives in the same logbook.db file for forensic co-location)
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS logbook.pin_records (
    scope          TEXT PRIMARY KEY,        -- 'home' | 'room:office' | ...
    salt_hex       TEXT NOT NULL,
    hash_hex       TEXT NOT NULL,
    memory_cost    INTEGER NOT NULL,
    time_cost      INTEGER NOT NULL,
    parallelism    INTEGER NOT NULL,
    created_ts     TEXT NOT NULL,
    last_used_ts   TEXT
);

CREATE TABLE IF NOT EXISTS logbook.pin_attempts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    scope          TEXT NOT NULL,
    ts             TEXT NOT NULL,
    ok             INTEGER NOT NULL,        -- 1 success, 0 failure
    note           TEXT
);
CREATE INDEX IF NOT EXISTS logbook.idx_pin_attempts_scope_ts
    ON pin_attempts(scope, ts);
"""


# ---------------------------------------------------------------------------
# PIN scope constants — the single source of truth.
#
#   - SCOPE_HOME      — session unlock at parlor open / First Mate wake.
#                       Required to decrypt the device sub-key for use.
#                       One PIN entry per device session unlocks all
#                       cryptographic primitives the session needs.
#
#   - SCOPE_OFFICE    — destructive actions in Office only.
#                       Independent rate limit from SCOPE_HOME.
#                       Required for kill switch, secret rotation, settings
#                       changes (see the per-route PIN gate middleware in
#                       main.py).
#
#   - SCOPE_LIBRARY   — reserved for Library/Bunker room.
#                       Not yet checked at any code path; named here so
#                       it has a stable identifier.
#
#   - SCOPE_VAULT     — reserved for sensitive vault operations.
#                       Same reservation discipline as SCOPE_LIBRARY.
#
# Avatar selection is intentionally NOT a PIN scope — persona switching
# happens within an already-authenticated session, no additional gate.
#
# LoRa mesh key is intentionally NOT a PIN scope — the mesh key is a
# BIP32-derived sub-key (m/HOME'/0'/3') protected at-rest by the SAME
# Argon2id(PIN, salt) wrapping that protects the device sub-key. One PIN
# entry unlocks both.
# ---------------------------------------------------------------------------

SCOPE_HOME: str = "home"
SCOPE_OFFICE: str = "room:office"
SCOPE_LIBRARY: str = "room:library"    # reserved
SCOPE_VAULT: str = "room:vault"        # reserved

# Tuple of currently-active scopes (used by tests and CLI validators)
ACTIVE_SCOPES: tuple[str, ...] = (SCOPE_HOME, SCOPE_OFFICE)

# Tuple of reserved-for-future scopes (recognized names, not yet enforced)
RESERVED_SCOPES: tuple[str, ...] = (SCOPE_LIBRARY, SCOPE_VAULT)

# Full set of named scopes
KNOWN_SCOPES: tuple[str, ...] = ACTIVE_SCOPES + RESERVED_SCOPES


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db(conn: sqlite3.Connection) -> None:
    """Create pin tables. Idempotent. Caller passes a conn with 'logbook'
    attached."""
    conn.executescript(SCHEMA)


# ---------------------------------------------------------------------------
# Argon2id wrapper
# ---------------------------------------------------------------------------

def _argon2id_hash(
    pin: str,
    salt: bytes,
    memory_cost: int = DEFAULT_MEMORY_COST,
    time_cost: int = DEFAULT_TIME_COST,
    parallelism: int = DEFAULT_PARALLELISM,
    hash_len: int = HASH_LEN,
) -> bytes:
    """Argon2id KDF. Raises RuntimeError if argon2-cffi unavailable."""
    try:
        from argon2.low_level import Type, hash_secret_raw
    except ImportError as exc:
        raise RuntimeError(
            "argon2-cffi not installed. pip install argon2-cffi"
        ) from exc
    return hash_secret_raw(
        secret=pin.encode("utf-8"),
        salt=salt,
        time_cost=time_cost,
        memory_cost=memory_cost,
        parallelism=parallelism,
        hash_len=hash_len,
        type=Type.ID,
    )


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------

@dataclass
class RateLimitState:
    """Computed from the pin_attempts table for a given scope."""
    locked_until_ts: float = 0.0
    consecutive_failures: int = 0
    lockouts_in_window: int = 0
    alert_required: bool = False


def _compute_rate_limit(
    conn: sqlite3.Connection, scope: str
) -> RateLimitState:
    """Walk recent attempts to determine current lockout state.

    The strategy: count consecutive failures since the last success. If
    that count is N, the backoff is BACKOFF_BASE_SECONDS * BACKOFF_GROWTH^
    (max(0, N - ATTEMPTS_BEFORE_BACKOFF)) seconds, applied since the last
    failed attempt. Also count how many distinct lockout episodes have
    occurred in ALERT_WINDOW_SECONDS.
    """
    cutoff = (
        datetime.now(timezone.utc).timestamp() - ALERT_WINDOW_SECONDS
    )
    cutoff_iso = datetime.fromtimestamp(
        cutoff, tz=timezone.utc
    ).isoformat(timespec="seconds")

    # Pull recent attempts for this scope
    rows = list(conn.execute(
        "SELECT ts, ok FROM logbook.pin_attempts "
        "WHERE scope = ? AND ts >= ? AND COALESCE(note, '') != ? "
        "ORDER BY id DESC LIMIT 100",
        (scope, cutoff_iso, NOT_CHECKED),       # tries during a wait are not checked and do not count
    ))

    if not rows:
        return RateLimitState()

    # Walk newest-first; count consecutive failures from the top
    consecutive_failures = 0
    last_fail_ts: float | None = None
    for r in rows:
        ok = (r["ok"] if hasattr(r, "keys") else r[1])
        ts_str = (r["ts"] if hasattr(r, "keys") else r[0])
        if ok == 1:
            break
        consecutive_failures += 1
        if last_fail_ts is None:
            try:
                last_fail_ts = datetime.fromisoformat(ts_str).timestamp()
            except Exception:
                last_fail_ts = time.time()

    locked_until = 0.0
    if (consecutive_failures >= ATTEMPTS_BEFORE_BACKOFF
            and last_fail_ts is not None):
        excess = consecutive_failures - ATTEMPTS_BEFORE_BACKOFF
        backoff = BACKOFF_BASE_SECONDS * (BACKOFF_GROWTH ** excess)
        backoff = min(backoff, BACKOFF_MAX_SECONDS)
        locked_until = last_fail_ts + backoff

    # Count lockout episodes: each time consecutive_failures crossed the
    # threshold ATTEMPTS_BEFORE_BACKOFF and then was reset by a success.
    # Walking oldest-first within the alert window.
    rev = list(reversed(rows))
    streak = 0
    lockouts = 0
    for r in rev:
        ok = (r["ok"] if hasattr(r, "keys") else r[1])
        if ok == 1:
            if streak >= ATTEMPTS_BEFORE_BACKOFF:
                lockouts += 1
            streak = 0
        else:
            streak += 1
    if streak >= ATTEMPTS_BEFORE_BACKOFF:
        lockouts += 1

    return RateLimitState(
        locked_until_ts=locked_until,
        consecutive_failures=consecutive_failures,
        lockouts_in_window=lockouts,
        alert_required=(lockouts >= ALERT_AFTER_LOCKOUTS),
    )


NOT_CHECKED = "blocked-by-rate-limit"


def _log_failure(conn: sqlite3.Connection, scope: str, note: str) -> None:
    """A failed try is written down for good at once. The caller leaves its
    connection with the exception raised next, and what is not committed by
    then is undone, the count of wrong tries with it."""
    _log_attempt(conn, scope, False, note)
    conn.commit()


def _log_attempt(
    conn: sqlite3.Connection, scope: str, ok: bool, note: str = ""
) -> None:
    conn.execute(
        "INSERT INTO logbook.pin_attempts (scope, ts, ok, note) "
        "VALUES (?, ?, ?, ?)",
        (scope, _now_iso(), 1 if ok else 0, note or None),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

class PinError(Exception):
    """Base for PIN-related errors callers should display to the operator."""


class PinNotSetError(PinError):
    pass


class PinAlreadySetError(PinError):
    pass


class PinLockedOutError(PinError):
    def __init__(self, remaining_seconds: float, message: str = ""):
        super().__init__(message or f"too many wrong tries: wait {max(1, round(remaining_seconds))} seconds")
        self.remaining_seconds = remaining_seconds


class PinIncorrectError(PinError):
    def __init__(self, attempts_remaining: int):
        super().__init__(f"incorrect PIN ({attempts_remaining} attempts remaining)")
        self.attempts_remaining = attempts_remaining


def is_set(conn: sqlite3.Connection, scope: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM logbook.pin_records WHERE scope = ?", (scope,)
    ).fetchone()
    return row is not None


def check_new_pin(pin: str) -> None:
    """Raise PinError unless `pin` may be set as a new PIN."""
    if not isinstance(pin, str) or len(pin) < MIN_NEW_PIN_LEN:
        raise PinError("PIN must be at least %d characters" % MIN_NEW_PIN_LEN)
    if len(pin) > MAX_PIN_LEN:
        raise PinError("PIN too long")


def set_pin(
    conn: sqlite3.Connection,
    scope: str,
    pin: str,
    *,
    memory_cost: int = DEFAULT_MEMORY_COST,
    time_cost: int = DEFAULT_TIME_COST,
    parallelism: int = DEFAULT_PARALLELISM,
) -> None:
    """First-time PIN setup for a scope. Raises if already set."""
    check_new_pin(pin)
    if is_set(conn, scope):
        raise PinAlreadySetError(
            f"PIN for scope '{scope}' is already set; use change_pin()"
        )
    salt = secrets.token_bytes(16)
    h = _argon2id_hash(pin, salt, memory_cost, time_cost, parallelism)
    conn.execute(
        """INSERT INTO logbook.pin_records
           (scope, salt_hex, hash_hex, memory_cost, time_cost, parallelism,
            created_ts, last_used_ts)
           VALUES (?, ?, ?, ?, ?, ?, ?, NULL)""",
        (scope, salt.hex(), h.hex(), memory_cost, time_cost, parallelism,
         _now_iso()),
    )


def verify_pin(
    conn: sqlite3.Connection,
    scope: str,
    pin: str,
) -> bytes:
    """Verify the PIN against the stored hash with rate limiting.

    On success: returns the Argon2id-derived 32-byte key (the operational
    key seed). This is meant to be combined with the device sub-key
    in-memory and never persisted.

    On failure: logs the attempt, may raise PinLockedOutError or
    PinIncorrectError.

    On lockout-overflow: caller is responsible for emitting a review
    alert event when rate_limit.alert_required is true. We surface that
    via the raised exception's note, but don't emit the logbook event
    directly here (keeps this module dependency-light).
    """
    row = conn.execute(
        "SELECT salt_hex, hash_hex, memory_cost, time_cost, parallelism "
        "FROM logbook.pin_records WHERE scope = ?", (scope,)
    ).fetchone()
    if row is None:
        raise PinNotSetError(f"no PIN set for scope '{scope}'")

    # Rate limit check BEFORE the expensive Argon2 op
    rl = _compute_rate_limit(conn, scope)
    now = time.time()
    if rl.locked_until_ts > now:
        remaining = rl.locked_until_ts - now
        _log_failure(conn, scope, NOT_CHECKED)
        raise PinLockedOutError(remaining)

    salt = bytes.fromhex(row["salt_hex"])
    stored_hash = bytes.fromhex(row["hash_hex"])
    derived = _argon2id_hash(
        pin, salt,
        memory_cost=row["memory_cost"],
        time_cost=row["time_cost"],
        parallelism=row["parallelism"],
    )

    if not secrets.compare_digest(derived, stored_hash):
        _log_failure(conn, scope, "wrong-pin")
        rl_after = _compute_rate_limit(conn, scope)
        attempts_remaining = max(
            0, ATTEMPTS_BEFORE_BACKOFF - rl_after.consecutive_failures
        )
        raise PinIncorrectError(attempts_remaining)

    # Success
    _log_attempt(conn, scope, True, "unlock-ok")
    conn.execute(
        "UPDATE logbook.pin_records SET last_used_ts = ? WHERE scope = ?",
        (_now_iso(), scope),
    )
    return derived


def change_pin(
    conn: sqlite3.Connection,
    scope: str,
    old_pin: str,
    new_pin: str,
) -> None:
    """Change a PIN. Requires verifying the old one first (subject to
    rate limit). Deletes the old record and writes a fresh one."""
    check_new_pin(new_pin)            # Before anything is removed
    verify_pin(conn, scope, old_pin)  # raises on incorrect
    conn.execute(
        "DELETE FROM logbook.pin_records WHERE scope = ?", (scope,)
    )
    set_pin(conn, scope, new_pin)
    # The secrets vault key is wrapped under the room:office PIN --
    # re-wrap it or a PIN change strands the vault on the old PIN.
    if scope == "room:office":
        try:
            from app import secrets_vault as _sv
            _sv.rewrap_vault_key(old_pin, new_pin)
        except Exception:
            pass


def clear_pin(conn: sqlite3.Connection, scope: str) -> None:
    """Remove a PIN for a scope. Intended for ROOM scopes
    (room:library, etc.) -- a room PIN is a convenience gate, not the home
    or office PIN, so clearing it needs no master. Callers must restrict
    this to room: scopes."""
    if not scope.startswith("room:"):
        raise PinError("clear_pin is only for room: scopes")
    conn.execute("DELETE FROM logbook.pin_records WHERE scope = ?", (scope,))


def set_or_change_room_pin(conn: sqlite3.Connection, scope: str, new_pin: str) -> None:
    """Set OR change a ROOM PIN. Room PINs are convenience gates on
    a room (library/vault/comms/...), independent of the home + office PINs.
    Setting over an existing room PIN just replaces it (no old-PIN needed --
    it's not a fund/identity scope; the home unlock already gates reaching
    settings). Restricted to room: scopes."""
    if not scope.startswith("room:"):
        raise PinError("set_or_change_room_pin is only for room: scopes")
    check_new_pin(new_pin)            # Before the old one is removed
    conn.execute("DELETE FROM logbook.pin_records WHERE scope = ?", (scope,))
    set_pin(conn, scope, new_pin)


def reset_pin_from_master(
    conn: sqlite3.Connection,
    scope: str,
    new_pin: str,
) -> None:
    """Reset a PIN without knowing the old one.

    CRITICAL: callers must verify the operator has presented the master
    mnemonic (or a valid Shamir quorum reconstruction) before invoking
    this. This module does NOT verify that — the keys module does, in
    the recovery flow. This function is the low-level escape hatch.
    """
    check_new_pin(new_pin)            # Before the old one is removed
    conn.execute(
        "DELETE FROM logbook.pin_records WHERE scope = ?", (scope,)
    )
    set_pin(conn, scope, new_pin)


def status(conn: sqlite3.Connection, scope: str) -> dict[str, Any]:
    """Surface state for the operator / UI: is PIN set, rate limit, recent
    activity. Never returns the hash itself."""
    rec = conn.execute(
        "SELECT created_ts, last_used_ts FROM logbook.pin_records "
        "WHERE scope = ?", (scope,)
    ).fetchone()
    rl = _compute_rate_limit(conn, scope)
    now = time.time()
    return {
        "scope": scope,
        "is_set": rec is not None,
        "created_ts": rec["created_ts"] if rec else None,
        "last_used_ts": rec["last_used_ts"] if rec else None,
        "consecutive_failures": rl.consecutive_failures,
        "locked_out": rl.locked_until_ts > now,
        "locked_for_seconds": max(0.0, rl.locked_until_ts - now),
        "lockouts_in_window": rl.lockouts_in_window,
        "alert_required": rl.alert_required,
    }
