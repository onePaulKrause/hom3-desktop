"""
ui_prefs: operator UI preferences (themes first).

Preference state, not consequence: unsigned, stored as JSON under DATA_DIR,
atomic write (tmp + os.replace). The theme mechanism is the existing :root
token set in static/style.css -- a theme is a body[data-theme] override of
those tokens, so every page restyles coherently from one switch.

Themes:
  cyber      -- the phosphor house style (default)
  corporate  -- white/blue, matched to the HOM3 corporate pitch palette

ASCII-only.
"""
from __future__ import annotations

import os
import json
from typing import Any

THEMES = ("cyber", "corporate", "nautical", 'gamer', 'celestial')

MAX_TABS = 40


class UiPrefsError(Exception):
    pass


def _path() -> str:
    from app.config import DATA_DIR
    d = str(DATA_DIR)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "ui_prefs.json")


def _load() -> dict[str, Any]:
    p = _path()
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def get_theme() -> str:
    t = str(_load().get("theme", "cyber"))
    return t if t in THEMES else "corporate"


def set_theme(theme: str) -> str:
    t = str(theme or "").strip().lower()
    if t not in THEMES:
        raise UiPrefsError("unknown theme: " + t + " (themes: " + ", ".join(THEMES) + ")")
    data = _load()
    data["theme"] = t
    _write(data)
    return t


def get_tab_order() -> list[str]:
    """Saved header order as a list of hrefs (may be empty = template order)."""
    raw = _load().get("tab_order", [])
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw[:MAX_TABS]:
        s = str(item)
        if s.startswith("/") and len(s) <= 32 and s not in out:
            out.append(s)
    return out


def set_tab_order(order: list) -> list[str]:
    """Persist the header order. hrefs only; deduped; capped; atomic."""
    if not isinstance(order, list):
        raise UiPrefsError("order must be a list of hrefs")
    clean: list[str] = []
    for item in order[: MAX_TABS + 20]:
        s = str(item or "").strip()
        if not s.startswith("/") or len(s) > 32 or any(c in s for c in "<>\"' "):
            raise UiPrefsError("bad tab href: " + s[:40])
        if s not in clean:
            clean.append(s)
    if len(clean) > MAX_TABS:
        raise UiPrefsError("too many tabs")
    data = _load()
    data["tab_order"] = clean
    _write(data)
    return clean


def _write(data: dict) -> None:
    p = _path()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, p)
