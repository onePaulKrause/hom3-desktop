"""Outside witness routes: where each logbook entry's head goes, and
how far behind each witness is (app/head_witness.py).

  GET  /api/witness/status     what is on, what waits, why
  POST /api/witness/settings   change it: on the fail-closed list
                               (app/fail_closed.py), so it runs only after
                               a signed intent has reached the witnesses
                               that stay on; then a witness_config/v1 entry
  POST /api/witness/send_now   send what waits, now

Same-origin only. ASCII-only.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from app import head_witness

router = APIRouter()


def _ok(request: Request) -> bool:
    from app import fail_closed
    headers = {k.lower(): v for k, v in request.headers.items()}
    client = (request.client.host, 0) if request.client else None
    return fail_closed._same_origin(headers, client)


def _refuse(code: int, msg: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg, "detail": msg}, status_code=code)


@router.get("/api/witness/status")
def witness_status(request: Request):
    if not _ok(request):
        return _refuse(403, "same-origin only")
    return JSONResponse(head_witness.status(), headers={"Cache-Control": "no-store"})


@router.post("/api/witness/settings")
def witness_settings(request: Request, payload: dict = Body(default={})):
    if not _ok(request):
        return _refuse(403, "same-origin only")
    try:
        s = head_witness.save_settings(payload)
    except ValueError as exc:
        return _refuse(400, str(exc))
    from app import ops_chain
    eid = ops_chain.emit("witness_config/v1", {
        "collector": {"on": bool(s["syslog"]["on"]), "host": s["syslog"]["host"][:253],
                      "port": int(s["syslog"]["port"]), "pin_sha256": s["syslog"]["pin_sha256"],
                      "ca_file": s["syslog"]["ca_file"][:300]},
        "folder": {"on": bool(s["folder"]["on"]), "path": s["folder"]["path"][:300]}})
    return JSONResponse({"ok": True, "eid": eid, "status": head_witness.status()})


@router.post("/api/witness/send_now")
def witness_send_now(request: Request):
    if not _ok(request):
        return _refuse(403, "same-origin only")
    ok = head_witness.pass_once(force=True)
    return JSONResponse({"ok": bool(ok), "status": head_witness.status()})
