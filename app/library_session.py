"""
Room: Library session cookie.

home1e: peer to office_session.py. The Library room can optionally be
gated behind its own PIN (`scripts/setup_pin.py --scope room:library`).

Once that PIN is set, browsing /library or hitting any /api/library/*
endpoint additionally requires a valid room:library session cookie.

Design intent: shares the MAC key with office_session (rotation in
ceremony recovery invalidates both) but uses a separate cookie name so
the operator can lock just the Library without losing office access.

When room:library PIN is NOT set, the gate is OPEN (no-op middleware).
This preserves the operator's option to live with Library un-gated until
they decide they want the extra step.
"""
from __future__ import annotations

import base64
import hmac
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.office_session import (
    _load_or_create_mac_key,
    _hmac,
    DEFAULT_LIFETIME_HOURS,
)


COOKIE_NAME = "home_library_session"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _parse_iso(s: str) -> datetime | None:
    try:
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def _lifetime_hours() -> int:
    val = os.environ.get("LIBRARY_SESSION_HOURS", "")
    try:
        return max(1, int(val))
    except ValueError:
        return DEFAULT_LIFETIME_HOURS


@dataclass
class LibrarySession:
    issued_at: datetime
    expires_at: datetime
    valid: bool = True
    error: str = ""


def issue_cookie() -> str:
    """Issue a fresh signed cookie for the room:library scope.

    Uses the same MAC key as the office session — single key rotation
    point. Different cookie NAME means lock/unlock per-room.
    """
    now = _now()
    payload = {
        "scope": "room:library",
        "issued": _iso(now),
        "exp": _iso(now + timedelta(hours=_lifetime_hours())),
    }
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    payload_b64 = base64.urlsafe_b64encode(
        payload_json.encode("utf-8")
    ).decode("ascii").rstrip("=")
    sig = _hmac(payload_json.encode("utf-8"))
    return f"{payload_b64}.{sig}"


def verify_cookie(cookie_value: str) -> LibrarySession:
    if not cookie_value or "." not in cookie_value:
        return LibrarySession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="malformed",
        )
    try:
        payload_b64, sig_given = cookie_value.rsplit(".", 1)
        # Restore padding
        pad = "=" * (-len(payload_b64) % 4)
        payload_json = base64.urlsafe_b64decode(payload_b64 + pad).decode("utf-8")
    except Exception:
        return LibrarySession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="decode failure",
        )

    sig_expected = _hmac(payload_json.encode("utf-8"))
    if not hmac.compare_digest(sig_given, sig_expected):
        return LibrarySession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="bad signature",
        )

    try:
        payload = json.loads(payload_json)
    except Exception:
        return LibrarySession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="bad payload",
        )

    if payload.get("scope") != "room:library":
        return LibrarySession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="wrong scope",
        )

    issued_at = _parse_iso(payload.get("issued", ""))
    expires_at = _parse_iso(payload.get("exp", ""))
    if not issued_at or not expires_at:
        return LibrarySession(
            issued_at=_now(), expires_at=_now(),
            valid=False, error="bad timestamps",
        )
    if _now() > expires_at:
        return LibrarySession(
            issued_at=issued_at, expires_at=expires_at,
            valid=False, error="expired",
        )
    return LibrarySession(
        issued_at=issued_at, expires_at=expires_at,
        valid=True,
    )


def is_authenticated(request) -> bool:
    cookie = request.cookies.get(COOKIE_NAME)
    if not cookie:
        return False
    return verify_cookie(cookie).valid
