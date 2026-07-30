"""
routes_appearance_v3u: tab-visibility endpoints for HOM3 (v3u).

Mirrors the existing /api/ui/* prefs rail (theme, tab order). Register
these on the app alongside the current UI-prefs routes. All state goes
through app/ui_prefs_tabs.py (atomic JSON at data/ui_prefs.json).

Endpoints:
  POST /api/ui/tab-visibility        {theme, tabs:[href...]} -> saved set
  POST /api/ui/tab-visibility/reset  {theme}                 -> preset set

The theme picker already posts to the existing POST /api/ui/theme; no
change needed there. This module only adds the visibility endpoints and
a helper to compute template context for the appearance partial.

ASCII-only. No new dependencies (FastAPI already in the tree).
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app import ui_prefs_tabs as tv

router = APIRouter()


def _current_theme(request: Request) -> str:
    # Prefer the app's existing theme accessor; fall back to prefs file.
    try:
        from app.ui_prefs import get_theme  # type: ignore
        return get_theme()
    except Exception:
        pass
    try:
        import json
        import os
        p = os.environ.get("HOM3_UI_PREFS", os.path.join("data", "ui_prefs.json"))
        with open(p, "r", encoding="ascii") as f:
            return str(json.load(f).get("theme", "nautical"))
    except Exception:
        return "nautical"


@router.post("/api/ui/tab-visibility")
async def set_tab_visibility(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    theme = body.get("theme") or _current_theme(request)
    tabs = body.get("tabs", [])
    try:
        saved = tv.set_visibility(theme, tabs)
    except tv.UiPrefsError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return {"ok": True, "theme": theme, "tabs": saved}


@router.post("/api/ui/tab-visibility/reset")
async def reset_tab_visibility(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    theme = body.get("theme") or _current_theme(request)
    try:
        t = tv._norm_theme(theme)
    except tv.UiPrefsError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    # Reset = EXPLICIT operator opt-in: apply this theme's preset as
    # their saved set. Presets never apply any other way.
    applied = tv.apply_preset(t)
    return {"ok": True, "theme": t, "tabs": applied}


def appearance_context(request: Request, nav_tabs: list) -> dict:
    """Build the context the _appearance_v3u.html partial expects.
    nav_tabs is the app's full list of {href,label} nav entries."""
    theme = _current_theme(request)
    checked = {t["href"]: tv.is_visible(theme, t["href"]) for t in nav_tabs}
    return {
        "current_theme": theme,
        "nav_tabs": nav_tabs,
        "tab_checked": checked,
        "lock_href": tv.LOCK_HREF,
    }


@router.get("/api/ui/tab-visibility")
async def get_tab_visibility(request: Request, hrefs: str = ""):
    """Visible subset of the given nav hrefs for the current theme --
    consumed by the boot script to filter the header client-side."""
    theme = _current_theme(request)
    cand = [h for h in hrefs.split(",") if h]
    if not cand:
        cand = tv.preset_for(theme)
    return {"theme": theme, "visible": tv.visible_set(theme, cand)}


def _label(href: str) -> str:
    name = href.strip("/") or "home"
    return name.replace("-", " ").upper()


@router.get("/api/ui/appearance-fragment")
async def appearance_fragment(request: Request, hrefs: str = ""):
    """Markup for the Appearance section, mounted into Settings by the
    boot script (integration lives in-app; behavior wired client-side
    via data attributes)."""
    theme = _current_theme(request)
    cand = [h for h in hrefs.split(",") if h]
    if not cand:
        seen = []
        for t in tv.THEMES:
            for h in tv.PRESETS.get(t, ()):
                if h not in seen:
                    seen.append(h)
            for h in tv.PRESET_HIDES.get(t, ()):
                if h not in seen:
                    seen.append(h)
        cand = seen
    if tv.LOCK_HREF not in cand:
        cand.append(tv.LOCK_HREF)
    mark = ('<span class="mark"><svg width="22" height="22" '
            'viewBox="0 0 3 3"><rect x="0" y="2" width="1" height="1" '
            'fill="currentColor"/><rect x="1" y="1" width="1" '
            'height="1" fill="currentColor"/><rect x="2" y="0" '
            'width="1" height="1" fill="currentColor"/></svg></span>')
    cards = []
    for key, tag in (("nautical", "brass &amp; tide"),
                     ("cyber", "phosphor"), ("corporate", "clean")):
        active = " is-active" if theme == key else ""
        checked = " checked" if theme == key else ""
        cards.append(
            '<label class="theme-card theme-%s%s">'
            '<input type="radio" name="theme" value="%s"%s '
            'data-theme-radio>'
            '<span class="theme-preview bg-%s">'
            '<span class="hom3-banner">%s'
            '<span class="hom3-wordmark">HOM3</span></span></span>'
            '<span class="theme-name">%s <em>%s</em></span></label>'
            % (key, active, key, checked, key, mark, key.upper(), tag))
    toggles = []
    for h in cand:
        vis = tv.is_visible(theme, h)
        lock = h == tv.LOCK_HREF
        toggles.append(
            '<label class="tab-toggle%s">'
            '<input type="checkbox" value="%s"%s%s data-tab-check>'
            '<span class="tab-label">%s</span></label>'
            % (" is-locked" if lock else "", h,
               " checked" if (vis or lock) else "",
               " disabled" if lock else "", _label(h)))
    html = (
        '<section class="appearance"><h2 class="section-title">'
        'Appearance</h2>'
        '<fieldset class="theme-picker"><legend>Theme</legend>'
        '<div class="theme-options">' + "".join(cards) + '</div>'
        '</fieldset>'
        '<fieldset class="tab-presets"><legend>Header tabs for '
        + theme.upper() + '</legend>'
        '<p class="hint">Each theme starts from a preset, then '
        'remembers your choices. Every tab stays available to every '
        'theme. LOCK is always shown.</p>'
        '<div class="tab-grid">' + "".join(toggles) + '</div>'
        '<div class="tab-actions">'
        '<button type="button" class="btn-primary" data-tab-save>'
        'Save tabs</button>'
        '<button type="button" class="btn-ghost" data-tab-reset>'
        'Reset to preset</button>'
        '<span class="tab-status" data-tab-status role="status"></span>'
        '</div></fieldset></section>')
    return HTMLResponse(html)
