"""
ops_chain: bridge between call sites and the Logbook.

PATCH (2026-05-21): the device sub-key is now PIN-encrypted at rest.
ops_chain holds a SESSION SIGNER set once at app launch via unlock_with_pin()
and stays in memory until process exit (or lock_session() is called).

Failure handling: if no session signer is set (fresh boot, pre-unlock),
emit() falls back to legacy log_event chatter and returns None. The
caller's primary op still succeeds. No raises.
"""
from __future__ import annotations

import atexit
import sys
from typing import Any


_session_signer: Any = None
_session_lock_reason: str = "session not yet unlocked"


def unlock_with_pin(
    home_pin: str,
    *,
    device_index: int = 0,
    device_name: str = "H2/device-0",
) -> dict[str, Any]:
    """Unlock the device sub-key with the home PIN; cache as session signer."""
    global _session_signer, _session_lock_reason

    from app import keys as keys_mod
    from app import logbook as logbook_mod
    from app.keystore import KeyStoreBadPinError

    try:
        priv_bytes = keys_mod.load_device_private_key(
            home_pin=home_pin, device_index=device_index
        )
    except KeyStoreBadPinError as exc:
        _session_lock_reason = f"unlock failed: {exc}"
        raise
    except RuntimeError as exc:
        _session_lock_reason = f"no device key: {exc}"
        raise

    signer = logbook_mod.Signer.from_private_bytes(
        priv_bytes,
        name=device_name,
        derivation_path=keys_mod.derivation_path(device_index),
    )
    _session_signer = signer
    _session_lock_reason = ""

    # Best-effort zero of the bytes we copied out
    priv_ba = bytearray(priv_bytes)
    for i in range(len(priv_ba)):
        priv_ba[i] = 0

    return {
        "ok": True,
        "signer_pubkey": signer.pubkey_hex,
        "signer_name": signer.name,
        "derivation_path": signer.derivation_path,
    }


def lock_session() -> None:
    """Drop the cached signer."""
    global _session_signer, _session_lock_reason
    _session_signer = None
    _session_lock_reason = "session locked by operator"


def _at_exit_lock():
    lock_session()


atexit.register(_at_exit_lock)


def is_unlocked() -> bool:
    return _session_signer is not None


def _get_session_signer():
    """Return the current session signer, or None if locked.
    Used by routes that need to sign comms envelopes / arbitrary payloads."""
    return _session_signer


def status() -> dict[str, Any]:
    if _session_signer is not None:
        return {
            "ready": True,
            "signer_pubkey": _session_signer.pubkey_hex,
            "signer_name": _session_signer.name,
            "signer_path": _session_signer.derivation_path,
        }
    return {"ready": False, "reason": _session_lock_reason}


_SKIPPED_WHILE_LOCKED = 0


def skipped_while_locked() -> int:
    return _SKIPPED_WHILE_LOCKED


def emit(kind: str, payload: dict[str, Any]) -> int | None:
    """Emit a signed Logbook event. Best-effort; never raises."""
    global _SKIPPED_WHILE_LOCKED
    if _session_signer is None:
        # homev2f: this silent skip is how an ingest can witness NOTHING for
        # days while everything looks fine. Count it; the dashboard shows it.
        _SKIPPED_WHILE_LOCKED += 1
        _fallback_log_warn(kind, payload)
        return None

    try:
        from app import db as db_mod
        from app import logbook as logbook_mod

        with db_mod.connect() as conn:
            eid = logbook_mod.emit(conn, kind, payload, _session_signer)
            conn.commit()
            return eid
    except Exception as exc:
        _fallback_log_error(kind, exc)
        return None


def emit_with_signer(kind: str, payload: dict[str, Any], signer: Any) -> int | None:
    """Emit using a caller-provided signer. Used in rotation: the OLD signer
    must sign the key-rotation/v1 event even though the NEW signer becomes
    the session signer afterward."""
    try:
        from app import db as db_mod
        from app import logbook as logbook_mod

        with db_mod.connect() as conn:
            eid = logbook_mod.emit(conn, kind, payload, signer)
            conn.commit()
            return eid
    except Exception as exc:
        _fallback_log_error(kind, exc)
        return None


def _fallback_log_warn(kind: str, payload: dict[str, Any]) -> None:
    try:
        from app import db as db_mod
        db_mod.log_event(
            "logbook", "warn",
            f"{kind} would-emit (locked): {payload}"
        )
    except Exception:
        print(
            f"[ops_chain] would-emit {kind}: {payload} ({_session_lock_reason})",
            file=sys.stderr,
        )


def _fallback_log_error(kind: str, exc: Exception) -> None:
    try:
        from app import db as db_mod
        db_mod.log_event(
            "logbook", "error",
            f"{kind} emit failed: {exc}"
        )
    except Exception:
        print(f"[ops_chain] emit failed {kind}: {exc}", file=sys.stderr)


# Backward compat
def reset_signer_cache() -> None:
    lock_session()


def _test_set_signer(signer: Any) -> None:
    global _session_signer, _session_lock_reason
    _session_signer = signer
    _session_lock_reason = ""
