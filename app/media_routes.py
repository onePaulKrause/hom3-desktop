"""
media_routes (v4j): the merged MEDIA surface -- one tab, two verbs.

STREAM and CREATE stop being separate tabs. The fragment leads with a
big two-word fork (STREAM / CREATE); the option is the whole screen, no
explanatory prose (house gate bigopt1). What you make lands where you
watch: CREATE captures client-side and POSTs to /media/save, which
records a SHA-256 so the file appears in STREAM immediately.

Thin HTTP layer over media_store. Registered by the apply hook.
ASCII-only. Soli Deo Gloria.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app import media_store as ms

router = APIRouter()


@router.get("/media/library")
async def media_library(request: Request):
    return {"items": ms.library(), "dir": ms._dir()}


@router.post("/media/save")
async def media_save(request: Request):
    kind = request.query_params.get("kind", "video")
    body = await request.body()
    try:
        r = ms.save_blob(kind, body)
    except ValueError as e:
        code = 413 if str(e) == "too large" else 400
        return JSONResponse({"ok": False, "error": str(e)}, code)
    return {"ok": True, "name": r["name"], "sha": r["sha"],
            "kind": r["kind"], "bytes": r["bytes"]}


@router.get("/media/blob")
async def media_blob(request: Request, name: str = ""):
    full = ms.blob_path(name)
    if not full:
        return JSONResponse({"ok": False, "error": "not found"}, 404)
    with open(full, "rb") as f:
        data = f.read()
    return HTMLResponse(content=data,
                        media_type="application/octet-stream")


@router.get("/media/fragment")
async def media_fragment(request: Request):
    return HTMLResponse(render_media_fragment())


def render_media_fragment() -> str:
    return (
        '<link rel="stylesheet" href="/static/css/media.css">'
        '<section class="media1" id="hom3-media">'
        '<div class="m1-fork" id="m1-fork">'
        '<button type="button" class="m1-opt m1-stream" data-mode="s">'
        '<span class="m1-verb">STREAM</span>'
        '<span class="m1-cap">watch . listen</span></button>'
        '<button type="button" class="m1-opt m1-create" data-mode="c">'
        '<span class="m1-verb">CREATE</span>'
        '<span class="m1-cap">record . make</span></button>'
        '</div>'
        '<div class="m1-shell" id="m1-shell" hidden>'
        '<div class="m1-seg"><button type="button" id="m1-seg-s"'
        ' class="m1-seg-b">STREAM</button>'
        '<button type="button" id="m1-seg-c" class="m1-seg-b">CREATE'
        '</button></div>'
        '<div id="m1-stream" class="m1-pane">'
        '<div id="m1-grid" class="m1-grid"></div></div>'
        '<div id="m1-create" class="m1-pane" hidden>'
        '<div class="m1-caps">'
        '<button type="button" class="m1-cap-b" data-kind="audio">'
        '<span class="m1-dot"></span>AUDIO<span class="m1-badge">'
        'sha256</span><span class="m1-timer"></span></button>'
        '<button type="button" class="m1-cap-b" data-kind="video">'
        '<span class="m1-dot"></span>VIDEO<span class="m1-badge">'
        'sha256</span><span class="m1-timer"></span></button>'
        '<button type="button" class="m1-cap-b" data-kind="screen">'
        '<span class="m1-dot"></span>SCREEN<span class="m1-badge">'
        'sha256</span><span class="m1-timer"></span></button>'
        '</div></div></div>'
        '</section>'
        '<script src="/static/js/media.js"></script>')
