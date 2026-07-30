"""
Per-room entry gate (home3d) — generalizes the library/office session
pattern to ANY room scope.

When a room has a PIN set (Settings -> Per-Room PIN, scope room:<room>),
opening that room requires unlocking it once per session: the room page
shows a PIN gate, the operator enters the room PIN, and a signed,
scope-bound, expiring session cookie is issued. Subsequent visits to that
room in the session pass without re-prompting until the cookie expires.

When a room has NO PIN set, the gate is OPEN (no-op) — the operator's
choice to live un-gated.

Shares the MAC key with office/library sessions (one rotation point in the
recovery ceremony), separate cookie name per room so locking one room
doesn't lock the others. The room PIN itself is verified by the pin module
(argon2); this module only mints/checks the post-unlock session cookie.
"""
from __future__ import annotations

import base64
import hmac
import json
from datetime import datetime, timedelta, timezone

from app.office_session import _hmac as _base_hmac, DEFAULT_LIFETIME_HOURS

# homev2g: room cookies are PER-BOOT. The MAC key persists on disk (one
# rotation point), so an 8-hour cookie was outliving server restarts and
# the office door never asked again — "no PIN on start." Mixing a boot
# nonce into the room MAC makes every room cookie die with the process:
# every launch is a locked launch. (Office/library session machinery
# elsewhere is untouched.)
import secrets as _secrets
_BOOT_NONCE = _secrets.token_bytes(16)


def _hmac(data: bytes) -> str:
    return _base_hmac(data + _BOOT_NONCE)


# Rooms that can be gated (must match the Per-Room PIN scopes).
# home3d: 'settings' is included — Settings is gated at the master level
# (like the chain), via room:settings.
GATEABLE_ROOMS = ("office", "library", "vault", "comms", "media", "paul", "settings")
# homev2e: "office" registered — it was missing, so (a) the overlay unlock
# 404'd "unknown room" and (b) room_entry_allowed returned True for it,
# letting F5 walk straight to the dashboard. One missing word, two bugs.


def _cookie_name(room: str) -> str:
    return f"home_room_{room}_session"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def issue_cookie(room: str) -> str:
    """Mint a signed session cookie for room:<room> after a successful PIN
    check. Scope-bound + expiring; same MAC key as office/library."""
    now = _now()
    payload = {
        "scope": f"room:{room}",
        "issued": _iso(now),
        "exp": _iso(now + timedelta(hours=DEFAULT_LIFETIME_HOURS)),
    }
    pj = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    b64 = base64.urlsafe_b64encode(pj.encode()).decode("ascii").rstrip("=")
    return f"{b64}.{_hmac(pj.encode())}"


def verify_cookie(room: str, cookie_value: str) -> bool:
    if not cookie_value or "." not in cookie_value:
        return False
    try:
        b64, sig = cookie_value.rsplit(".", 1)
        pad = "=" * (-len(b64) % 4)
        pj = base64.urlsafe_b64decode(b64 + pad).decode()
    except Exception:
        return False
    if not hmac.compare_digest(sig, _hmac(pj.encode())):
        return False
    try:
        payload = json.loads(pj)
    except Exception:
        return False
    if payload.get("scope") != f"room:{room}":
        return False
    try:
        exp = datetime.fromisoformat(payload.get("exp", ""))
    except (ValueError, TypeError):
        return False
    return _now() <= exp


def room_is_gated(room: str) -> bool:
    """True if this room has a PIN set (so entry requires unlock).
    home3d: 'settings' is gated whenever the HOME master PIN exists -- it's
    a master-level gate (like the chain), not a separate room PIN."""
    try:
        from app import db, pin
        scope = "home" if room == "settings" else f"room:{room}"
        with db.connect() as conn:
            return pin.is_set(conn, scope)
    except Exception:
        return False


def room_entry_allowed(room: str, request) -> bool:
    """The gate: entry is allowed if the room isn't gated, OR a valid
    room-session cookie is present. (The home unlock is checked separately
    by the existing flow; this is the additional per-room layer.)"""
    if room not in GATEABLE_ROOMS:
        return True
    if not room_is_gated(room):
        return True  # no PIN set -> open
    cookie = request.cookies.get(_cookie_name(room))
    return bool(cookie and verify_cookie(room, cookie))


def cookie_name(room: str) -> str:
    return _cookie_name(room)
