"""
portal_routes + security_routes (v4i): allow-by-default portal console
and owner site-watch. Registered by the apply hook. ASCII-only.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app import portal_monitor as pm
from app import site_watch as sw

router = APIRouter()


# ---- portal security console ----

@router.get("/portal/security/state")
async def portal_state(request: Request):
    return pm.console_state()


@router.get("/portal/security/alerts")
async def portal_alerts(request: Request, unseen: int = 0):
    return {"alerts": pm.alerts(only_unseen=bool(unseen)),
            "counters": pm.counters()}


@router.post("/portal/security/observe")
async def portal_observe(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    url = str(body.get("url", "")).strip()
    if not url:
        return JSONResponse({"ok": False, "error": "url required"}, 400)
    v = pm.observe(url, body.get("method", "GET"),
                   int(body.get("bytes", 0) or 0))
    return {"ok": True, "verdict": v}


@router.post("/portal/security/ack")
async def portal_ack(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    n = pm.ack_alerts(body.get("ids"))
    return {"ok": True, "acked": n}


@router.post("/portal/security/block")
async def portal_block(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    if body.get("remove"):
        pm.block_remove(body.get("pattern", ""))
    else:
        pm.block_add(body.get("pattern", ""))
    return {"ok": True, "blocklist": pm.blocklist()}


# ---- owner site watch ----

@router.get("/security/sites/state")
async def sites_state(request: Request):
    return sw.watch_state()


@router.post("/security/sites/add")
async def sites_add(request: Request):
    try:
        body = await request.json()
        s = sw.add_site(body.get("url", ""), body.get("label", ""),
                        body.get("mirrors"))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    return {"ok": True, "site": s}


@router.post("/security/sites/remove")
async def sites_remove(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    sw.remove_site(body.get("id", ""))
    return {"ok": True}


@router.post("/security/sites/check")
async def sites_check(request: Request):
    try:
        body = await request.json()
        r = sw.check_site(body.get("id", ""))
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    return {"ok": True, "result": r}


@router.post("/security/sites/compare")
async def sites_compare(request: Request):
    try:
        body = await request.json()
        r = sw.compare_url(body.get("id", ""), body.get("url", ""))
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    return {"ok": True, "result": r}


@router.get("/security/sites/traffic")
async def sites_traffic(request: Request, id: str = ""):
    return sw.traffic(id or None)


@router.get("/portal/security/fragment")
async def portal_fragment(request: Request):
    return HTMLResponse(render_portal_fragment())


@router.get("/security/sites/fragment")
async def sites_fragment(request: Request):
    return HTMLResponse(render_sites_fragment())


def render_portal_fragment() -> str:
    return (
        '<link rel="stylesheet" href="/static/css/security.css">'
        '<section class="secmon" id="hom3-portal-sec">'
        '<div class="sm-bar"><span class="sm-brand">PORTAL SECURITY'
        '</span><span class="sm-policy" id="sm-policy">'
        'allow-by-default</span>'
        '<span class="sm-alarm" id="sm-alarm" hidden></span></div>'
        '<div class="sm-counters" id="sm-counters"></div>'
        '<div class="sm-cols">'
        '<div class="sm-col"><div class="sm-h">Incoming / recent'
        '</div><div id="sm-recent" class="sm-scroll"></div></div>'
        '<div class="sm-col"><div class="sm-h">Destinations'
        '</div><div id="sm-hosts" class="sm-scroll"></div></div>'
        '</div>'
        '<div class="sm-col"><div class="sm-h">Blocklist '
        '(deny is deliberate)</div>'
        '<div class="sm-row"><input id="sm-block-in"'
        ' placeholder="host or suffix to block (e.g. evil.example)">'
        '<button type="button" id="sm-block-add" class="sm-mini">'
        'BLOCK</button></div><div id="sm-blocklist"></div></div>'
        '<div id="sm-alert-pop" class="sm-pop" hidden></div>'
        '</section>'
        '<script src="/static/js/security.js"></script>')


def render_sites_fragment() -> str:
    return (
        '<link rel="stylesheet" href="/static/css/security.css">'
        '<section class="sitewatch" id="hom3-sitewatch">'
        '<div class="sm-bar"><span class="sm-brand">SITE WATCH</span>'
        '<span class="sm-policy">your properties</span></div>'
        '<div class="sw-row"><input id="sw-url"'
        ' placeholder="https://hom3.org"><input id="sw-label"'
        ' placeholder="label (optional)"><input id="sw-mirrors"'
        ' placeholder="known mirror hosts (comma)">'
        '<button type="button" id="sw-add" class="sm-mini">WATCH'
        '</button></div>'
        '<div id="sw-list" class="sw-list"></div>'
        '</section>'
        '<script src="/static/js/security.js"></script>')
