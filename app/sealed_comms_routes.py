"""Sealed messages and contact cards: the routes the Comms page uses.

  GET  /api/comms/sealed/status      this device (its keys for messages,
                                     in words), each peer and how a
                                     message to it would go, what waits
                                     sealed, and the marks for the lists
  POST /api/comms/sealed/my_card     make this device's contact card
                                     (unlocked: its two keys sign it);
                                     the page saves it as a file
  POST /api/comms/sealed/check_card  read a card someone gave you: every
                                     check app/contact_card.py makes, and
                                     what the card says; and what adding
                                     it would mean for a device whose own
                                     key is Ed25519 only. Changes nothing.
  POST /api/comms/sealed/add_card    add a checked card to the trust
                                     ring. The body repeats the identity
                                     the operator compared, so the card
                                     added is the card that was shown.
  POST /api/comms/sealed/at_rest {"open": true}: every message
                                     opened back to readable on disk for a
                                     rollback, and sealing paused (on the
                                     fail-closed list); {"open": false}:
                                     sealed again (app/at_rest.py). The
                                     logbook unlocked, both ways.

Same-origin only: a card is added by the operator at this device, never
by a network caller. The gateway itself (POST /api/comms/gateway/receive)
stays in app/main.py and hands sealed messages to app/sealed_comms.py.
ASCII-only.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from app import contact_card, sealed_comms

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}


def _ok(request: Request) -> bool:
    from app import fail_closed
    headers = {k.lower(): v for k, v in request.headers.items()}
    client = (request.client.host, 0) if request.client else None
    return fail_closed._same_origin(headers, client)


def _refuse(code: int, msg: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg, "detail": msg}, status_code=code, headers=_NO_STORE)


@router.get("/api/comms/sealed/status")
def sealed_status(request: Request):
    if not _ok(request):
        return _refuse(403, "same-origin only")
    return JSONResponse(sealed_comms.status(), headers=_NO_STORE)


@router.post("/api/comms/sealed/my_card")
def sealed_my_card(request: Request, payload: dict = Body(default={})):
    if not _ok(request):
        return _refuse(403, "same-origin only")
    try:
        card = sealed_comms.my_card(payload.get("name"), payload.get("gateway_url") or "")
    except contact_card.CardError as exc:
        return _refuse(409, str(exc))
    _ok2, _why, facts = contact_card.check(card)
    return JSONResponse({"ok": True, "card": contact_card.card_bytes(card).decode("utf-8"),
                         "file_name": contact_card.file_name(card), "facts": contact_card.shown(facts)},
                        headers=_NO_STORE)


@router.post("/api/comms/sealed/at_rest")
def sealed_at_rest(request: Request, payload: dict = Body(default={})):
    if not _ok(request):
        return _refuse(403, "same-origin only")
    from app import at_rest, ops_chain
    if not ops_chain.is_unlocked():
        return _refuse(401, "unlock this device first: its message key opens and seals the messages")
    if payload.get("open"):
        try:
            done = at_rest.open_for_rollback()
        except ValueError as exc:
            return _refuse(409, str(exc))
    else:
        done = at_rest.resume()
    return JSONResponse({"ok": True, "done": done, "status": sealed_comms.status()}, headers=_NO_STORE)


def _read(payload: dict) -> tuple:
    card = contact_card.from_text(payload.get("card"))
    ok, why, facts = contact_card.check(card)
    if not ok:
        raise contact_card.CardError(why)
    return card, facts


@router.post("/api/comms/sealed/check_card")
def sealed_check_card(request: Request, payload: dict = Body(default={})):
    if not _ok(request):
        return _refuse(403, "same-origin only")
    try:
        card, facts = _read(payload)
    except contact_card.CardError as exc:
        return _refuse(400, str(exc))
    from app import db, peers
    out = {"ok": True, "facts": contact_card.shown(facts), "known": None, "same_root": [], "this_device": False,
           "root_text": "Ed25519 + ML-DSA-87 + SLH-DSA-SHA2-256s"}
    try:
        mine = sealed_comms.me()
        out["this_device"] = bool(mine and mine["signer"].pubkey_hex == facts["ed25519"])
        if not sealed_comms.status()["device"]["two_keys"]:
            # said before the card is added, not found out at the first send
            out["warn"] = ("This device's own signing key is Ed25519 only. Once this card is here, messages to this "
                           "peer are sealed and signed with two keys or not sent: nothing will go to it from this "
                           "device until you replace this device's signing key. Its messages are still taken.")
        with db.connect() as conn:
            sealed_comms.ensure(conn)
            peer = peers.get_peer(conn, facts["ed25519"])
            have = [c for c in contact_card.list_cards(conn) if c["pubkey_hex"] == facts["ed25519"]]
            if peer is not None or have:
                out["known"] = {"name": (peer or {}).get("name"), "trust_level": (peer or {}).get("trust_level"),
                                "card": bool(have),
                                "same_identity": bool(have and have[0]["identity"] == facts["identity"]),
                                "same_card": bool(have and have[0]["card_sha256"] == facts["sha256"])}
            out["same_root"] = contact_card.same_root(conn, facts["root"], facts["ed25519"])
    except Exception as exc:
        out["note"] = "the trust ring could not be read (%s)" % (str(exc)[:120] or type(exc).__name__)
    return JSONResponse(out, headers=_NO_STORE)


@router.post("/api/comms/sealed/add_card")
def sealed_add_card(request: Request, payload: dict = Body(default={})):
    if not _ok(request):
        return _refuse(403, "same-origin only")
    from app import db, ops_chain
    if not ops_chain.is_unlocked():
        return _refuse(401, "unlock this device first: adding a card to the trust ring is signed into the logbook")
    try:
        card, facts = _read(payload)
        if str(payload.get("identity") or "").strip().lower() != facts["identity"]:
            raise contact_card.CardError("the identity sent with the card is not the card's identity; check the "
                                         "card again and compare the identity it shows")
        with db.connect() as conn:
            done = contact_card.add(conn, card, payload.get("name") or "", str(payload.get("trust_level") or "known"))
            conn.commit()
    except contact_card.CardError as exc:
        return _refuse(400, str(exc))
    except ValueError as exc:
        return _refuse(400, str(exc))
    return JSONResponse({"ok": True, "action": done["action"], "name": done["name"],
                         "facts": contact_card.shown(done["facts"]), "status": sealed_comms.status()},
                        headers=_NO_STORE)
