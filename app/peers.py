"""
Trusted Nodes — peer registry for HOME.

Per Home v0 addendum §2: Trusted Nodes are addressed by their Ed25519
public key, not by hostname or IP. A peer is "known" when you've added
their pubkey to your registry. From that moment, any message that
verifies against their pubkey is trusted; everything else is treated
as a stranger.

This module holds the registry only: the data model and the `peer/v1`
events. Transport lives in the Comms modules.

Schema (in logbook.db for forensic isolation alongside other identity
primitives):

  trusted_nodes
    pubkey_hex      TEXT PRIMARY KEY    -- the peer's Ed25519 pubkey
    name            TEXT NOT NULL       -- operator's local label
    notes           TEXT
    trust_level     TEXT NOT NULL       -- 'family' | 'trusted' | 'known' | 'revoked'
    added_ts        TEXT NOT NULL
    last_seen_ts    TEXT                -- updated when a message arrives
    last_transport  TEXT                -- 'lora' | 'gateway' | 'sneakernet' | etc
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any


TRUST_LEVELS = ("family", "trusted", "known", "revoked")

SCHEMA = """
CREATE TABLE IF NOT EXISTS logbook.trusted_nodes (
    pubkey_hex      TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    notes           TEXT,
    trust_level     TEXT NOT NULL DEFAULT 'known',
    added_ts        TEXT NOT NULL,
    last_seen_ts    TEXT,
    last_transport  TEXT
);
CREATE INDEX IF NOT EXISTS logbook.idx_tn_trust
    ON trusted_nodes(trust_level);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db(conn: sqlite3.Connection) -> None:
    """Create the trusted_nodes table. Idempotent."""
    conn.executescript(SCHEMA)


def _validate_pubkey(pubkey_hex: str) -> str:
    """Normalize and sanity-check a pubkey hex string."""
    pk = pubkey_hex.strip().lower()
    if len(pk) != 64:
        raise ValueError(f"pubkey must be 32 bytes hex (64 chars), got {len(pk)}")
    try:
        bytes.fromhex(pk)
    except ValueError as exc:
        raise ValueError(f"pubkey not valid hex: {exc}") from exc
    return pk


def add_peer(
    conn: sqlite3.Connection,
    pubkey_hex: str,
    name: str,
    trust_level: str = "known",
    notes: str = "",
) -> dict[str, Any]:
    """Add a peer. Emits peer/v1 event signed by the device key.

    Idempotent on the same (pubkey, name) — second call updates trust_level
    and notes but doesn't re-emit.
    """
    pk = _validate_pubkey(pubkey_hex)
    if trust_level not in TRUST_LEVELS:
        raise ValueError(
            f"trust_level must be one of {TRUST_LEVELS}, got {trust_level!r}"
        )
    if not name or not name.strip():
        raise ValueError("name required")

    existing = conn.execute(
        "SELECT name, trust_level FROM logbook.trusted_nodes WHERE pubkey_hex = ?",
        (pk,),
    ).fetchone()

    if existing is not None:
        existing_name = existing[0] if not hasattr(existing, "keys") else existing["name"]
        existing_trust = existing[1] if not hasattr(existing, "keys") else existing["trust_level"]
        if existing_name == name and existing_trust == trust_level:
            return {"ok": True, "action": "noop", "pubkey": pk}
        conn.execute(
            "UPDATE logbook.trusted_nodes SET name=?, trust_level=?, notes=? "
            "WHERE pubkey_hex=?",
            (name, trust_level, notes, pk),
        )
        _emit_peer_event(conn, pk, name, trust_level, "updated")
        return {"ok": True, "action": "updated", "pubkey": pk}

    conn.execute(
        """INSERT INTO logbook.trusted_nodes
           (pubkey_hex, name, notes, trust_level, added_ts)
           VALUES (?, ?, ?, ?, ?)""",
        (pk, name, notes, trust_level, _now_iso()),
    )
    _emit_peer_event(conn, pk, name, trust_level, "added")
    return {"ok": True, "action": "added", "pubkey": pk}


def revoke_peer(conn: sqlite3.Connection, pubkey_hex: str) -> dict[str, Any]:
    """Mark a peer as revoked (don't delete — keep audit trail)."""
    pk = _validate_pubkey(pubkey_hex)
    cur = conn.execute(
        "UPDATE logbook.trusted_nodes SET trust_level='revoked' "
        "WHERE pubkey_hex=?",
        (pk,),
    )
    if cur.rowcount == 0:
        return {"ok": False, "error": "peer not found"}
    _emit_peer_event(conn, pk, "", "revoked", "revoked")
    return {"ok": True, "action": "revoked", "pubkey": pk}


def list_peers(
    conn: sqlite3.Connection,
    trust_level: str | None = None,
) -> list[dict[str, Any]]:
    q = "SELECT * FROM logbook.trusted_nodes"
    params: tuple = ()
    if trust_level:
        q += " WHERE trust_level = ?"
        params = (trust_level,)
    q += " ORDER BY added_ts DESC"
    rows = conn.execute(q, params).fetchall()
    out = []
    for r in rows:
        if hasattr(r, "keys"):
            out.append({k: r[k] for k in r.keys()})
        else:
            out.append({
                "pubkey_hex": r[0], "name": r[1], "notes": r[2],
                "trust_level": r[3], "added_ts": r[4],
                "last_seen_ts": r[5], "last_transport": r[6],
            })
    return out


def get_peer(
    conn: sqlite3.Connection, pubkey_hex: str
) -> dict[str, Any] | None:
    pk = _validate_pubkey(pubkey_hex)
    row = conn.execute(
        "SELECT * FROM logbook.trusted_nodes WHERE pubkey_hex=?", (pk,)
    ).fetchone()
    if row is None:
        return None
    if hasattr(row, "keys"):
        return {k: row[k] for k in row.keys()}
    return {
        "pubkey_hex": row[0], "name": row[1], "notes": row[2],
        "trust_level": row[3], "added_ts": row[4],
        "last_seen_ts": row[5], "last_transport": row[6],
    }


def update_last_seen(
    conn: sqlite3.Connection,
    pubkey_hex: str,
    transport: str,
) -> None:
    """Bump the last_seen_ts when a verified message arrives from this peer."""
    pk = _validate_pubkey(pubkey_hex)
    conn.execute(
        "UPDATE logbook.trusted_nodes SET last_seen_ts=?, last_transport=? "
        "WHERE pubkey_hex=?",
        (_now_iso(), transport, pk),
    )


def _emit_peer_event(conn: sqlite3.Connection, pk: str, name: str, trust_level: str, action: str) -> None:
    """Emit peer/v1 to the chain, on the caller's connection (with
    the row it is about, not on a second connection that waits for the
    first). Best-effort."""
    try:
        from app import ops_chain
        ops_chain.emit_on(conn, "peer/v1", {
            "action": action,
            "pubkey": pk,
            "name": name,
            "trust_level": trust_level,
        })
    except Exception:
        pass
