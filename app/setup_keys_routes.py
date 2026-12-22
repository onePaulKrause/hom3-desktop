"""
setup_keys_routes -- in-app key custody endpoints (create, replace, PIN change).

Mounted from app/main.py like the other routers. The same work the console
scripts do (setup_keys.py, setup_pin.py --change), and replacing the key, as
loopback-only endpoints driven by the setup page (step 2b, first run) and
two Settings tiles (OFFICE PIN, SIGNING KEY):

  GET  /api/setup/device_key/status           -> {pin_set, key_present,
                                                  can_replace, device_index,
                                                  signatures (how the
                                                  key signs)}
  POST /api/setup/device_key/begin            {pin}  -> {token, words[24],
                                                         challenge[4]}
  POST /api/setup/device_key/confirm          {token, pin, answers{idx:word},
                                               rotate_sessions?}
  POST /api/setup/device_key/replace/begin    {pin, old_key_pin?}
                                              -> {token, words[24], challenge[4]}
  POST /api/setup/device_key/replace/confirm  {token, pin, old_key_pin?,
                                               answers, rotate_sessions?}
  POST /api/settings/office_pin/change        {current_pin, new_pin}
                                              -> {report}

Security posture (HOM3OS has no terminal, so the ceremony has to work in the
browser; the mitigations are explicit):
  - loopback only; Origin/Referer must match Host when present; behind the
    office browser gate like every other route once a PIN exists
  - the room:office PIN is REQUIRED in the body on every call and verified
    server-side first; a wrong PIN is RECORDED and counts toward the pin
    module's lockout (it is not rolled back with the request)
  - words are returned ONCE with Cache-Control: no-store, never logged,
    never written anywhere; a key is only written AFTER four words are
    typed back from paper (same order as the console ceremony)
  - create is one-shot (409 if a key exists); replace requires the CURRENT
    key to open, because it signs the handoff to its successor
  - a PIN change carries every key wrap the PIN holds (office_pin_change)
  - Shamir splitting is NOT offered here; it stays in scripts/setup_keys.py

Endpoints are plain `def`: FastAPI runs them in its thread pool, so the
Argon2id work (about half a second per open) never stalls the event loop.
No new imports beyond modules that already ship. ASCII-only.
"""
from __future__ import annotations

import threading
import time
from urllib.parse import urlparse

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from app import device_key_ceremony as ceremony
from app import device_key_replace as dkr
from app import office_pin_change as opc

router = APIRouter()
_STORE = ceremony.CeremonyStore()            # first key
_REPLACE_STORE = ceremony.CeremonyStore()    # replacement (separate tokens)
DEVICE_INDEX = 0
WORD_COUNT = 24
_NO_STORE = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"}

# Wrong "PIN your current key was made with" answers are not covered by the
# pin module's lockout (that PIN may have no record), so throttle them here.
_OLD_PIN_FAILS: list = []
_OLD_PIN_LOCK = threading.Lock()
_OLD_PIN_MAX = 5
_OLD_PIN_WINDOW = 600.0


# -- gates -------------------------------------------------------------------

def _loopback(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    return host in ("127.0.0.1", "::1", "localhost")


def _same_origin(request: Request) -> bool:
    """Origin (or Referer) host must equal the Host header when present.
    Browsers always send one of them on a POST; a bare same-process caller
    sends neither and is already loopback-gated."""
    src = request.headers.get("origin") or request.headers.get("referer") or ""
    host = request.headers.get("host") or ""
    if not src:
        return True
    try:
        o = urlparse(src)
    except Exception:
        return False
    return bool(host) and (o.netloc or "") == host


def _refuse(code: int, msg: str, **extra) -> JSONResponse:
    body = {"ok": False, "error": msg}
    body.update(extra)
    return JSONResponse(body, status_code=code, headers=_NO_STORE)


def _gate(request: Request) -> JSONResponse | None:
    if not _loopback(request):
        return _refuse(403, "loopback only")
    if not _same_origin(request):
        return _refuse(403, "same-origin only")
    return None


def _pin_refusal(e: Exception) -> JSONResponse:
    from app import pin
    if isinstance(e, pin.PinLockedOutError):
        return _refuse(429, "too many wrong PINs -- wait %d seconds and try "
                            "again" % int(e.remaining_seconds + 0.999))
    if isinstance(e, pin.PinIncorrectError):
        left = int(getattr(e, "attempts_remaining", 0))
        if left > 0:
            return _refuse(401, "wrong PIN (%d tr%s left before a pause)"
                           % (left, "y" if left == 1 else "ies"))
        return _refuse(401, "wrong PIN -- PIN entry pauses now; wait, then "
                            "try again")
    if isinstance(e, pin.PinNotSetError):
        return _refuse(409, "set your PIN first (setup page, step 2)")
    if isinstance(e, pin.PinError):
        return _refuse(401, "PIN check failed")
    return _refuse(500, "PIN check unavailable: %s" % str(e)[:120])


def _check_pin(p: str) -> JSONResponse | None:
    """None when the office PIN verifies; otherwise the refusal to send."""
    if not p:
        return _refuse(400, "enter your PIN")
    try:
        opc.verify_office_pin(p)
    except Exception as e:
        return _pin_refusal(e)
    return None


def _old_pin_throttled() -> bool:
    now = time.time()
    with _OLD_PIN_LOCK:
        _OLD_PIN_FAILS[:] = [t for t in _OLD_PIN_FAILS if now - t < _OLD_PIN_WINDOW]
        return len(_OLD_PIN_FAILS) >= _OLD_PIN_MAX


def _old_pin_failed() -> None:
    with _OLD_PIN_LOCK:
        _OLD_PIN_FAILS.append(time.time())


def _open_current_or_refuse(p: str, old: str) -> JSONResponse | None:
    """The current key must open (it signs the handoff). Checked BEFORE any
    words are shown or consumed, so a wrong old-key PIN costs no paper."""
    if old and _old_pin_throttled():
        return _refuse(429, "too many wrong tries for your current key's PIN; "
                            "wait ten minutes", need_old_key_pin=True)
    try:
        dkr.open_current_key(p, old)
    except dkr.ReplaceError as e:
        if e.extra.get("need_old_key_pin") and old:
            _old_pin_failed()
        return _refuse(e.code, e.message, **e.extra)
    return None


def _signatures(just_made: bool = False) -> dict:
    """How this device's key signs (Ed25519 alone, or with ML-DSA-87),
    in words the page shows as they are (app/pq_sign.py). With a key that
    signs with both it carries the key's identity while the key is open,
    and right after the key is made (just_made); and, for a key its
    home's root has certified, "certified" and the root's identity
    ("root", given when the identity is)."""
    try:
        from app import pq_sign
        return pq_sign.device_status(DEVICE_INDEX, just_made=just_made)
    except Exception:
        return {"post_quantum": False, "text": "Ed25519 only", "note": "", "certified": False}


def device_key_present(device_index: int = DEVICE_INDEX) -> bool:
    """True iff the PIN-wrapped device signing key exists at rest."""
    from app import keys, keystore
    ks = keystore.get_keystore(backend="file")
    return bool(ks.exists(keys.ks_name_for_device(device_index,
                                                  keys.PURPOSE_SIGNING)))


def _pin_set() -> bool:
    from app import db, pin
    with db.connect() as conn:
        return bool(pin.is_set(conn, "room:office"))


def _answers(raw) -> dict | None:
    out: dict[int, str] = {}
    try:
        for k, v in dict(raw or {}).items():
            out[int(k)] = str(v)
    except Exception:
        return None
    return out


def _rotate_sessions() -> dict:
    """Invalidate every office/room session cookie (one rotation point, as in
    the console recovery ceremony): the operator re-enters at the door."""
    try:
        from app import office_session
        mp = office_session._mac_key_path()
        if mp.exists():
            mp.unlink()
        return {"sessions_rotated": True}
    except Exception as e:
        return {"sessions_rotated": False, "rotate_error": str(e)[:120]}


def _wake_signer(p: str) -> str:
    try:
        from app import ops_chain
        if not ops_chain.is_unlocked():
            ops_chain.unlock_with_pin(p)
        return "awake" if ops_chain.is_unlocked() else "locked"
    except Exception:
        return "locked"


def _check_failed(res: dict) -> JSONResponse:
    code = 410 if res.get("state") in ("expired", "aborted") else 400
    body = {"ok": False, "state": res.get("state"), "error": res.get("error")}
    if "attempts_left" in res:
        body["attempts_left"] = res["attempts_left"]
    return JSONResponse(body, status_code=code, headers=_NO_STORE)


def _new_words() -> list:
    from app import keys
    return keys.generate_master_mnemonic(WORD_COUNT).split()


# -- status ------------------------------------------------------------------

@router.get("/api/setup/device_key/status")
def device_key_status(request: Request):
    g = _gate(request)
    if g is not None:
        return g
    try:
        present = device_key_present()
    except Exception as e:
        return _refuse(500, "keystore unavailable: %s" % str(e)[:120])
    try:
        pin_set = _pin_set()
    except Exception:
        pin_set = False
    return JSONResponse({"ok": True, "pin_set": pin_set,
                         "key_present": present,
                         "can_replace": bool(present and pin_set),
                         "device_index": DEVICE_INDEX,
                         "signatures": _signatures()}, headers=_NO_STORE)


# -- create (first key) --------------------------------------------------------

@router.post("/api/setup/device_key/begin")
def device_key_begin(request: Request, payload: dict = Body(default={})):
    g = _gate(request)
    if g is not None:
        return g
    p = str(payload.get("pin") or "").strip()
    r = _check_pin(p)
    if r is not None:
        return r
    if device_key_present():
        return _refuse(409, "a signing key already exists -- use replace "
                            "(Settings > SIGNING KEY) to make a new one")
    try:
        words = _new_words()
    except Exception as e:
        return _refuse(500, "could not generate words: %s" % str(e)[:160])
    name = str(payload.get("device_name") or "device-0")[:64]
    token, challenge = _STORE.begin(words, device_index=DEVICE_INDEX,
                                    device_name=name)
    # The words cross loopback ONCE, into the page, for paper. Not logged.
    return JSONResponse({"ok": True, "token": token, "words": words,
                         "challenge": challenge,
                         "ttl_seconds": ceremony.TTL_SECONDS}, headers=_NO_STORE)


@router.post("/api/setup/device_key/confirm")
def device_key_confirm(request: Request, payload: dict = Body(default={})):
    g = _gate(request)
    if g is not None:
        return g
    token = str(payload.get("token") or "")
    p = str(payload.get("pin") or "").strip()
    answers = _answers(payload.get("answers"))
    if answers is None:
        return _refuse(400, "answers must map word index to word")
    if not token:
        return _refuse(400, "token required")
    r = _check_pin(p)
    if r is not None:
        return r
    if device_key_present():
        _STORE.discard(token)
        return _refuse(409, "a signing key already exists")

    res = _STORE.check(token, answers)
    if not res.get("ok"):
        return _check_failed(res)

    pending = res["pending"]
    mnemonic = " ".join(pending.words)
    from app import keys
    try:
        # recover_from_master_mnemonic == the forward ceremony's derive+store:
        # BIP39 checksum check, seed, SLIP-0010 Ed25519 at m/HOME'/i'/0',
        # PIN-wrapped store via keystore, seed wiped. Same code path the
        # console recovery uses -- nothing new on the key side.
        result = keys.recover_from_master_mnemonic(
            mnemonic=mnemonic, device_index=pending.device_index, home_pin=p)
    except Exception as e:
        ceremony.wipe_pending(pending)
        return _refuse(500, "key derivation failed, nothing written: %s"
                       % str(e)[:160])
    finally:
        mnemonic = "X" * len(mnemonic)
        ceremony.wipe_pending(pending)

    reg = _register_with_logbook(result.device_pubkey_hex, pending.device_name,
                                 result.derivation_path, p)
    reg["signer"] = _wake_signer(p)
    if payload.get("rotate_sessions"):
        reg.update(_rotate_sessions())
    return JSONResponse({"ok": True, "device_pubkey_hex": result.device_pubkey_hex,
                         "derivation_path": result.derivation_path,
                         "device_index": result.device_index,
                         "signatures": _signatures(just_made=True),
                         "logbook": reg}, headers=_NO_STORE)


def _register_with_logbook(pubkey_hex: str, device_name: str,
                           derivation_path: str, pin_value: str) -> dict:
    """Same as scripts/setup_keys.py::_register_with_logbook: register the
    signer and emit device/v1 signed by the new sub-key."""
    out: dict = {"registered": False}
    try:
        from app import db, keys, logbook
        priv = keys.load_device_private_key(home_pin=pin_value,
                                            device_index=DEVICE_INDEX)
        signer = logbook.Signer.from_private_bytes(
            priv, name=device_name, derivation_path=derivation_path)
        with db.connect() as conn:
            logbook.register_signer(conn, signer)
            eid = logbook.emit(conn, "device/v1",
                               {"name": device_name,
                                "derivation_path": derivation_path,
                                "pubkey": pubkey_hex}, signer)
            conn.commit()
        out.update({"registered": True, "event_id": eid})
    except Exception as e:
        out["error"] = "key stored; logbook registration failed: %s" % str(e)[:160]
    return out


# -- replace (a key exists) -------------------------------------------------------

@router.post("/api/setup/device_key/replace/begin")
def device_key_replace_begin(request: Request, payload: dict = Body(default={})):
    g = _gate(request)
    if g is not None:
        return g
    p = str(payload.get("pin") or "").strip()
    old = str(payload.get("old_key_pin") or "").strip()
    r = _check_pin(p)
    if r is not None:
        return r
    r = _open_current_or_refuse(p, old)
    if r is not None:
        return r
    try:
        words = _new_words()
    except Exception as e:
        return _refuse(500, "could not generate words: %s" % str(e)[:160])
    name = str(payload.get("device_name") or "device-0")[:64]
    token, challenge = _REPLACE_STORE.begin(words, device_index=DEVICE_INDEX,
                                            device_name=name)
    return JSONResponse({"ok": True, "token": token, "words": words,
                         "challenge": challenge, "mode": "replace",
                         "ttl_seconds": ceremony.TTL_SECONDS}, headers=_NO_STORE)


@router.post("/api/setup/device_key/replace/confirm")
def device_key_replace_confirm(request: Request, payload: dict = Body(default={})):
    g = _gate(request)
    if g is not None:
        return g
    token = str(payload.get("token") or "")
    p = str(payload.get("pin") or "").strip()
    old = str(payload.get("old_key_pin") or "").strip()
    answers = _answers(payload.get("answers"))
    if answers is None:
        return _refuse(400, "answers must map word index to word")
    if not token:
        return _refuse(400, "token required")
    r = _check_pin(p)
    if r is not None:
        return r
    try:
        present = dkr.key_present()
    except Exception as e:
        return _refuse(500, "keystore unavailable: %s" % str(e)[:120])
    if not present:
        _REPLACE_STORE.discard(token)
        return _refuse(409, "no signing key on this device -- create one "
                            "instead")
    r = _open_current_or_refuse(p, old)     # before the words are consumed
    if r is not None:
        return r

    res = _REPLACE_STORE.check(token, answers)
    if not res.get("ok"):
        return _check_failed(res)

    pending = res["pending"]
    mnemonic = " ".join(pending.words)
    try:
        out = dkr.replace(office_pin=p, old_key_pin=old, mnemonic=mnemonic,
                          device_name=pending.device_name)
    except dkr.ReplaceError as e:
        return _refuse(e.code, e.message, **e.extra)
    except Exception as e:
        return _refuse(500, "key replacement failed; nothing changed: %s"
                       % str(e)[:160])
    finally:
        mnemonic = "X" * len(mnemonic)
        ceremony.wipe_pending(pending)
    if payload.get("rotate_sessions"):
        out.update(_rotate_sessions())
    body = {"ok": True}
    body.update(out)
    body["signatures"] = _signatures(just_made=True)
    return JSONResponse(body, headers=_NO_STORE)


# -- office PIN change ------------------------------------------------------------

@router.post("/api/settings/office_pin/change")
def office_pin_change(request: Request, payload: dict = Body(default={})):
    g = _gate(request)
    if g is not None:
        return g
    cur = str(payload.get("current_pin") or "").strip()
    new = str(payload.get("new_pin") or "").strip()
    if not cur:
        return _refuse(400, "enter your current PIN")
    from app import pin
    try:
        report = opc.change_office_pin(cur, new)
    except opc.ChangeError as e:
        return _refuse(e.code, e.message)
    except pin.PinError as e:
        return _pin_refusal(e)
    except Exception as e:
        return _refuse(500, "PIN change failed; nothing was changed (%s)"
                       % str(e)[:160])
    return JSONResponse({"ok": True, "report": report}, headers=_NO_STORE)
