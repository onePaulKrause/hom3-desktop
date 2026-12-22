"""
navbar_theme -- the bottom bar: per theme, set in Settings.

The narrow-screen bottom bar (static/overlay/narrownav.js, overlay line)
builds itself from GET /static/overlay/nav.json. The bar is HOM3 (the
dashboard), Projects, Comms, Sales and Music, the nautical theme adds Helm,
and the operator can change it in Settings. Studio's id is "creator", its
earlier name, so saved bars keep it.

The app serves that URL itself, from this module:
  - CATALOG is every page in the header, each with a real route, a short
    bar label and its own glyph
  - a theme's bar is the operator's saved list for that theme (Settings >
    BOTTOM BAR), else the default: HOM3, Projects, Comms, Sales, Music --
    the same five in the same places on every theme, with Helm after them
    on nautical
  - the menu (drawer) lists the bar's pages plus Settings
  - saved choices live in data/ui_bottom_bar.json (preference state, like
    ui_prefs.json: unsigned, atomic write). Nothing is written into the
    code tree.
The theme is the server's (ui_prefs), the same value <body data-theme>
carries, so the browser bar and any front end that fetches nav.json over
HTTP (HOM3OS) see the same list. The overlay files are untouched. The file
static/overlay/nav.json on disk is no longer read for the bar; it stays
where it is as the overlay's fallback if this responder is ever absent.

Glyphs: the overlay draws only its own eight icons, by name. Each item
here carries "icon" (the closest of those eight -- what a front end
without the painter shows) and "svg" (this page's own glyph, 24x24,
stroke-drawn like the overlay's). static/js/hom3_bar_glyphs.js paints the
"svg" glyphs into the bar the overlay built; its table is generated from
CATALOG and a test keeps the two identical.

Pure module: no FastAPI at import. ASCII-only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

NAV_PATH = "/static/overlay/nav.json"
CONFIG_NAME = "ui_bottom_bar.json"
THEMES = ("cyber", "corporate", "nautical", "gamer", "celestial")
MIN_ITEMS = 1
MAX_ITEMS = 6

_SOLID = " fill='currentColor' stroke='none'"

# id, bar label, picker name, href, overlay fallback icon, own glyph.
# Order = header order. Every href is a page route in app/main.py
# (tests/test_navbar_theme.py checks the list against the tree's routes
# when main.py is present).
CATALOG = (
    {"id": "dashboard", "label": "HOM3", "name": "HOM3 (dashboard)", "href": "/", "icon": "home",
     "svg": "<rect x='8' y='2.5' width='8' height='8' rx='1.4'" + _SOLID + "/>"
            "<rect x='3' y='13' width='8' height='8' rx='1.4'" + _SOLID + "/>"
            "<rect x='13' y='13' width='8' height='8' rx='1.4'" + _SOLID + "/>"},
    {"id": "parlor", "label": "Parlor", "name": "Parlor", "href": "/parlor", "icon": "comms",
     "svg": "<rect x='9' y='3' width='6' height='11' rx='3'/>"
            "<path d='M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3M8.5 21h7'/>"},
    {"id": "paul", "label": "Trade", "name": "Trade", "href": "/paul", "icon": "studio",
     "svg": "<path d='M3 17l6-6 4 4 8-8'/><path d='M15 7h6v6'/>"},
    {"id": "paulie", "label": "Trade bot", "name": "Trade (bot)", "href": "/paulie", "icon": "agents",
     "svg": "<rect x='5' y='9' width='14' height='10' rx='2'/><circle cx='12' cy='4.2' r='1.2'/>"
            "<path d='M12 9V5.4M9.5 13.5v1M14.5 13.5v1M2.5 13v3M21.5 13v3'/>"},
    {"id": "arby", "label": "Arbie", "name": "Arbie", "href": "/arby", "icon": "studio",
     "svg": "<path d='M4 8h15M15 4l4 4-4 4M20 16H5M9 12l-4 4 4 4'/>"},
    {"id": "research", "label": "Research", "name": "Research", "href": "/research", "icon": "library",
     "svg": "<circle cx='11' cy='11' r='6.5'/><path d='M16 16l5 5'/>"},
    {"id": "vc", "label": "VC", "name": "VC", "href": "/vc", "icon": "agents",
     "svg": "<rect x='3' y='7.5' width='18' height='12.5' rx='2'/>"
            "<path d='M9 7.5v-2a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2M3 13h18'/>"},
    {"id": "projects", "label": "Projects", "name": "Projects", "href": "/projects", "icon": "studio",
     "svg": "<rect x='5' y='4.5' width='14' height='16.5' rx='2'/>"
            "<path d='M9 4.5v-1a.5.5 0 0 1 .5-.5h5a.5.5 0 0 1 .5.5v1"
            "M8.5 11l1.5 1.5 2.5-2.5M8.5 16l1.5 1.5 2.5-2.5M15 11.5h1M15 16.5h1'/>"},
    {"id": "library", "label": "Library", "name": "Library", "href": "/library", "icon": "library",
     "svg": "<path d='M5 19.5V6a2 2 0 0 1 2-2h12v14H7a2 2 0 0 0-2 2z'/>"
            "<path d='M5 19.5A2.5 2.5 0 0 0 7.5 22H19'/>"},
    {"id": "vault", "label": "Vault", "name": "Vault", "href": "/vault", "icon": "gear",
     "svg": "<rect x='5' y='10.5' width='14' height='10' rx='2'/>"
            "<path d='M8 10.5v-3a4 4 0 0 1 8 0v3M12 14.5V17'/>"},
    {"id": "stars", "label": "Stars", "name": "Stars", "href": "/stars", "icon": "helm",
     "svg": "<path d='M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z'/>"},
    {"id": "audit", "label": "Audit", "name": "Audit", "href": "/audit", "icon": "library",
     "svg": "<path d='M6 3h8.5L19 7.5V21H6z'/><path d='M14 3v5h5M9 14.5l2 2 4-4'/>"},
    {"id": "sandbox", "label": "Sandbox", "name": "Sandbox", "href": "/sandbox", "icon": "studio",
     "svg": "<path d='M12 3l8 4.5v9L12 21l-8-4.5v-9z'/><path d='M4 7.5l8 4.5 8-4.5M12 12v9'/>"},
    {"id": "lastlight", "label": "LastLight", "name": "LastLight", "href": "/lastlight", "icon": "helm",
     "svg": "<path d='M12 3c.5 3 4.5 5 4.5 10a4.5 4.5 0 0 1-9 0c0-2 1-3.5 2-4.5"
            ".3 1.5 1 2.5 2 2.5 0-3-1-5 .5-8z'/>"},
    {"id": "terminal", "label": "Terminal", "name": "Terminal", "href": "/terminal", "icon": "studio",
     "svg": "<rect x='3' y='4.5' width='18' height='15' rx='2'/><path d='M7 9.5l3 2.5-3 2.5M12.5 15H17'/>"},
    {"id": "portal", "label": "Portal", "name": "Portal", "href": "/portal", "icon": "helm",
     "svg": "<circle cx='12' cy='12' r='8.5'/>"
            "<path d='M3.5 12h17M12 3.5c2.8 2.8 2.8 14.2 0 17M12 3.5c-2.8 2.8-2.8 14.2 0 17'/>"},
    {"id": "media", "label": "Media", "name": "Media", "href": "/media", "icon": "studio",
     "svg": "<rect x='3' y='5' width='18' height='14' rx='2'/><path d='M10 9.2v5.6l4.8-2.8z'/>"},
    {"id": "stream", "label": "Stream", "name": "Stream", "href": "/stream", "icon": "comms",
     "svg": "<circle cx='12' cy='12' r='1.8'/>"
            "<path d='M8.2 8.2a5.4 5.4 0 0 0 0 7.6M15.8 8.2a5.4 5.4 0 0 1 0 7.6"
            "M5.3 5.3a9.5 9.5 0 0 0 0 13.4M18.7 5.3a9.5 9.5 0 0 1 0 13.4'/>"},
    {"id": "music", "label": "Music", "name": "Music", "href": "/music", "icon": "studio",
     "svg": "<circle cx='7' cy='17.5' r='2.4'" + _SOLID + "/>"
            "<circle cx='17' cy='15.5' r='2.4'" + _SOLID + "/>"
            "<path d='M9.4 17.5V6.2l10-2.2v11.5'/><path d='M9.4 9.6l10-2.2'/>"},
    # Studio: your releases stamped in your logbook (a
    # record, read from its label side). The id stays "creator".
    {"id": "creator", "label": "Studio", "name": "Studio", "href": "/creator", "icon": "studio",
     "svg": "<circle cx='12' cy='12' r='8.5'/><circle cx='12' cy='12' r='2.4'/>"
            "<path d='M12 6.2a5.8 5.8 0 0 1 5.8 5.8'/>"},
    {"id": "marketing", "label": "Create", "name": "Create", "href": "/marketing", "icon": "studio",
     "svg": "<path d='M4 20l4-1L19 8l-3-3L5 16l-1 4z'/><path d='M13 7l3 3'/>"},
    {"id": "arcade", "label": "Arcade", "name": "Arcade", "href": "/arcade", "icon": "studio",
     "svg": "<rect x='2.5' y='7.5' width='19' height='10' rx='5'/>"
            "<path d='M7.5 10.5v4M5.5 12.5h4M15 11.5h.01M17.5 13.5h.01'/>"},
    {"id": "nft", "label": "NFT", "name": "NFT", "href": "/nft", "icon": "library",
     "svg": "<path d='M12 3l7.8 4.5v9L12 21l-7.8-4.5v-9z'/><path d='M12 8.5l3 3.5-3 3.5-3-3.5z'/>"},
    {"id": "memorabilia", "label": "Memorabilia", "name": "Memorabilia", "href": "/memorabilia", "icon": "library",
     "svg": "<circle cx='12' cy='15.5' r='5'/><path d='M8 3h8M8 3l2.3 7.8M16 3l-2.3 7.8'/>"},
    {"id": "security", "label": "Security", "name": "Security", "href": "/security", "icon": "gear",
     "svg": "<path d='M12 3l7.5 2.8v5.7c0 4.3-3.2 7.6-7.5 8.9-4.3-1.3-7.5-4.6-7.5-8.9V5.8z'/>"
            "<path d='M9 12l2.2 2.2 4-4.2'/>"},
    {"id": "sales", "label": "Sales", "name": "Sales", "href": "/sales", "icon": "agents",
     "svg": "<circle cx='12' cy='12' r='8.5'/>"
            "<path d='M14.8 9.2c-.5-1-1.5-1.5-2.8-1.5-1.6 0-2.8.9-2.8 2.1 0 1.3 1.1 1.8 2.8 2.2"
            "s2.8 1 2.8 2.3c0 1.2-1.2 2.1-2.8 2.1-1.3 0-2.4-.6-2.9-1.6M12 6v1.700M12 16.4V18'/>"},
    {"id": "messages", "label": "Messages", "name": "Messages", "href": "/messages", "icon": "comms",
     "svg": "<rect x='3' y='5.5' width='18' height='13' rx='2'/><path d='M3.5 7.5l8.5 6 8.5-6'/>"},
    {"id": "comms", "label": "Comms", "name": "Comms", "href": "/comms", "icon": "comms",
     "svg": "<path d='M4 5h16v11H9l-5 4V5z'/>"},
    {"id": "solsurfer", "label": "SolSurfer", "name": "SolSurfer", "href": "/solsurfer", "icon": "helm",
     "svg": "<path d='M3 9c2.2 0 2.2-2.5 4.5-2.5S9.8 9 12 9s2.2-2.5 4.5-2.5S18.8 9 21 9"
            "M3 15.5c2.2 0 2.2-2.5 4.5-2.5S9.8 15.5 12 15.5s2.2-2.5 4.5-2.5S18.8 15.5 21 15.5'/>"},
    {"id": "legacy", "label": "Legacy", "name": "Legacy", "href": "/legacy", "icon": "agents",
     "svg": "<circle cx='12' cy='5' r='2.2'/><circle cx='6' cy='18.5' r='2.2'/><circle cx='18' cy='18.5' r='2.2'/>"
            "<path d='M12 7.2V11M6 16.3V14a3 3 0 0 1 3-3h6a3 3 0 0 1 3 3v2.3'/>"},
    {"id": "helm", "label": "Helm", "name": "Helm", "href": "/helm", "icon": "helm",
     "svg": "<circle cx='12' cy='12' r='7'/><circle cx='12' cy='12' r='2.4'/>"
            "<path d='M12 3v4M12 17v4M3 12h4M17 12h4M6.2 6.2l2.6 2.6M17.8 6.2l-2.6 2.6"
            "M6.2 17.8l2.6-2.6M17.8 17.8l-2.6-2.6'/>"},
    {"id": "ethos", "label": "Ethos", "name": "Ethos", "href": "/ethos", "icon": "library",
     "svg": "<path d='M12 4v16M8 20h8M5.5 7.5h13M5.5 7.5L3 13.5a2.7 2.7 0 0 0 5 0z"
            "M18.5 7.5L16 13.5a2.7 2.7 0 0 0 5 0z'/>"},
    {"id": "settings", "label": "Settings", "name": "Settings", "href": "/settings", "icon": "gear",
     "svg": "<circle cx='12' cy='12' r='3.4'/>"
            "<path d='M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5 5l2.1 2.1M16.9 16.9L19 19"
            "M19 5l-2.1 2.1M7.1 16.9L5 19'/>"},
)
BY_ID = {c["id"]: c for c in CATALOG}

# The same five on every theme. Helm belongs to nautical; it goes last so
# the others keep their places and stay on screen on a narrow phone.
DEFAULT_BAR = ("dashboard", "projects", "comms", "sales", "music")
THEME_DEFAULT = {"nautical": DEFAULT_BAR + ("helm",)}


class BarError(Exception):
    """An operator-facing refusal (bad list)."""


def _theme(theme) -> str:
    return str(theme or "").strip().lower()


def default_bar(theme) -> list:
    return list(THEME_DEFAULT.get(_theme(theme), DEFAULT_BAR))


def config_path() -> Path:
    from app.config import DATA_DIR
    return Path(str(DATA_DIR)) / CONFIG_NAME


def load_config(path=None) -> dict:
    """{'themes': {theme: [ids]}} -- empty when nothing is saved or the file
    is unreadable (the defaults then apply; a bad file never breaks the bar)."""
    p = Path(path) if path is not None else config_path()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"themes": {}}
    themes = raw.get("themes") if isinstance(raw, dict) else None
    return {"themes": themes if isinstance(themes, dict) else {}}


def save_config(cfg: dict, path=None) -> None:
    p = Path(path) if path is not None else config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"version": 1, "themes": cfg.get("themes", {})},
                              indent=1) + "\n", encoding="ascii")
    os.replace(tmp, p)


def _known(ids) -> list:
    """Known ids only, first occurrence kept, capped. Lenient: used when
    reading a saved list (a page removed by a later cut drops out quietly)."""
    out = []
    if isinstance(ids, (list, tuple)):
        for x in ids:
            s = str(x)
            if s in BY_ID and s not in out:
                out.append(s)
    return out[:MAX_ITEMS]


def clean_items(items) -> list:
    """Strict: what Settings may save. Raises BarError with a plain reason."""
    if not isinstance(items, (list, tuple)):
        raise BarError("the bar must be a list of pages")
    out = []
    for x in items:
        s = str(x or "").strip()
        if not s:
            continue                      # an empty slot
        if s not in BY_ID:
            raise BarError("unknown page: %s" % s[:40])
        if s not in out:
            out.append(s)
    if len(out) < MIN_ITEMS:
        raise BarError("pick at least one page for the bar")
    if len(out) > MAX_ITEMS:
        raise BarError("the bar holds at most %d buttons" % MAX_ITEMS)
    return out


def is_custom(theme, cfg=None) -> bool:
    cfg = cfg if cfg is not None else load_config()
    return bool(_known(cfg["themes"].get(_theme(theme))))


def bar_for(theme, cfg=None) -> list:
    """The page ids on `theme`'s bar: the saved list, else the default."""
    cfg = cfg if cfg is not None else load_config()
    saved = _known(cfg["themes"].get(_theme(theme)))
    return saved or default_bar(theme)


def set_bar(items, theme, scope: str = "theme", path=None) -> list:
    """Save the bar for `theme`, or for every theme (scope='all')."""
    ids = clean_items(items)
    t = _theme(theme)
    if scope not in ("theme", "all"):
        raise BarError("scope must be 'theme' or 'all'")
    if scope == "theme" and t not in THEMES:
        raise BarError("unknown theme: %s" % t[:24])
    cfg = load_config(path)
    for name in (THEMES if scope == "all" else (t,)):
        cfg["themes"][name] = list(ids)
    save_config(cfg, path)
    return ids


def reset_bar(theme, scope: str = "theme", path=None) -> list:
    """Drop the saved list for `theme` (or all); the defaults apply again."""
    t = _theme(theme)
    if scope not in ("theme", "all"):
        raise BarError("scope must be 'theme' or 'all'")
    cfg = load_config(path)
    if scope == "all":
        cfg["themes"] = {}
    else:
        cfg["themes"].pop(t, None)
    save_config(cfg, path)
    return default_bar(t)


def _item(page_id: str) -> dict:
    c = BY_ID[page_id]
    return {"id": c["id"], "label": c["label"], "href": c["href"],
            "match": c["href"], "icon": c["icon"], "svg": c["svg"]}


def manifest(theme, cfg=None) -> dict:
    """The nav.json body the overlay (or any front end) reads."""
    t = _theme(theme)
    ids = bar_for(t, cfg)
    drawer = [] if "settings" in ids else [_item("settings")]
    return {
        "_note": "Served by the app per theme (app/navbar_theme.py). "
                 "Change the bar in Settings > BOTTOM BAR.",
        "_theme": t,
        "items": [_item(i) for i in ids],
        "drawer_extra": drawer,
    }


def current_theme() -> str:
    try:
        from app import ui_prefs
        return ui_prefs.get_theme()
    except Exception:
        return "corporate"


def render(theme=None, cfg=None) -> bytes:
    """The nav.json body for `theme` (default: the server's theme)."""
    t = current_theme() if theme is None else theme
    return json.dumps(manifest(t, cfg), indent=1).encode("ascii")


def glyph_table() -> dict:
    """id -> glyph. The painter script's table is generated from this."""
    return {c["id"]: c["svg"] for c in CATALOG}


def install(app) -> None:
    """Register the per-theme nav.json responder and the Settings routes
    (call at import time, from app/main.py)."""
    from starlette.responses import Response

    @app.middleware("http")
    async def _themed_navbar(request, call_next):
        if request.method == "GET" and request.url.path == NAV_PATH:
            try:
                body = render()
            except Exception:
                body = None               # fall through to the file on disk
            if body is not None:
                return Response(body, media_type="application/json",
                                headers={"Cache-Control": "no-store"})
        return await call_next(request)

    # The bar is cosmetic: a problem mounting its Settings routes must never
    # stop HOM3 from starting. The bar then still shows (default or saved);
    # only the Settings tile reports that it could not load.
    try:
        from app.navbar_routes import router
        app.include_router(router)
    except Exception as exc:
        import logging
        logging.getLogger("hom3.navbar").warning(
            "bottom bar: Settings routes not mounted (%s); the bar itself "
            "still works", exc)
