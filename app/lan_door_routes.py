"""The LAN door: the routes the Comms page uses (app/lan_door.py).

  GET  /api/comms/lan_door   whether the door is open, where, what it has
                             taken and refused, this machine's addresses,
                             and the LAN door address of each peer whose
                             card names one
  POST /api/comms/lan_door   {"open": true, "host", "port"} opens it (the
                             logbook unlocked: it is signed, and it is on
                             the fail-closed list); {"open": false} closes
                             it, locked or not, and never waits

Same-origin only: the door is opened and closed by the operator at this
device, never by a network caller. The door itself is a second listener
and answers nothing but messages (app/lan_door.py). ASCII-only.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from app import lan_door

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}


def _ok(request: Request) -> bool:
    from app import fail_closed
    headers = {k.lower(): v for k, v in request.headers.items()}
    client = (request.client.host, 0) if request.client else None
    return fail_closed._same_origin(headers, client)


def _refuse(code: int, msg: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg, "detail": msg}, status_code=code, headers=_NO_STORE)


@router.get("/api/comms/lan_door")
def lan_door_status(request: Request):
    if not _ok(request):
        return _refuse(403, "same-origin only")
    return JSONResponse(lan_door.status(), headers=_NO_STORE)


@router.post("/api/comms/lan_door")
def lan_door_set(request: Request, payload: dict = Body(default={})):
    if not _ok(request):
        return _refuse(403, "same-origin only")
    if not payload.get("open"):
        return JSONResponse(lan_door.close_door(), headers=_NO_STORE)
    from app import ops_chain
    if not ops_chain.is_unlocked():
        return _refuse(401, "unlock this device first: opening the LAN door is signed into the logbook")
    try:
        return JSONResponse(lan_door.open_door(payload.get("host"), payload.get("port") or lan_door.DEFAULT_PORT),
                            headers=_NO_STORE)
    except lan_door.DoorError as exc:
        return _refuse(exc.status, exc.detail)
