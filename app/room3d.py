"""
room3d: the spatial shell's layout store (Drop 1 of the immersive UI).

The Parlor renders the EXISTING rooms as live paintings on the walls of a
3D room (pure CSS3D, no vendor engine, airgap-clean). This module owns:

  - the PANEL REGISTRY: which routes may hang on a wall (id -> route/title/
    icon/kind). Panels are the real pages, embedded live -- placement never
    forks their implementation (flexible placement WITHOUT breaking use).
  - the LAYOUT: per-room JSON under DATA_DIR/room3d/<room>.json mapping
    panel id -> {wall, slot}. Preference state, not consequence: unsigned,
    code-separate-from-state, atomic write (tmp + os.replace), never-clobber
    by construction (one file per room, replaced whole).

Walls: 'left' | 'back' | 'right', 4 slots each (0..3). Unplaced panels sit
on the shelf and can be hung in curation mode. ASCII-only.
"""
from __future__ import annotations

import os
import json
import re
from typing import Any

WALLS = ("left", "back", "right")
SLOTS_PER_WALL = 4
_ROOM_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")

# The house: each room has its own accent (the room's "paint"), grid tint,
# doors (title, destination), and default hang. Layouts persist per room.
ROOMS: dict[str, dict[str, Any]] = {
    "parlor": {
        "name": "Parlor", "accent": "#7CFFB0", "grid": "124,255,176",
        "doors": [("Office", "office"), ("Library Hall", "libraryhall")],
    },
    "office": {
        "name": "Office", "accent": "#6FD8FF", "grid": "111,216,255",
        "doors": [("Parlor", "parlor"), ("Library Hall", "libraryhall")],
    },
    "libraryhall": {
        "name": "Library Hall", "accent": "#FFC97A", "grid": "255,201,122",
        "doors": [("Parlor", "parlor"), ("Office", "office")],
    },
}

# id -> (route, title, icon, kind)   kind: 'tool' | 'display'
PANELS: dict[str, tuple[str, str, str, str]] = {
    "dashboard": ("/",          "Dashboard",  "\u25a4", "display"),
    "research":  ("/research",  "Research",   "\u2315", "tool"),
    "projects":  ("/projects",  "Projects",   "\u2611", "tool"),
    "library":   ("/library",   "Library",    "\u25a5", "display"),
    "vault":     ("/vault",     "Vault",      "\u25a3", "tool"),
    "paulie":    ("/paulie",    "Paulie",     "\u2696", "display"),
    "terminal":  ("/terminal",  "Terminal",   ">_",     "tool"),
    "portal":    ("/portal",    "Portal",     "\u2316", "tool"),
    "lastlight": ("/lastlight", "LastLight",  "\u2600", "tool"),
    "arcade":    ("/arcade",    "Arcade",     "\u2b21", "tool"),
    "stars":     ("/stars",     "Stars",      "\u2726", "display"),
    "audit":     ("/audit",     "Audit",      "\u2263", "display"),
    "media":     ("/media",     "Media",      "\u25b6", "display"),
    "settings":  ("/settings",  "Settings",   "\u2699", "tool"),
    "ethos":     ("/ethos",     "Ethos",      "\u2020", "display"),
    "legacy":    ("/legacy",    "Legacy",     "\u267e", "display"),
}

DEFAULT_LAYOUTS: dict[str, dict[str, dict[str, Any]]] = {
    "parlor": {
        "dashboard": {"wall": "left", "slot": 0},
        "research":  {"wall": "left", "slot": 1},
        "projects":  {"wall": "left", "slot": 2},
        "library":   {"wall": "left", "slot": 3},
        "paulie":    {"wall": "back", "slot": 0},
        "terminal":  {"wall": "back", "slot": 1},
        "portal":    {"wall": "back", "slot": 2},
        "lastlight": {"wall": "back", "slot": 3},
        "vault":     {"wall": "right", "slot": 0},
        "stars":     {"wall": "right", "slot": 1},
        "audit":     {"wall": "right", "slot": 2},
        "media":     {"wall": "right", "slot": 3},
    },
    "office": {
        "terminal":  {"wall": "back", "slot": 1},
        "portal":    {"wall": "back", "slot": 2},
        "research":  {"wall": "left", "slot": 0},
        "projects":  {"wall": "left", "slot": 1},
        "vault":     {"wall": "left", "slot": 2},
        "settings":  {"wall": "left", "slot": 3},
        "dashboard": {"wall": "right", "slot": 0},
        "paulie":    {"wall": "right", "slot": 1},
        "audit":     {"wall": "right", "slot": 2},
    },
    "libraryhall": {
        "ethos":     {"wall": "back", "slot": 0},
        "library":   {"wall": "back", "slot": 1},
        "media":     {"wall": "back", "slot": 2},
        "stars":     {"wall": "left", "slot": 0},
        "audit":     {"wall": "left", "slot": 1},
        "research":  {"wall": "left", "slot": 2},
        "dashboard": {"wall": "right", "slot": 0},
        "arcade":    {"wall": "right", "slot": 1},
        "lastlight": {"wall": "right", "slot": 2},
    },
}

# back-compat name used by the Parlor's first drop
DEFAULT_LAYOUT = DEFAULT_LAYOUTS["parlor"]


class Room3dError(Exception):
    pass


def _path(room: str) -> str:
    from app.config import DATA_DIR
    if not _ROOM_RE.match(room or "") or room not in ROOMS:
        raise Room3dError("no such room")
    d = os.path.join(str(DATA_DIR), "room3d")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, room + ".json")


def _validate(panels: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    taken: set[tuple[str, int]] = set()
    for pid, pos in (panels or {}).items():
        if pid not in PANELS:
            continue                      # unknown ids dropped, not fatal
        wall = str((pos or {}).get("wall", ""))
        try:
            slot = int((pos or {}).get("slot", -1))
        except Exception:
            slot = -1
        if wall not in WALLS or not (0 <= slot < SLOTS_PER_WALL):
            raise Room3dError("bad placement for '%s'" % pid)
        key = (wall, slot)
        if key in taken:
            raise Room3dError("two paintings on one hook: %s slot %d" % key)
        taken.add(key)
        out[pid] = {"wall": wall, "slot": slot}
    return out


SEALED_WHEN_LOCKED = frozenset({"terminal", "portal", "settings", "vault", "audit"})


def _sealed_ids() -> set[str]:
    """Rooms that show a lock until the office is unlocked. When unlocked,
    nothing is sealed. Import is lazy to avoid a cycle with ops_chain."""
    try:
        from app import ops_chain
        if ops_chain.is_unlocked():
            return set()
    except Exception:
        pass
    return set(SEALED_WHEN_LOCKED)


def get_layout(room: str) -> dict[str, Any]:
    """Saved layout merged over the registry; unknown ids dropped."""
    p = _path(room)
    defaults = DEFAULT_LAYOUTS.get(room, {})
    placed = dict(defaults)
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                saved = json.load(f)
            placed = _validate(saved.get("panels", {}))
        except Room3dError:
            raise
        except Exception:
            placed = dict(defaults)         # unreadable file -> defaults
    sealed = _sealed_ids()
    panels = []
    for pid, (route, title, icon, kind) in PANELS.items():
        pos = placed.get(pid)
        panels.append({"id": pid, "route": route, "title": title,
                       "icon": icon, "kind": kind,
                       "wall": pos["wall"] if pos else None,
                       "slot": pos["slot"] if pos else None,
                       "sealed": pid in sealed})
    meta = ROOMS[room]
    return {"room": room, "name": meta["name"], "accent": meta["accent"],
            "grid": meta["grid"],
            "doors": [{"title": t, "to": to} for (t, to) in meta["doors"]],
            "walls": list(WALLS),
            "slots_per_wall": SLOTS_PER_WALL, "panels": panels}


def save_layout(room: str, panels: dict[str, Any]) -> dict[str, Any]:
    """Validate + atomic write. Whole-file replace; state, not code."""
    clean = _validate(panels)
    p = _path(room)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "panels": clean}, f, indent=1)
    os.replace(tmp, p)
    return get_layout(room)


def reset_layout(room: str) -> dict[str, Any]:
    p = _path(room)
    if os.path.isfile(p):
        os.remove(p)
    return get_layout(room)
