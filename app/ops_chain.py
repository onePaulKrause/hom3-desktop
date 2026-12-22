"""
ops_chain: bridge between call sites and the Logbook.

The device sub-key is PIN-encrypted at rest.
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
    device_name: str | None = None,
) -> dict[str, Any]:
    """Unlock the device sub-key with the home PIN; cache as session signer."""
    global _session_signer, _session_lock_reason

    from app import keys as keys_mod
    from app import logbook as logbook_mod
    from app.keystore import KeyStoreBadPinError
    from app.pq_sign import PQError as _PQError

    try:
        priv_bytes = keys_mod.load_device_private_key(
            home_pin=home_pin, device_index=device_index
        )
    except KeyStoreBadPinError as exc:
        _session_lock_reason = f"unlock failed: {exc}"
        raise
    except _PQError as exc:
        # This device signs with ML-DSA-87 too and that key cannot be
        # used here. It stays locked and says why (app/pq_sign.py).
        _session_lock_reason = str(exc)
        raise
    except RuntimeError as exc:
        _session_lock_reason = f"no device key: {exc}"
        raise

    signer = logbook_mod.Signer.from_private_bytes(
        priv_bytes,
        name=device_name or "device-0",
        derivation_path=keys_mod.derivation_path(device_index),
    )
    if device_name is None:
        # The signer goes by the name the logbook has for this key
        # (the one given at the key ceremony); "device-0" until then
        try:
            from app import db as _db
            with _db.connect() as _conn:
                _row = _conn.execute(
                    "SELECT name FROM logbook.logbook_signers WHERE pubkey_hex = ?",
                    (signer.pubkey_hex,)).fetchone()
            if _row is not None and _row[0]:
                signer.name = str(_row[0])
        except Exception:
            pass
    # The post-quantum key on this device and the one the logbook's
    # key entry names must be the same key, or nothing is signed
    try:
        from app import pq_sign as _pq_sign
        _pq_sign.after_unlock(signer)
    except _PQError as exc:
        _session_lock_reason = str(exc)
        raise
    _session_signer = signer
    _session_lock_reason = ""

    # A force-kill leaves a note, as nothing could be signed then;
    # record it now (app/child_procs.py). Never fails the unlock.
    try:
        from app import child_procs as _child_procs
        _child_procs.after_unlock()
    except Exception:
        pass

    # Best-effort zero of the bytes we copied out
    priv_ba = bytearray(priv_bytes)
    for i in range(len(priv_ba)):
        priv_ba[i] = 0

    # boot/v1 (the version, the code files' SHA-256, what was not
    # signed while locked), then the airgap changes made while locked
    # (app/fail_closed.py). Never fails the unlock.
    try:
        from app import fail_closed as _fail_closed
        _fail_closed.after_unlock()
    except Exception:
        pass

    # Note this device's keys for messages, and open the sealed
    # messages that arrived while it was locked (app/sealed_comms.py).
    # Never fails the unlock.
    try:
        from app import sealed_comms as _sealed_comms
        _sealed_comms.after_unlock()
    except Exception:
        pass

    return {
        "ok": True,
        "signer_pubkey": signer.pubkey_hex,
        "signer_name": signer.name,
        "derivation_path": signer.derivation_path,
        "signatures": _signatures_text(signer),
    }


def lock_session() -> None:
    """Drop the cached signer."""
    global _session_signer, _session_lock_reason
    _session_signer = None
    _session_lock_reason = "session locked by operator"
    try:                                    # And its post-quantum key
        from app import pq_sign as _pq_sign
        _pq_sign.forget()
    except Exception:
        pass


def _signatures_text(signer: Any) -> str:
    """What signs each entry this signer makes."""
    return "Ed25519 + ML-DSA-87" if getattr(signer, "pq", None) is not None else "Ed25519"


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
            "signatures": _signatures_text(_session_signer),
        }
    return {"ready": False, "reason": _session_lock_reason}


_SKIPPED_WHILE_LOCKED = 0


def skipped_while_locked() -> int:
    return _SKIPPED_WHILE_LOCKED


def emit(kind: str, payload: dict[str, Any]) -> int | None:
    """Emit a signed Logbook event. Best-effort; never raises."""
    global _SKIPPED_WHILE_LOCKED
    if _session_signer is None:
        # This silent skip is how an ingest can witness NOTHING for
        # days while everything looks fine. Count it; the dashboard shows it.
        _SKIPPED_WHILE_LOCKED += 1
        # By kind too, kept until boot/v1 lists them at the next
        # unlock (app/fail_closed.py)
        try:
            from app import fail_closed as _fail_closed
            _fail_closed.note_skipped(kind)
        except Exception:
            pass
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


def emit_on(conn: Any, kind: str, payload: dict[str, Any]) -> int | None:
    """Write an entry on the caller's own connection, inside the
    caller's transaction. For code that has changed a row and not yet
    committed: emit() opens a second connection there, which waits for
    the first one to finish (it cannot, until the caller returns), so
    the entry was lost after a 15 second wait that held the whole app.
    Here the entry is written with the caller's row and is kept or
    undone with it. A failure undoes the entry alone (a savepoint): an
    entry is never left without its head or its second signature.
    Best-effort like emit(); never raises."""
    global _SKIPPED_WHILE_LOCKED
    signer_on = _session_signer
    if signer_on is None:
        _SKIPPED_WHILE_LOCKED += 1
        try:
            from app import fail_closed as _fail_closed_on
            _fail_closed_on.note_skipped(kind)
        except Exception:
            pass
        return None
    try:
        from app import logbook as _logbook_on
        conn.execute("SAVEPOINT hom3_emit_on")
        try:
            eid_on = _logbook_on.emit(conn, kind, payload, signer_on)
        except BaseException:
            conn.execute("ROLLBACK TO SAVEPOINT hom3_emit_on")
            conn.execute("RELEASE SAVEPOINT hom3_emit_on")
            raise
        conn.execute("RELEASE SAVEPOINT hom3_emit_on")
        return eid_on
    except Exception as exc_on:
        print(f"[ops_chain] emit_on failed {kind}: {exc_on}", file=sys.stderr)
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
