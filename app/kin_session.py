"""
kin_session: who is playing. v6c kin fix.

The active member is a PREFERENCE (who is at the keyboard), stored
unsigned under DATA_DIR exactly like ui_prefs -- switching identities is
not a consequence. Consequences stay where they were: every charchain
write still passes the office confirm gate, and a character genesis
binds member identity on-chain (signed).

"" (empty) == the operator. Any other value must be the pubkey of a
member forged in Legacy. Invalid or stale values resolve to "".
ASCII-only.
"""
from __future__ import annotations

import json
import os
from typing import Any

_FILE = "kin_session.json"


def _path() -> str:
    from app.config import DATA_DIR
    d = str(DATA_DIR)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, _FILE)


def _members() -> list[dict[str, Any]]:
    from app import legacy
    try:
        return list(legacy.state().get("members") or [])
    except Exception:
        return []


def is_valid(member: str) -> bool:
    m = str(member or "")
    if m == "":
        return True
    return any(x.get("pubkey") == m for x in _members())


def active() -> str:
    try:
        with open(_path(), "r", encoding="utf-8") as f:
            m = str((json.load(f) or {}).get("active", ""))
    except Exception:
        m = ""
    return m if is_valid(m) else ""


def set_active(member: str) -> dict[str, Any]:
    m = str(member or "").strip()
    if not is_valid(m):
        raise ValueError("unknown member; forge kin in Legacy first")
    p = _path()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"active": m}, f)
    os.replace(tmp, p)
    return state()


def display_name(member: str) -> str:
    m = str(member or "")
    if m == "":
        return "Operator"
    for x in _members():
        if x.get("pubkey") == m:
            return str(x.get("name", "?"))
    return "?"


def state() -> dict[str, Any]:
    a = active()
    roster: list[dict[str, Any]] = [
        {"member": "", "name": "Operator", "role": "operator"}]
    for x in _members():
        roster.append({"member": str(x.get("pubkey", "")),
                       "name": str(x.get("name", "?")),
                       "role": str(x.get("role", "kid"))})
    return {"active": a, "active_name": display_name(a), "members": roster}
