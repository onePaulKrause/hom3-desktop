"""
maa_routes (v4j): HOM3 Master-at-Arms console. JSON API plus a
self-contained fragment mounted at the top of the Security page (site
watch and existing tools remain below). Registered by the apply hook.

The scan root defaults to "." -- the running HOM3 tree audits itself.
ASCII-only. Soli Deo Gloria.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app import maa_engine as maa

router = APIRouter()


@router.get("/maa/tools")
async def maa_tools(request: Request):
    return {"tools": list(maa.TOOLS), "verify": maa.verify(),
            "recent": maa.recent_runs(12)}


@router.post("/maa/run")
async def maa_run(request: Request):
    try:
        b = await request.json()
    except Exception:
        b = {}
    tool = str(b.get("tool", "")).strip()
    root = str(b.get("root", ".")).strip() or "."
    try:
        if tool in ("", "all"):
            return {"ok": True, "mode": "all", "result": maa.run_all(root)}
        return {"ok": True, "mode": "tool", "result": maa.run_tool(tool, root)}
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)


@router.post("/maa/accept")
async def maa_accept(request: Request):
    """Accept current tree as the hashwatch baseline (rebaseline)."""
    try:
        b = await request.json()
    except Exception:
        b = {}
    root = str(b.get("root", ".")).strip() or "."
    try:
        return {"ok": True, "result": maa.accept_hashwatch(root)}
    except Exception as e:
        return JSONResponse({"ok": False, "error": repr(e)[:120]}, 400)


@router.get("/maa/verify")
async def maa_verify(request: Request):
    return {"verify": maa.verify(), "recent": maa.recent_runs(25)}


@router.get("/maa/fragment")
async def maa_fragment(request: Request):
    return HTMLResponse(render_maa_fragment())


def render_maa_fragment() -> str:
    buttons = "".join(
        '<button type="button" class="maa-tool" data-tool="%s">%s'
        '</button>' % (t, t) for t in maa.TOOLS)
    return (
        '<link rel="stylesheet" href="/static/css/maa.css">'
        '<section class="maa" id="hom3-maa">'
        '<div class="maa-bar"><span class="maa-brand">MASTER-AT-ARMS'
        '</span><span class="maa-sub">on-box AppSec; nothing leaves'
        '</span><span class="maa-alarm" id="maa-alarm" hidden></span>'
        '</div>'
        '<div class="maa-scanline">'
        '<input id="maa-root" value="." title="scan root"'
        ' placeholder="scan root (default: this tree)">'
        '<button type="button" id="maa-all" class="maa-mini">RUN ALL'
        '</button>'
        '<button type="button" id="maa-accept" class="maa-mini"'
        ' title="set current tree as hashwatch baseline">BASELINE'
        '</button>'
        '<button type="button" id="maa-verify" class="maa-mini">'
        'VERIFY CHAIN</button></div>'
        '<div class="maa-tools">' + buttons + '</div>'
        '<div class="maa-summary" id="maa-summary"></div>'
        '<div id="maa-findings" class="maa-scroll"></div>'
        '<div id="maa-pop" class="maa-pop" hidden></div>'
        '</section>'
        '<script src="/static/js/maa.js"></script>')
