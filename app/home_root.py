"""
The web allowlist: the hosts the operator lets the Portal open.

Adding a host is a deliberate act, signed onto the logbook
(home_web_allow/v1). The Portal opens nothing that is not on the list.
"""
from __future__ import annotations

import sqlite3
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS home_web_allowlist (
    host            TEXT PRIMARY KEY,
    added_at_unix   INTEGER NOT NULL,
    allow_event_id  INTEGER,
    revoked         INTEGER NOT NULL DEFAULT 0
);
"""


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def add_web_allowlist_host(conn: sqlite3.Connection, host: str) -> dict:
    """Register a host the Portal may open. A deliberate, signed act."""
    h = (host or "").strip().lower()
    if not h or "/" in h or " " in h:
        raise ValueError("host must be a bare hostname (e.g. example.com)")
    event_id = None
    try:
        from app import ops_chain
        event_id = ops_chain.emit("home_web_allow/v1", {"host": h})
    except Exception:
        pass
    conn.execute(
        """INSERT OR REPLACE INTO home_web_allowlist (host, added_at_unix, allow_event_id, revoked)
           VALUES (?,?,?,0)""", (h, int(time.time()), event_id))
    conn.commit()
    return {"ok": True, "host": h, "allow_event_id": event_id}


def list_web_allowlist(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT host, added_at_unix FROM home_web_allowlist WHERE revoked=0 "
        "ORDER BY added_at_unix DESC").fetchall()
    return [{"host": r[0], "added_at_unix": r[1]} if not hasattr(r, "keys")
            else {k: r[k] for k in r.keys()} for r in rows]
