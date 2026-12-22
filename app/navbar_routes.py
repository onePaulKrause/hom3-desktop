"""
navbar_routes -- Settings > BOTTOM BAR endpoints.

Mounted by app.navbar_theme.install(), which app/main.py already calls.

  GET  /api/ui/bottom_bar          -> {theme, items, default, custom,
                                       catalog, max}
  POST /api/ui/bottom_bar          {items: [page ids], scope: "theme"|"all"}
  POST /api/ui/bottom_bar/reset    {scope: "theme"|"all"}

Which pages sit on the bar is a layout preference, like the tile order
and the theme: same-origin is the gate (the same rule app/main.py applies
to its own settings routes), plus the office browser gate every route
sits behind once a PIN exists. No PIN prompt. The theme edited is always
the server's current theme, so what you save is what you see.
ASCII-only.
"""
from __future__ import annotations

from urllib.parse import urlparse

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from app import navbar_theme as nt

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store, max-age=0"}


_LOOPBACK = ("127.0.0.1", "::1", "localhost")


def _same_origin(request: Request) -> bool:
    """The house rule (app/main.py _is_same_origin), kept identical here:
    an Origin or Referer that names another site is refused; one that names
    this site is accepted; with neither header, only a loopback caller is."""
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


def _refuse(code: int, msg: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg}, status_code=code,
                        headers=_NO_STORE)


def _state(theme: str) -> dict:
    cfg = nt.load_config()
    return {
        "ok": True,
        "theme": theme,
        "items": nt.bar_for(theme, cfg),
        "default": nt.default_bar(theme),
        "custom": nt.is_custom(theme, cfg),
        "max": nt.MAX_ITEMS,
        "catalog": [{"id": c["id"], "name": c["name"], "label": c["label"],
                     "href": c["href"]} for c in nt.CATALOG],
    }


@router.get("/api/ui/bottom_bar")
def bottom_bar_get(request: Request):
    if not _same_origin(request):
        return _refuse(403, "same-origin only")
    return JSONResponse(_state(nt.current_theme()), headers=_NO_STORE)


@router.post("/api/ui/bottom_bar")
def bottom_bar_set(request: Request, payload: dict = Body(default={})):
    if not _same_origin(request):
        return _refuse(403, "same-origin only")
    theme = nt.current_theme()
    scope = str(payload.get("scope") or "theme")
    try:
        nt.set_bar(payload.get("items"), theme, scope)
    except nt.BarError as e:
        return _refuse(400, str(e))
    except Exception as e:
        return _refuse(500, "could not save the bar: %s" % str(e)[:120])
    out = _state(theme)
    out["scope"] = scope
    return JSONResponse(out, headers=_NO_STORE)


@router.post("/api/ui/bottom_bar/reset")
def bottom_bar_reset(request: Request, payload: dict = Body(default={})):
    if not _same_origin(request):
        return _refuse(403, "same-origin only")
    theme = nt.current_theme()
    scope = str(payload.get("scope") or "theme")
    try:
        nt.reset_bar(theme, scope)
    except nt.BarError as e:
        return _refuse(400, str(e))
    except Exception as e:
        return _refuse(500, "could not reset the bar: %s" % str(e)[:120])
    out = _state(theme)
    out["scope"] = scope
    return JSONResponse(out, headers=_NO_STORE)
