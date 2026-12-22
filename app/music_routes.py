"""HOM3 Music routes: the MUSIC tab's endpoints. ASCII-only.

Every route sits behind the office browser gate like the rest of HOM3.
JSON routes also apply the same-origin rule app/main.py uses for its own
settings routes. The two media routes (a song's bytes, its cover) are
loaded by <audio>/<img>, which send no Origin header; for those the office
cookie (HttpOnly, SameSite=Strict) is the gate, as for Library media.

  GET  /api/music/state                 stations, folders, scan, airgap
  GET  /api/music/library               songs (no file system paths)
  POST /api/music/scan                  rescan your folders (background)
  POST /api/music/folders               {op: add|remove, path}
  GET  /api/music/file/{id}             the song, seekable (Range)
  GET  /api/music/cover/{id}            embedded or folder cover art
  POST /api/music/upload?name=          the song as the request body
  POST /api/music/delete                {id} -- songs added here only
  POST /api/music/stations              {op: add|remove|favorite|restore}
  POST /api/music/stations/import       {text} of an M3U or PLS file
  POST /api/music/heard                 {op: add|remove|clear, title, station}
  GET  /api/music/nowplaying?url=       the song a station is on now
  GET  /api/music/directory?q=          station search (Radio Browser)
  GET  /api/music/directory/browse?by=tag|country|top&value=&page=
                                        stations by style, by country, or
                                        the most played (Radio Browser)
  GET  /api/music/lyrics/{id}           a song's words, from its own tags or
                                        a text file next to it (no network)
  GET  /api/music/lists                 playlists in brief, liked song ids
  GET  /api/music/lists/{id}            one list's songs ("liked" or a playlist)
  GET  /api/music/lists/{id}/export     {name, text} of an M3U8 to save
  POST /api/music/lists                 {op: like|unlike|create|rename|delete|
                                         add|remove|move, ...}
  POST /api/music/lists/import?name=    an M3U / M3U8 file as the request body
"""
from __future__ import annotations

from urllib.parse import urlparse

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app import music
from app import music_lists
from app import music_tags

router = APIRouter()
_LOOPBACK = ("127.0.0.1", "::1", "localhost")


def _same_origin(request: Request) -> bool:
    """The house rule (app/main.py _is_same_origin), kept identical."""
    host = (request.headers.get("host") or "").strip().lower()
    origin = (request.headers.get("origin") or "").strip().lower()
    referer = (request.headers.get("referer") or "").strip().lower()
    if not host:
        return False
    matched = False
    if origin:
        if origin not in ("http://" + host, "https://" + host):
            return False
        matched = True
    if referer:
        try:
            parsed = urlparse(referer)
        except Exception:
            return False
        if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != host:
            return False
        matched = True
    if matched:
        return True
    client = getattr(request, "client", None)
    return ((client.host if client else "") or "") in _LOOPBACK


def _err(code: int, msg: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg}, status_code=code)


def _ok(data: dict) -> JSONResponse:
    out = {"ok": True}
    out.update(data)
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


def _guard(request: Request):
    return None if _same_origin(request) else _err(403, "same-origin only")


# ----------------------------------------------------------------- reads
@router.get("/api/music/state")
def music_state(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    return _ok(music.state())


@router.get("/api/music/library")
def music_library(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    st = music.scan_status()
    if st["scanned_at"] is None and not st["running"]:
        music.start_scan()                      # first visit: look once
        st = music.scan_status()
    return _ok({"tracks": music.tracks(), "scan": st})


@router.post("/api/music/scan")
def music_scan(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    started = music.start_scan()
    return _ok({"started": started, "scan": music.scan_status()})


@router.post("/api/music/folders")
def music_folders(request: Request, payload: dict = Body(default={})):
    bad = _guard(request)
    if bad:
        return bad
    op = str(payload.get("op", ""))
    try:
        if op == "add":
            fl = music.add_folder(payload.get("path"))
        elif op == "remove":
            fl = music.remove_folder(str(payload.get("path", "")))
        else:
            return _err(400, "op: add or remove")
    except music.MusicError as e:
        return _err(e.code, e.message)
    music.start_scan()
    return _ok({"folders": fl, "suggested": music.suggested_folders(), "scan": music.scan_status()})


# ----------------------------------------------------------------- media
@router.get("/api/music/file/{track_id}")
def music_file(track_id: str, request: Request):
    try:
        path = music.track_path(track_id)
    except music.MusicError as e:
        return _err(e.code, e.message)
    import os
    size = os.path.getsize(path)
    ctype = music_tags.AUDIO_TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream")
    rng = music.parse_range(request.headers.get("range"), size)
    common = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store",
              "X-Content-Type-Options": "nosniff"}
    if rng == "bad":
        return Response(status_code=416, headers=dict(common, **{"Content-Range": "bytes */%d" % size}))
    if rng is None:
        return StreamingResponse(music.read_chunks(path, 0, size - 1), media_type=ctype,
                                 headers=dict(common, **{"Content-Length": str(size)}))
    start, end = rng
    return StreamingResponse(music.read_chunks(path, start, end), status_code=206, media_type=ctype,
                             headers=dict(common, **{"Content-Length": str(end - start + 1),
                                                     "Content-Range": "bytes %d-%d/%d" % (start, end, size)}))


@router.get("/api/music/cover/{track_id}")
def music_cover(track_id: str, request: Request):
    try:
        data, mime = music.cover_for(track_id)
    except music.MusicError as e:
        return Response(status_code=e.code)
    return Response(content=data, media_type=mime,
                    headers={"Cache-Control": "private, max-age=3600"})


# ---------------------------------------------------------------- writes
@router.post("/api/music/upload")
async def music_upload(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        up = music.Upload(request.query_params.get("name", ""))
    except music.MusicError as e:
        return _err(e.code, e.message)
    try:
        async for chunk in request.stream():
            if chunk:
                up.write(chunk)
        track = up.finish()
    except music.MusicError as e:
        return _err(e.code, e.message)
    except Exception:
        up.abort()
        return _err(500, "the upload stopped before the end; nothing was kept")
    return _ok({"track": track})


@router.post("/api/music/delete")
def music_delete(request: Request, payload: dict = Body(default={})):
    bad = _guard(request)
    if bad:
        return bad
    try:
        music.delete_upload(str(payload.get("id", "")))
    except music.MusicError as e:
        return _err(e.code, e.message)
    return _ok({})


@router.post("/api/music/stations")
def music_stations(request: Request, payload: dict = Body(default={})):
    bad = _guard(request)
    if bad:
        return bad
    op = str(payload.get("op", ""))
    try:
        if op == "add":
            music.add_station(payload.get("name"), payload.get("url"), payload.get("tags"))
        elif op == "remove":
            music.remove_station(str(payload.get("id", "")))
        elif op == "favorite":
            music.set_favorite(str(payload.get("id", "")), bool(payload.get("on")))
        elif op == "restore":
            music.restore_presets()
        else:
            return _err(400, "op: add, remove, favorite or restore")
    except music.MusicError as e:
        return _err(e.code, e.message)
    return _ok({"stations": music.stations(), "hidden": len(music.load_config()["hidden"])})


@router.post("/api/music/stations/import")
def music_import(request: Request, payload: dict = Body(default={})):
    bad = _guard(request)
    if bad:
        return bad
    try:
        res = music.import_playlist(str(payload.get("text", "")))
    except music.MusicError as e:
        return _err(e.code, e.message)
    return _ok({"added": res["added"], "skipped": res["skipped"], "stations": music.stations()})


@router.post("/api/music/heard")
def music_heard(request: Request, payload: dict = Body(default={})):
    bad = _guard(request)
    if bad:
        return bad
    op = str(payload.get("op", ""))
    try:
        if op == "add":
            music.note_heard(payload.get("title"), payload.get("station", ""))
        elif op == "remove":
            music.forget_heard(str(payload.get("title", "")))
        elif op == "clear":
            music.forget_heard(None)
        else:
            return _err(400, "op: add, remove or clear")
    except music.MusicError as e:
        return _err(e.code, e.message)
    return _ok({"heard": music.load_config()["heard"]})


# ---------------------------------------------------------- network reads
@router.get("/api/music/nowplaying")
def music_nowplaying(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        res = music.now_playing(request.query_params.get("url", ""))
    except music.MusicError as e:
        return _err(e.code, e.message)
    return _ok({"now": res})


@router.get("/api/music/directory")
def music_directory(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        res = music.directory_search(request.query_params.get("q", ""))
    except music.MusicError as e:
        return _err(e.code, e.message)
    return _ok({"results": res})


@router.get("/api/music/directory/browse")
def music_directory_browse(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    q = request.query_params
    try:
        res = music.directory_browse(q.get("by", ""), q.get("value", ""), q.get("page", "0"))
    except music.MusicError as e:
        return _err(e.code, e.message)
    return _ok(res)


@router.get("/api/music/lyrics/{track_id}")
def music_lyrics(track_id: str, request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        return _ok({"lyrics": music.lyrics(track_id)})
    except music.MusicError as e:
        return _err(e.code, e.message)


# ------------------------------------------------- playlists, liked songs
@router.get("/api/music/lists")
def music_lists_all(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    return _ok(music_lists.overview())


@router.get("/api/music/lists/{list_id}")
def music_list_one(list_id: str, request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        return _ok({"list": music_lists.get_list(list_id)})
    except music.MusicError as e:
        return _err(e.code, e.message)


@router.get("/api/music/lists/{list_id}/export")
def music_list_export(list_id: str, request: Request):
    bad = _guard(request)
    if bad:
        return bad
    try:
        return _ok(music_lists.export_m3u(list_id))
    except music.MusicError as e:
        return _err(e.code, e.message)


_LIST_OPS = ("like", "unlike", "create", "rename", "delete", "add", "remove", "move")


@router.post("/api/music/lists")
def music_lists_change(request: Request, payload: dict = Body(default={})):
    bad = _guard(request)
    if bad:
        return bad
    op = str(payload.get("op", ""))
    lid = str(payload.get("list", ""))
    try:
        if op in ("like", "unlike"):
            out = music_lists.like(payload.get("ids"), op == "like")
        elif op == "create":
            out = music_lists.create(payload.get("name"), payload.get("ids"))
        elif op == "rename":
            out = music_lists.rename(lid, payload.get("name"))
        elif op == "delete":
            out = music_lists.delete(lid)
        elif op == "add":
            out = music_lists.add(lid, payload.get("ids"))
        elif op == "remove":
            out = music_lists.remove(lid, payload.get("index"), payload.get("id"))
        elif op == "move":
            out = music_lists.move(lid, payload.get("index"), payload.get("to"), payload.get("id"))
        else:
            return _err(400, "op: " + ", ".join(_LIST_OPS))
    except music.MusicError as e:
        return _err(e.code, e.message)
    out = dict(out or {})
    out["lists"] = music_lists.overview()
    if op in ("rename", "add", "remove", "move"):
        try:
            out["list"] = music_lists.get_list(lid)
        except music.MusicError:
            pass
    return _ok(out)


@router.post("/api/music/lists/import")
async def music_lists_import(request: Request):
    bad = _guard(request)
    if bad:
        return bad
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > music_lists.MAX_IMPORT_CHARS:
            return _err(413, "that playlist file is larger than 1 MB")
    try:
        out = music_lists.import_m3u(request.query_params.get("name", ""),
                                     music_lists.decode_m3u(raw))
    except music.MusicError as e:
        return _err(e.code, e.message)
    out["lists"] = music_lists.overview()
    return _ok(out)
