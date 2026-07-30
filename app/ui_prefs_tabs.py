"""
ui_prefs_tabs: per-theme tab visibility for HOM3 (v3u).

Extends the existing prefs rail (app/ui_prefs.py: THEMES, MAX_TABS,
_load/_write atomic JSON at data/ui_prefs.json) with a per-theme visible
tab set. Design, per operator brief:

  * DEFAULT IS EVERYTHING VISIBLE. Presets are strictly OPT-IN: they
    apply only when the operator explicitly chooses "Reset to preset"
    in Settings. A fresh install never changes the header.
  * After the operator saves a set, their checkbox edits are remembered
    SEPARATELY per theme and always win.
  * Every tab remains available to every theme; presets are starting
    points, not locks.
  * Forward-safe: a tab href not present in a stored set is treated as
    VISIBLE (so future/unknown tabs never silently vanish -- same rule
    the drag-reorder order uses).
  * LOCK is never hideable.

Storage shape added to data/ui_prefs.json:

    "tab_visibility": { "nautical": ["/","/helm",...], "cyber": [...] }
    "tab_seeded":     { "nautical": true, "cyber": true }
    "tab_edited":     { "nautical": true }   # operator has saved a set

Once a theme is EDITED, its stored set is authoritative: a tab absent
from it is hidden, even a brand-new one (the operator is now in control
of that theme's header). Before any edit, EVERY tab is visible --
nothing is ever hidden that the operator did not choose to hide.

ASCII-only. Int/str/list/bool payloads only. No new dependencies.
"""
from __future__ import annotations

# These mirror app/ui_prefs.py. Import from there in the tree; duplicated
# here as fallbacks so this module is testable stand-alone in the overlay.
try:
    from app.ui_prefs import (  # type: ignore
        MAX_TABS, THEMES, UiPrefsError, _load, _write,
    )
except Exception:  # overlay/test fallback
    THEMES = ("cyber", "corporate", "nautical", 'gamer', 'celestial')
    MAX_TABS = 40

    class UiPrefsError(Exception):
        pass

    import json
    import os

    _PREFS_PATH = os.environ.get(
        "HOM3_UI_PREFS", os.path.join("data", "ui_prefs.json"))

    def _load() -> dict:
        try:
            with open(_PREFS_PATH, "r", encoding="ascii") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _write(data: dict) -> None:
        os.makedirs(os.path.dirname(_PREFS_PATH) or ".", exist_ok=True)
        tmp = _PREFS_PATH + ".tmp"
        with open(tmp, "w", encoding="ascii") as f:
            json.dump(data, f, ensure_ascii=True, separators=(",", ":"),
                      sort_keys=True)
        os.replace(tmp, _PREFS_PATH)


LOCK_HREF = "/lock"

# Preset visible sets by theme. hrefs must match the nav template.
# A theme's preset is the STARTING set; operator edits override per theme.
# Any tab not listed here but present in the nav is still shown (the
# preset only pre-checks; it does not hide unknowns -- see visible_set).
PRESETS: dict[str, tuple[str, ...]] = {
    "nautical": (
        "/", "/helm", "/parlor", "/stars", "/logbook",
        "/legacy", "/comms", "/settings",
    ),
    "cyber": (
        "/", "/trade", "/arbie", "/paulie", "/parlor", "/stars",
        "/logbook", "/legacy", "/comms", "/settings",
    ),
    "corporate": (
        "/", "/parlor", "/logbook", "/legacy", "/settings",
    ),
}

# Tabs a preset deliberately turns OFF (so "not in preset" means hidden
# for these known specialty tabs, while genuinely unknown future tabs
# stay visible). This is what lets presets streamline the header.
PRESET_HIDES: dict[str, tuple[str, ...]] = {
    "nautical": ("/trade", "/arbie", "/paulie"),
    "cyber": ("/helm",),
    "corporate": ("/helm", "/trade", "/arbie", "/paulie", "/stars",
                  "/comms"),
}


def _norm_theme(theme: str) -> str:
    t = str(theme or "").strip().lower()
    if t not in THEMES:
        raise UiPrefsError(
            "unknown theme: " + t + " (themes: " + ", ".join(THEMES) + ")")
    return t


def _clean_hrefs(order) -> list[str]:
    out: list[str] = []
    if not isinstance(order, (list, tuple)):
        return out
    for item in list(order)[:MAX_TABS]:
        s = str(item)
        if s.startswith("/") and len(s) <= 32 and s not in out:
            out.append(s)
    return out


def get_all_visibility() -> dict:
    raw = _load().get("tab_visibility", {})
    return raw if isinstance(raw, dict) else {}


def _seeded_map() -> dict:
    raw = _load().get("tab_seeded", {})
    return raw if isinstance(raw, dict) else {}


def _edited_map() -> dict:
    raw = _load().get("tab_edited", {})
    return raw if isinstance(raw, dict) else {}


def is_edited(theme: str) -> bool:
    return bool(_edited_map().get(_norm_theme(theme)))


def get_stored_visibility(theme: str):
    """The operator's stored visible set for a theme, or None if the
    theme has never been seeded/edited."""
    t = _norm_theme(theme)
    v = get_all_visibility().get(t)
    if isinstance(v, list):
        return _clean_hrefs(v)
    return None


def ensure_seeded(theme: str) -> list[str]:
    """Compatibility shim: seeding no longer hides anything. Returns the
    operator's stored set if they have edited this theme, else []
    (meaning: everything visible). Never writes."""
    t = _norm_theme(theme)
    return get_stored_visibility(t) or []


def apply_preset(theme: str) -> list[str]:
    """EXPLICIT operator action (Settings -> Reset to preset): save the
    theme's preset as the operator's edited set. This is the only path
    by which a preset ever affects the header."""
    t = _norm_theme(theme)
    return set_visibility(t, PRESETS.get(t, ("/",)))


def set_visibility(theme: str, hrefs) -> list[str]:
    """Persist the operator's chosen visible set for a theme. LOCK is
    always kept. Marks the theme seeded so presets never re-apply."""
    t = _norm_theme(theme)
    chosen = _clean_hrefs(hrefs)
    if LOCK_HREF not in chosen:
        chosen.append(LOCK_HREF)
    data = _load()
    vis = data.get("tab_visibility")
    if not isinstance(vis, dict):
        vis = {}
    seeded = data.get("tab_seeded")
    if not isinstance(seeded, dict):
        seeded = {}
    edited = data.get("tab_edited")
    if not isinstance(edited, dict):
        edited = {}
    vis[t] = chosen
    seeded[t] = True
    edited[t] = True
    data["tab_visibility"] = vis
    data["tab_seeded"] = seeded
    data["tab_edited"] = edited
    _write(data)
    return chosen


def is_visible(theme: str, href: str) -> bool:
    """Forward-safe visibility test for one tab under a theme.

    Rules:
      * LOCK is always visible.
      * If the operator has EDITED this theme, the stored set is
        authoritative: in-set -> visible, absent -> hidden.
      * Otherwise: VISIBLE. No preset ever hides a tab by default.
    """
    t = _norm_theme(theme)
    h = str(href)
    if h == LOCK_HREF:
        return True
    if is_edited(t):
        stored = get_stored_visibility(t) or []
        return h in stored
    return True


def visible_set(theme: str, all_hrefs) -> list[str]:
    """Filter a full nav href list for a theme, preserving input order.
    Identity until the operator has edited the theme."""
    t = _norm_theme(theme)
    return [h for h in all_hrefs if is_visible(t, h)]


def preset_for(theme: str) -> list[str]:
    return list(PRESETS.get(_norm_theme(theme), ("/",)))
