"""
comms_routes: Discord-format Comms endpoints (v4f). Networks (group
channels) and Members (sealed DMs) over the comms_net backend --
mesh when hom3sync is live, local sidecar otherwise; mode is always
reported honestly. Registered by the apply hook. ASCII-only.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import comms_net as cn

router = APIRouter()


@router.get("/comms/state")
async def comms_state(request: Request):
    b = cn.backend()
    al = cn.aliases()
    nets = cn.networks()
    peers = [{"id": p, "alias": al.get(p, p[:10])} for p in b.peers()]
    return {"mode": b.mode, "me": b.me(),
            "networks": nets, "peers": peers, "aliases": al}


@router.get("/comms/msgs")
async def comms_msgs(request: Request, ch: str = "", peer: str = "",
                     limit: int = 80):
    b = cn.backend()
    scope = ("ch:" + cn._clean_id(ch)) if ch else \
            ("dm:" + str(peer)[:96]) if peer else ""
    if not scope or scope in ("ch:", "dm:"):
        return JSONResponse({"ok": False, "error": "ch or peer required"},
                            status_code=400)
    al = cn.aliases()
    out = []
    for m in b.msgs(scope, limit=max(1, min(int(limit), 200))):
        m = dict(m)
        m["alias"] = al.get(m["from"], str(m["from"])[:10])
        m["mine"] = (m["from"] == b.me())
        out.append(m)
    return {"ok": True, "scope": scope, "mode": b.mode, "msgs": out}


@router.post("/comms/send")
async def comms_send(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"},
                            status_code=400)
    text = str(body.get("text", "")).strip()
    if not text:
        return JSONResponse({"ok": False, "error": "empty"},
                            status_code=400)
    ch, peer = body.get("ch", ""), body.get("peer", "")
    scope = ("ch:" + cn._clean_id(ch)) if ch else \
            ("dm:" + str(peer)[:96]) if peer else ""
    if not scope or scope in ("ch:", "dm:"):
        return JSONResponse({"ok": False, "error": "ch or peer required"},
                            status_code=400)
    b = cn.backend()
    try:
        sent = b.send(scope, text)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)},
                            status_code=400)
    return {"ok": True, "mode": b.mode, "msg": sent}


@router.post("/comms/network")
async def comms_network(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"},
                            status_code=400)
    ch = body.get("ch") or body.get("name", "")
    try:
        entry = cn.join_network(ch, body.get("name", ""))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)},
                            status_code=400)
    return {"ok": True, "network": entry}


@router.post("/comms/leave")
async def comms_leave(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"},
                            status_code=400)
    cn.leave_network(cn._clean_id(body.get("ch", "")))
    return {"ok": True}


@router.post("/comms/alias")
async def comms_alias(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"},
                            status_code=400)
    mid = str(body.get("id", ""))[:96]
    if not mid:
        return JSONResponse({"ok": False, "error": "id required"},
                            status_code=400)
    cn.set_alias(mid, str(body.get("alias", ""))[:32])
    return {"ok": True}
