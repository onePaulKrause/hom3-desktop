"""
Office session — browser-level entry gate for the LLM Ops UI.

Per home0g operator request: the room:office PIN now gates browser access
to the LLM Ops console itself, not just destructive actions.

Two-tier auth model (locked in home0g):
  Layer 1: room:office PIN at /login → browser session cookie
           Gates all HTML pages. Anyone with browser access to 127.0.0.1
           cannot see Paulie data, projects, secrets, etc. without
           knowing the office PIN.
  Layer 2: home PIN unlock in Logbook Shelf → chain emit live
           Gates signed chain events for high-stakes transactions.
  Layer 3: room:office PIN re-prompted for destructive actions
           Already exists (api_system_kill, shutdown, etc.). Unchanged.

Cookie design:
  Name:     home_office_session
  Value:    base64(JSON({"issued": iso_ts, "exp": iso_ts}) + "." + HMAC)
  HttpOnly: True (browser JS can't read it)
  SameSite: Strict (no CSRF)
  Path:     /
  Lifetime: 4 hours from issue (configurable via OFFICE_SESSION_HOURS env)

HMAC key:
  Derived from a per-install secret stored encrypted at data/office-session.key.
  Generated lazily on first use; encrypted with same Argon2id(home_pin)
  pattern as the device sub-key — BUT since we need to verify cookies
  without prompting for home_pin on every request, the actual MAC key
  is a per-install random secret stored in plain at data/office-session.mac.
  Threat model: a local attacker who can read data/ can forge any cookie
  anyway (they can also read the device key blob), so file-level secrecy
  is the right ceiling here.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


COOKIE_NAME = "home_office_session"
DEFAULT_LIFETIME_HOURS = 4
MAC_KEY_FILENAME = "office-session.mac"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _parse_iso(s: str) -> datetime | None:
    try:
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def _data_dir() -> Path:
    """Resolve the data directory.  Matches db.py / keystore.py convention."""
    p = os.environ.get("LLM_OPS_DATA_DIR")
    if p:
        return Path(p)
    return Path("data")


def _mac_key_path() -> Path:
    return _data_dir() / MAC_KEY_FILENAME


def _load_or_create_mac_key() -> bytes:
    """Load the per-install MAC key, creating it if absent.

    home0h hardening (per Overwatch close-out review):
    - File under 32 bytes triggers fail-closed RuntimeError, not silent
      regeneration. A partial-write crash would otherwise produce an
      empty/short HMAC key — all cookies signed with such a key would
      be trivially forgeable.
    - Initial write uses temp-then-rename so a crash during write either
      leaves no file (next start regenerates correctly) or a complete
      file (next start uses the real key). Eliminates the partial-write
      window entirely.

    Recovery from corruption: operator deletes the file (or runs
    scripts/lock.ps1 -OfficeOnly) and gets a fresh key on next start.
    All prior cookies become invalid by design — same as lock semantics.

    File is created with 0o600 perms where the OS supports it.
    """
    path = _mac_key_path()
    if path.exists():
        data = path.read_bytes()
        if len(data) < 32:
            raise RuntimeError(
                f"MAC key file {path} is corrupted "
                f"(expected 32 bytes, got {len(data)}). "
                f"Delete the file (or run scripts/lock.ps1 -OfficeOnly) "
                f"to regenerate; all existing browser cookies will be "
                f"invalidated by design."
            )
        return data
    # Generate fresh 32-byte random key, atomic write
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    tmp = path.with_suffix(".mac.tmp")
    tmp.write_bytes(key)
    try:
        os.chmod(tmp, 0o600)
    except (OSError, NotImplementedError):
        pass  # Windows or non-POSIX filesystem
    tmp.replace(path)  # atomic on POSIX; near-atomic on Windows
    return key


def _hmac(payload: bytes) -> str:
    key = _load_or_create_mac_key()
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# Cookie issue + verify
# ---------------------------------------------------------------------------

@dataclass
class OfficeSession:
    issued_at: datetime
    expires_at: datetime
    valid: bool = True
    error: str = ""


def _lifetime_hours() -> int:
    val = os.environ.get("OFFICE_SESSION_HOURS", "")
    try:
        return max(1, int(val))
    except ValueError:
        return DEFAULT_LIFETIME_HOURS


def issue_cookie() -> str:
    """Issue a fresh signed cookie value for the office session.

    Caller should set this as the value of COOKIE_NAME on the response
    with HttpOnly=True, SameSite=Strict.
    """
    now = _now()
    payload = {
        "issued": _iso(now),
        "exp": _iso(now + timedelta(hours=_lifetime_hours())),
    }
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    payload_b64 = base64.urlsafe_b64encode(payload_json.encode("utf-8")).decode("ascii").rstrip("=")
    sig = _hmac(payload_json.encode("utf-8"))
    return f"{payload_b64}.{sig}"


def verify_cookie(cookie_value: str) -> OfficeSession:
    """Verify a cookie value.  Returns OfficeSession with valid=True on
    success, valid=False with error message on any failure."""
    if not cookie_value or "." not in cookie_value:
        return OfficeSession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="malformed",
        )
    try:
        payload_b64, sig = cookie_value.rsplit(".", 1)
        # Re-pad base64 if needed
        padding = 4 - (len(payload_b64) % 4)
        if padding != 4:
            payload_b64_padded = payload_b64 + ("=" * padding)
        else:
            payload_b64_padded = payload_b64
        payload_json = base64.urlsafe_b64decode(payload_b64_padded).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return OfficeSession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="malformed",
        )

    expected_sig = _hmac(payload_json.encode("utf-8"))
    if not hmac.compare_digest(sig, expected_sig):
        return OfficeSession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="bad_signature",
        )

    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError:
        return OfficeSession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="bad_payload",
        )

    issued_at = _parse_iso(payload.get("issued", ""))
    expires_at = _parse_iso(payload.get("exp", ""))
    if not issued_at or not expires_at:
        return OfficeSession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="bad_timestamps",
        )

    if _now() > expires_at:
        return OfficeSession(
            issued_at=issued_at, expires_at=expires_at,
            valid=False, error="expired",
        )

    return OfficeSession(
        issued_at=issued_at, expires_at=expires_at,
        valid=True, error="",
    )


def is_authenticated(request) -> bool:
    """Convenience: check whether the request bears a valid office cookie."""
    cookie = request.cookies.get(COOKIE_NAME)
    if not cookie:
        return False
    return verify_cookie(cookie).valid
