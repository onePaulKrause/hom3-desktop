"""HOM3 Studio routes: the Studio tab's endpoints. ASCII-only.

Every route sits behind the office browser gate like the rest of HOM3. JSON
routes also apply the same-origin rule (app/music_routes.py keeps it
identical to app/main.py's). The media routes (a file's bytes, the cover,
the proof kit) are loaded by <audio>/<video>/<img> or a download, which send
no Origin header; for those the office cookie (HttpOnly, SameSite=Strict) is
the gate, as for Music and Library media.

  GET  /api/creator/releases                  every release, newest first
  GET  /api/creator/releases/{id}             one release
  POST /api/creator/releases                  {op: create|update|delete|remove_file|
                                               move_file|stamp, ...}
  POST /api/creator/releases/{id}/check       the stamp, checked now
  POST /api/creator/upload?release=&name=[&cover=1]   a file as the request body
  GET  /api/creator/file/{id}?name=           a file of the release (Range)
  GET  /api/creator/text/{id}?name=           a .txt/.md file's words (JSON)
  GET  /api/creator/cover/{id}                the release's cover
  GET  /api/creator/kit/{id}                  the proof kit (a zip; stamped only)

Releases you were sent (app/creator_received.py):

  GET  /api/creator/received                  what HOM3 keeps, and the keys you named
  GET  /api/creator/received/{id}[?check=0]   one of them, checked now
  POST /api/creator/upload/received?name=     a proof kit (.zip) as the request body:
                                              checked with HOM3's own checker, kept
                                              only when everything checks (under
                                              /api/creator/upload, the path
                                              app/security.py lets carry large files)
  POST /api/creator/received                  {op: remove, id} | {op: name_key, key, name}
  POST /api/creator/received/block            {id, height}: fetch that one Bitcoin
                                              block's header from the block sources and
                                              compare it with the kit's proof (a click;
                                              refused under airgap)
  GET  /api/creator/received/file/{id}?name=  a file of it (Range); PDFs download
  GET  /api/creator/received/text/{id}?name=  a .txt/.md file's words (JSON)
  GET  /api/creator/received/cover/{id}       its cover

A received release's files come from someone else: they are sent with
"Content-Security-Policy: sandbox" and nosniff, by the type their name says,
and are only ever played, shown as a picture, read as text or downloaded.

Stamping signs with the device key the office door (or POST
/api/session/unlock) unlocked; when it is locked the answer is 423 with
"locked": true, and the page asks for the home PIN.
"""
from __future__ import annotations

import asyncio
import functools
import os

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app import creator
from app import creator_received as received
from app import music
from app.music_routes import _same_origin

router = APIRouter()


def _err(e) -> JSONResponse:
    out = {"ok": False, "error": e.message}
    out.update(getattr(e, "extra", {}) or {})
    return JSONResponse(out, status_code=e.code, headers={"Cache-Control": "no-store"})


def _ok(data: dict) -> JSONResponse:
    out = {"ok": True}
    out.update(data)
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


def _guard(request: Request):
    if _same_origin(request):
        return None
    return JSONResponse({"ok": False, "error": "same-origin only"}, status_code=403)


# ----------------------------------------------------------------- reads
@router.get("/api/creator/releases")
def creator_releases(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    return _ok(creator.releases())


@router.get("/api/creator/releases/{release_id}")
def creator_release(release_id: str, request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        return _ok({"release": creator.get(release_id)})
    except creator.CreatorError as e:
        return _err(e)


@router.post("/api/creator/releases/{release_id}/check")
def creator_check(release_id: str, request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        return _ok({"check": creator.check(release_id)})
    except creator.CreatorError as e:
        return _err(e)


@router.get("/api/creator/text/{release_id}")
def creator_text(release_id: str, request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        return _ok(creator.text_of(release_id, request.query_params.get("name", "")))
    except creator.CreatorError as e:
        return _err(e)


# ---------------------------------------------------------------- writes
@router.post("/api/creator/releases")
def creator_change(request: Request, payload: dict = Body(default={})):
    bad = _guard(request)
    if bad:
        return bad
    op = str(payload.get("op", ""))
    rid = str(payload.get("id", ""))
    try:
        if op == "create":
            return _ok({"release": creator.create(payload.get("title"), payload.get("artist"))})
        if op == "update":
            return _ok({"release": creator.update(rid, payload.get("title"), payload.get("artist"),
                                                  payload.get("notes"))})
        if op == "delete":
            creator.delete(rid)
            return _ok({"deleted": rid})
        if op == "remove_file":
            return _ok({"release": creator.remove_file(rid, str(payload.get("name", "")))})
        if op == "move_file":
            return _ok({"release": creator.move_file(rid, str(payload.get("name", "")), payload.get("to"))})
        if op == "stamp":
            return _ok({"release": creator.stamp(rid)})
        return JSONResponse({"ok": False, "error": "op: create, update, delete, remove_file, move_file or stamp"},
                            status_code=400)
    except creator.CreatorError as e:
        return _err(e)


@router.post("/api/creator/upload")
async def creator_upload(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    q = request.query_params
    try:
        up = creator.Upload(q.get("release", ""), q.get("name", ""), cover=q.get("cover") == "1")
    except creator.CreatorError as e:
        return _err(e)
    try:
        async for chunk in request.stream():
            if chunk:
                up.write(chunk)
        rel = up.finish()
    except creator.CreatorError as e:
        return _err(e)
    except Exception:
        up.abort()
        return JSONResponse({"ok": False, "error": "the upload stopped before the end; nothing was kept"},
                            status_code=500)
    return _ok({"release": rel})


# ----------------------------------------------------------------- media
def _send(path: str, ctype: str, request: Request, download: str = "", extra: dict | None = None) -> Response:
    size = os.path.getsize(path)
    common = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store",
              "X-Content-Type-Options": "nosniff"}
    common.update(extra or {})
    if download:
        common["Content-Disposition"] = 'attachment; filename="%s"' % download.replace('"', "")
    rng = music.parse_range(request.headers.get("range"), size) if size else None
    if rng == "bad":
        return Response(status_code=416, headers=dict(common, **{"Content-Range": "bytes */%d" % size}))
    if rng is None:
        return StreamingResponse(music.read_chunks(path, 0, size - 1) if size else iter([b""]),
                                 media_type=ctype, headers=dict(common, **{"Content-Length": str(size)}))
    start, end = rng
    return StreamingResponse(music.read_chunks(path, start, end), status_code=206, media_type=ctype,
                             headers=dict(common, **{"Content-Length": str(end - start + 1),
                                                     "Content-Range": "bytes %d-%d/%d" % (start, end, size)}))


@router.get("/api/creator/file/{release_id}")
def creator_file(release_id: str, request: Request):
    try:
        path, kind, ctype = creator.file_path(release_id, request.query_params.get("name", ""))
    except creator.CreatorError as e:
        return Response(status_code=e.code)
    dl = request.query_params.get("download") == "1"
    name = os.path.basename(path)
    safe = "".join(ch for ch in name if 32 <= ord(ch) < 127) or "file"
    return _send(path, ctype, request, safe if dl else "")


@router.get("/api/creator/cover/{release_id}")
def creator_cover(release_id: str, request: Request):
    try:
        path, kind, ctype = creator.cover_path(release_id)
    except creator.CreatorError as e:
        return Response(status_code=e.code)
    return _send(path, ctype, request)


@router.get("/api/creator/kit/{release_id}")
def creator_kit(release_id: str, request: Request):
    try:
        path, name = creator.proof_kit(release_id)
    except creator.CreatorError as e:
        return _err(e)
    size = os.path.getsize(path)

    def stream():
        try:
            for chunk in music.read_chunks(path, 0, size - 1):
                yield chunk
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    return StreamingResponse(stream(), media_type="application/zip",
                             headers={"Content-Length": str(size), "Cache-Control": "private, no-store",
                                      "X-Content-Type-Options": "nosniff",
                                      "Content-Disposition": 'attachment; filename="%s"' % name.replace('"', "")})


# ------------------------------------------- releases you were sent
_SANDBOX = {"Content-Security-Policy": "sandbox"}


async def _off_loop(fn, *args):
    """Run blocking work (unzipping, hashing) off the event loop."""
    return await asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, *args))


async def _fetch_block(height: int) -> dict:
    """One Bitcoin block's header from the block sources, checked
    (app/anchor_proofs.py). Tests replace this."""
    from app import anchor_proofs
    return await anchor_proofs.fetch_block(height)


@router.get("/api/creator/received")
def received_list(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    return _ok(received.listing())


@router.get("/api/creator/received/{release_id}")
def received_one(release_id: str, request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        return _ok({"release": received.get(release_id, check=request.query_params.get("check") != "0")})
    except creator.CreatorError as e:
        return _err(e)


@router.post("/api/creator/received")
def received_change(request: Request, payload: dict = Body(default={})):
    bad = _guard(request)
    if bad:
        return bad
    op = str(payload.get("op", ""))
    try:
        if op == "remove":
            received.remove(str(payload.get("id", "")))
            return _ok({"removed": str(payload.get("id", ""))})
        if op == "name_key":
            received.name_key(payload.get("key"), payload.get("name"))
            return _ok({"keys": received.listing()["keys"]})
        return JSONResponse({"ok": False, "error": "op: remove or name_key"}, status_code=400)
    except creator.CreatorError as e:
        return _err(e)


@router.post("/api/creator/received/block")
async def received_block(request: Request, payload: dict = Body(default={})):
    bad = _guard(request)
    if bad:
        return bad
    rid = str(payload.get("id", ""))
    try:
        want = await _off_loop(received.block_wanted, rid, payload.get("height"))
        blk = await _fetch_block(want["height"])
        rel = await _off_loop(received.record_block, rid, blk)
    except creator.CreatorError as e:
        return _err(e)
    except Exception as e:
        status, message = getattr(e, "status", None), getattr(e, "message", None)
        if isinstance(status, int) and isinstance(message, str):      # anchor_proofs.AnchorError
            return JSONResponse({"ok": False, "error": message}, status_code=status,
                                headers={"Cache-Control": "no-store"})
        raise
    match = blk["merkle_root"] == want["merkle_root"] and want["hash"] in (None, blk["hash"])
    return _ok({"release": rel, "block": {"height": blk["height"], "hash": blk["hash"], "match": match,
                                          "confirmations": blk["confirmations"], "sources": blk["sources"],
                                          "time_utc": blk["time_utc"]}})


@router.post("/api/creator/upload/received")
async def received_upload(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        up = received.Intake(request.query_params.get("name", ""))
    except creator.CreatorError as e:
        return _err(e)
    try:
        async for chunk in request.stream():
            if chunk:
                up.write(chunk)
        res = await _off_loop(up.finish)
    except creator.CreatorError as e:
        up.abort()
        return _err(e)
    except Exception:
        up.abort()
        return JSONResponse({"ok": False, "error": "the upload stopped before the end; nothing was kept"},
                            status_code=500)
    return _ok(res)


@router.get("/api/creator/received/file/{release_id}")
def received_file(release_id: str, request: Request):
    try:
        path, kind, ctype = received.file_path(release_id, request.query_params.get("name", ""))
    except creator.CreatorError as e:
        return Response(status_code=e.code)
    name = os.path.basename(path)
    safe = "".join(ch for ch in name if 32 <= ord(ch) < 127 and ch not in '"\\') or "file"
    inline = kind in ("audio", "video", "image") and request.query_params.get("download") != "1"
    return _send(path, ctype if inline else "application/octet-stream", request, "" if inline else safe, _SANDBOX)


@router.get("/api/creator/received/cover/{release_id}")
def received_cover(release_id: str, request: Request):
    try:
        path, kind, ctype = received.cover_path(release_id)
    except creator.CreatorError as e:
        return Response(status_code=e.code)
    return _send(path, ctype, request, "", _SANDBOX)


@router.get("/api/creator/received/text/{release_id}")
def received_text(release_id: str, request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        return _ok(received.text_of(release_id, request.query_params.get("name", "")))
    except creator.CreatorError as e:
        return _err(e)
