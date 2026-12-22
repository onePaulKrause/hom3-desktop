"""
Inbox — verified messages from known peers.

Receives go through this module after envelope verification + trust check.
Operator reads from this module via /api/comms/inbox.

Schema lives in logbook.db so the inbox is forensically co-located with
the chain that signed every event surrounding each message.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any


INBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS logbook.comms_inbox (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id      TEXT NOT NULL UNIQUE,
    sender_pubkey   TEXT NOT NULL,
    sender_name     TEXT NOT NULL,
    recipient_pubkey TEXT,           -- nullable for broadcast
    kind            TEXT NOT NULL DEFAULT 'message/v1',
    body            TEXT NOT NULL,
    sender_ts       TEXT NOT NULL,   -- the sender's claimed timestamp
    received_ts     TEXT NOT NULL,   -- when we actually received it
    signature       TEXT NOT NULL,   -- preserved for replay verification
    is_read         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS logbook.idx_inbox_received
    ON comms_inbox(received_ts DESC);
CREATE INDEX IF NOT EXISTS logbook.idx_inbox_sender
    ON comms_inbox(sender_pubkey);
CREATE INDEX IF NOT EXISTS logbook.idx_inbox_unread
    ON comms_inbox(is_read, received_ts);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db(conn: sqlite3.Connection) -> None:
    """Create inbox tables.  Idempotent."""
    conn.executescript(INBOX_SCHEMA)


def store(
    conn: sqlite3.Connection,
    envelope: dict[str, Any],
) -> int:
    """Persist a verified envelope to the inbox.

    Caller MUST have already verified the signature and the trust check.
    Returns the inbox row id.  Idempotent on message_id (UNIQUE) -- duplicate
    delivery is silently ignored.

    The body is sealed at rest to this device's own message key when
    it can be (app/at_rest.py): the row keeps a line that says so, never
    the text. When it cannot be yet, the next unlock seals it.
    """
    record = None
    try:
        from app import at_rest
        record = at_rest.make(conn, "inbox", envelope["message_id"], envelope["body"])
    except Exception:
        record = None
    try:
        cur = conn.execute(
            """INSERT INTO logbook.comms_inbox
               (message_id, sender_pubkey, sender_name, recipient_pubkey,
                kind, body, sender_ts, received_ts, signature, is_read)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
            (
                envelope["message_id"],
                envelope["sender_pubkey"].lower(),
                envelope.get("sender_name", ""),
                envelope.get("recipient_pubkey"),
                envelope.get("kind", "message/v1"),
                at_rest.TEXT if record is not None else envelope["body"],
                envelope["ts"],
                _now_iso(),
                envelope["signature"],
            ),
        )
    except sqlite3.IntegrityError:
        # Duplicate message_id — already delivered, return existing id
        row = conn.execute(
            "SELECT id FROM logbook.comms_inbox WHERE message_id = ?",
            (envelope["message_id"],),
        ).fetchone()
        return row[0] if row else 0
    if record is not None:
        at_rest.put(conn, "inbox", envelope["message_id"], record)

    # Best-effort chain emission of message/v1 so receipt is in the chain
    try:
        from app import ops_chain
        ops_chain.emit_on(conn, "message/v1", {
            "direction": "received",
            "sender_pubkey": envelope["sender_pubkey"].lower(),
            "message_id": envelope["message_id"],
            "kind": envelope.get("kind", "message/v1"),
        })
    except Exception:
        pass

    return cur.lastrowid


def list_messages(
    conn: sqlite3.Connection,
    *,
    unread_only: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List inbox messages, newest first."""
    q = "SELECT * FROM logbook.comms_inbox"
    params: tuple = ()
    if unread_only:
        q += " WHERE is_read = 0"
    q += " ORDER BY received_ts DESC LIMIT ?"
    params = params + (limit,)
    rows = conn.execute(q, params).fetchall()
    out = []
    for r in rows:
        if hasattr(r, "keys"):
            out.append({k: r[k] for k in r.keys()})
        else:
            out.append({
                "id": r[0], "message_id": r[1],
                "sender_pubkey": r[2], "sender_name": r[3],
                "recipient_pubkey": r[4], "kind": r[5],
                "body": r[6], "sender_ts": r[7],
                "received_ts": r[8], "signature": r[9],
                "is_read": r[10],
            })
    # A body sealed at rest opens here while this device is unlocked;
    # otherwise the row says why it does not (app/at_rest.py)
    try:
        from app import at_rest
        at_rest.show_rows(conn, "inbox", out, "message_id", "body")
    except Exception:
        pass
    return out


def unread_count(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM logbook.comms_inbox WHERE is_read = 0"
    ).fetchone()
    return row[0] if row else 0


def mark_read(conn: sqlite3.Connection, message_id: str) -> bool:
    cur = conn.execute(
        "UPDATE logbook.comms_inbox SET is_read = 1 WHERE message_id = ?",
        (message_id,),
    )
    return cur.rowcount > 0


def get_message(
    conn: sqlite3.Connection, message_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM logbook.comms_inbox WHERE message_id = ?",
        (message_id,),
    ).fetchone()
    if row is None:
        return None
    if hasattr(row, "keys"):
        out = {k: row[k] for k in row.keys()}
    else:
        out = {
            "id": row[0], "message_id": row[1],
            "sender_pubkey": row[2], "sender_name": row[3],
            "recipient_pubkey": row[4], "kind": row[5],
            "body": row[6], "sender_ts": row[7],
            "received_ts": row[8], "signature": row[9],
            "is_read": row[10],
        }
    # Sealed at rest: opened while this device is unlocked (app/at_rest.py)
    try:
        from app import at_rest
        at_rest.show_rows(conn, "inbox", [out], "message_id", "body")
    except Exception:
        pass
    return out
