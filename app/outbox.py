"""
Outbox — queued outbound messages with bounded retry.

Delivery:
  - Exponential backoff: 30s, 1min, 5min, 30min, 2hr, 12hr
  - After 24 hours of failed delivery, mark as delivery_failed
  - Failed messages stay in operator view, never silently deleted
  - Operator can manually retry (resets backoff) or delete
  - No infinite retry loops on permanently-unreachable peers

States:
  pending      — newly queued, never attempted
  retrying     — at least one attempt has failed, waiting for next slot
  sent         — successfully delivered (200 OK from recipient)
  delivery_failed — 24h elapsed since first attempt, no more auto retries
  cancelled    — operator manually deleted from outbox

The retry scheduler is invoked by the anchor scheduler's tick loop (every
60s) — same SCHEDULER_TICK_SECONDS cadence, no new background task.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore

from app.net import guarded_async_client, guarded_client

# Backoff schedule in seconds.  After exhausting, status becomes delivery_failed.
BACKOFF_SECONDS: tuple[int, ...] = (
    30,          # 30s
    60,          # 1min
    300,         # 5min
    1800,        # 30min
    7200,        # 2hr
    43200,       # 12hr
)

# After this many seconds since first attempt, give up automatic retries
GIVE_UP_AFTER_SECONDS = 24 * 3600  # 24 hours

VALID_STATUSES = (
    "pending", "retrying", "sent", "delivery_failed", "cancelled",
)


OUTBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS logbook.comms_outbox (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id          TEXT NOT NULL UNIQUE,
    envelope_json       TEXT NOT NULL,        -- the full signed envelope to POST
    destination_url     TEXT NOT NULL,        -- the recipient's gateway URL
    destination_pubkey  TEXT,                  -- nullable for ad-hoc URLs
    status              TEXT NOT NULL DEFAULT 'pending',
    attempt_count       INTEGER NOT NULL DEFAULT 0,
    first_attempt_ts    TEXT,                  -- ISO timestamp of first try
    last_attempt_ts     TEXT,                  -- ISO timestamp of last try
    next_attempt_ts     TEXT,                  -- when to retry next
    last_error          TEXT,                  -- last error message for debugging
    created_ts          TEXT NOT NULL,
    sent_ts             TEXT                   -- nullable; when status -> sent
);
CREATE INDEX IF NOT EXISTS logbook.idx_outbox_status
    ON comms_outbox(status, next_attempt_ts);
CREATE INDEX IF NOT EXISTS logbook.idx_outbox_created
    ON comms_outbox(created_ts DESC);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _next_attempt_for(attempt_count: int) -> datetime | None:
    """Compute next attempt time given how many attempts have already happened.

    Returns None if we've exhausted the backoff schedule.
    """
    if attempt_count >= len(BACKOFF_SECONDS):
        return None
    return _now() + timedelta(seconds=BACKOFF_SECONDS[attempt_count])


def init_db(conn: sqlite3.Connection) -> None:
    """Create outbox table.  Idempotent."""
    conn.executescript(OUTBOX_SCHEMA)


def enqueue(
    conn: sqlite3.Connection,
    *,
    envelope: dict[str, Any],
    destination_url: str,
    destination_pubkey: str | None = None,
) -> int:
    """Add a signed envelope to the outbox.  Returns the row id."""
    if not envelope.get("message_id"):
        raise ValueError("envelope missing message_id")
    if not destination_url:
        raise ValueError("destination_url required")

    cur = conn.execute(
        """INSERT INTO logbook.comms_outbox
           (message_id, envelope_json, destination_url, destination_pubkey,
            status, created_ts, next_attempt_ts)
           VALUES (?, ?, ?, ?, 'pending', ?, ?)""",
        (
            envelope["message_id"],
            json.dumps(envelope, sort_keys=True, separators=(",", ":")),
            destination_url,
            destination_pubkey,
            _now_iso(),
            _now_iso(),    # pending = attempt immediately
        ),
    )

    # Best-effort chain emission of outbox/v1
    try:
        from app import ops_chain
        ops_chain.emit_on(conn, "outbox/v1", {
            "action": "queued",
            "message_id": envelope["message_id"],
            "destination_url": destination_url,
        })
    except Exception:
        pass

    return cur.lastrowid


def due_for_attempt(
    conn: sqlite3.Connection, limit: int = 20,
) -> list[dict[str, Any]]:
    """List outbox rows due for delivery attempt right now.

    Includes 'pending' (never tried) and 'retrying' (backoff slot reached).
    """
    rows = conn.execute(
        """SELECT * FROM logbook.comms_outbox
           WHERE status IN ('pending', 'retrying')
             AND next_attempt_ts <= ?
           ORDER BY next_attempt_ts ASC
           LIMIT ?""",
        (_now_iso(), limit),
    ).fetchall()
    return [_row_to_dict(r) for r in rows]


def mark_sent(conn: sqlite3.Connection, message_id: str) -> bool:
    cur = conn.execute(
        """UPDATE logbook.comms_outbox
           SET status = 'sent', sent_ts = ?, last_attempt_ts = ?
           WHERE message_id = ?""",
        (_now_iso(), _now_iso(), message_id),
    )
    if cur.rowcount > 0:
        try:
            from app import ops_chain
            ops_chain.emit_on(conn, "outbox/v1", {
                "action": "sent", "message_id": message_id,
            })
        except Exception:
            pass
        _seal_done(conn, message_id)
        return True
    return False


def mark_attempt_failed(
    conn: sqlite3.Connection, message_id: str, error: str,
) -> dict[str, Any]:
    """Record a failed delivery attempt.  Decides next state based on
    elapsed time + attempt count.

    Returns dict with the row's new state for the caller to inspect.
    """
    row = conn.execute(
        "SELECT * FROM logbook.comms_outbox WHERE message_id = ?",
        (message_id,),
    ).fetchone()
    if row is None:
        return {"ok": False, "error": "message not found"}
    d = _row_to_dict(row)

    first_attempt = _parse_iso(d.get("first_attempt_ts")) or _now()
    elapsed = (_now() - first_attempt).total_seconds()
    new_attempt_count = d["attempt_count"] + 1

    if elapsed >= GIVE_UP_AFTER_SECONDS:
        # 24h elapsed — stop trying
        conn.execute(
            """UPDATE logbook.comms_outbox
               SET status = 'delivery_failed',
                   attempt_count = ?,
                   last_attempt_ts = ?,
                   last_error = ?
               WHERE message_id = ?""",
            (new_attempt_count, _now_iso(), error[:500], message_id),
        )
        try:
            from app import ops_chain
            ops_chain.emit_on(conn, "outbox/v1", {
                "action": "delivery_failed",
                "message_id": message_id,
                "attempts": new_attempt_count,
            })
        except Exception:
            pass
        _seal_done(conn, message_id)
        return {"ok": True, "status": "delivery_failed",
                "attempts": new_attempt_count}

    next_at = _next_attempt_for(d["attempt_count"])
    if next_at is None:
        # Exhausted backoff schedule before 24h elapsed
        conn.execute(
            """UPDATE logbook.comms_outbox
               SET status = 'delivery_failed',
                   attempt_count = ?,
                   last_attempt_ts = ?,
                   last_error = ?
               WHERE message_id = ?""",
            (new_attempt_count, _now_iso(), error[:500], message_id),
        )
        try:
            from app import ops_chain
            ops_chain.emit_on(conn, "outbox/v1", {
                "action": "delivery_failed",
                "message_id": message_id,
                "attempts": new_attempt_count,
                "reason": "backoff_exhausted",
            })
        except Exception:
            pass
        _seal_done(conn, message_id)
        return {"ok": True, "status": "delivery_failed",
                "attempts": new_attempt_count}

    # Schedule next retry
    conn.execute(
        """UPDATE logbook.comms_outbox
           SET status = 'retrying',
               attempt_count = ?,
               first_attempt_ts = COALESCE(first_attempt_ts, ?),
               last_attempt_ts = ?,
               next_attempt_ts = ?,
               last_error = ?
           WHERE message_id = ?""",
        (
            new_attempt_count,
            _now_iso(),
            _now_iso(),
            next_at.isoformat(timespec="seconds"),
            error[:500],
            message_id,
        ),
    )
    try:
        from app import ops_chain
        ops_chain.emit_on(conn, "outbox/v1", {
            "action": "retry_scheduled",
            "message_id": message_id,
            "attempts": new_attempt_count,
            "next_attempt_ts": next_at.isoformat(timespec="seconds"),
        })
    except Exception:
        pass
    return {"ok": True, "status": "retrying", "attempts": new_attempt_count,
            "next_attempt_ts": next_at.isoformat(timespec="seconds")}


def _seal_done(conn: sqlite3.Connection, message_id: str) -> None:
    """A message that will not be sent again keeps its envelope sealed
    at rest when that envelope carries a readable body (app/at_rest.py).
    When it cannot be sealed now, the next unlock seals it."""
    try:
        from app import at_rest
        at_rest.seal_outbox(conn, message_id)
    except Exception:
        pass


def manual_retry(conn: sqlite3.Connection, message_id: str) -> bool:
    """Operator-initiated retry of a failed message.  Resets backoff.

    An envelope sealed at rest is put back first (it opens while this
    device is unlocked); one that cannot be opened now is not retried."""
    try:
        from app import at_rest
        if not at_rest.restore_outbox(conn, message_id):
            return False
    except Exception:
        return False
    cur = conn.execute(
        """UPDATE logbook.comms_outbox
           SET status = 'pending',
               attempt_count = 0,
               first_attempt_ts = NULL,
               next_attempt_ts = ?,
               last_error = NULL
           WHERE message_id = ?
             AND status IN ('delivery_failed', 'retrying', 'cancelled')""",
        (_now_iso(), message_id),
    )
    if cur.rowcount > 0:
        try:
            from app import ops_chain
            ops_chain.emit_on(conn, "outbox/v1", {
                "action": "manual_retry",
                "message_id": message_id,
            })
        except Exception:
            pass
        return True
    return False


def cancel(conn: sqlite3.Connection, message_id: str) -> bool:
    """Operator-initiated cancellation.  Leaves the row but marks it
    cancelled so the operator can still see it in history."""
    cur = conn.execute(
        """UPDATE logbook.comms_outbox SET status = 'cancelled'
           WHERE message_id = ? AND status != 'sent'""",
        (message_id,),
    )
    if cur.rowcount > 0:
        try:
            from app import ops_chain
            ops_chain.emit_on(conn, "outbox/v1", {
                "action": "cancelled",
                "message_id": message_id,
            })
        except Exception:
            pass
        _seal_done(conn, message_id)
        return True
    return False


def list_outbox(
    conn: sqlite3.Connection,
    *,
    status_filter: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    q = "SELECT * FROM logbook.comms_outbox"
    params: tuple = ()
    if status_filter:
        q += " WHERE status = ?"
        params = (status_filter,)
    q += " ORDER BY created_ts DESC LIMIT ?"
    params = params + (limit,)
    rows = conn.execute(q, params).fetchall()
    out = [_row_to_dict(r) for r in rows]
    # With each row, what this device sent: its own copy, sealed at
    # rest and opened while it is unlocked (app/at_rest.py)
    try:
        from app import at_rest
        at_rest.show_copies(conn, out)
    except Exception:
        pass
    return out


def queued_count(conn: sqlite3.Connection) -> dict[str, int]:
    """Counts by status for tile display."""
    rows = conn.execute(
        "SELECT status, COUNT(*) FROM logbook.comms_outbox GROUP BY status"
    ).fetchall()
    out = {s: 0 for s in VALID_STATUSES}
    for r in rows:
        status_val = r[0] if not hasattr(r, "keys") else r["status"]
        count_val = r[1] if not hasattr(r, "keys") else r[1]
        if status_val in out:
            out[status_val] = count_val
    return out


def _row_to_dict(r) -> dict[str, Any]:
    if hasattr(r, "keys"):
        return {k: r[k] for k in r.keys()}
    return {
        "id": r[0], "message_id": r[1], "envelope_json": r[2],
        "destination_url": r[3], "destination_pubkey": r[4],
        "status": r[5], "attempt_count": r[6],
        "first_attempt_ts": r[7], "last_attempt_ts": r[8],
        "next_attempt_ts": r[9], "last_error": r[10],
        "created_ts": r[11], "sent_ts": r[12],
    }


# ---------------------------------------------------------------------------
# Scheduler tick — called from anchor scheduler loop
# ---------------------------------------------------------------------------

async def tick(conn: sqlite3.Connection) -> dict[str, Any]:
    """Attempt delivery of any due outbox items.

    Called from the same scheduler that fires anchor batches; no new
    background task.  Network-graceful: failures don't raise, they update
    the row's retry state and emit outbox/v1.
    """
    if httpx is None:
        return {"ok": False, "error": "httpx not installed", "attempted": 0}

    items = due_for_attempt(conn, limit=10)
    if not items:
        return {"ok": True, "attempted": 0}

    attempted = 0
    sent = 0
    failed = 0
    async with guarded_async_client(timeout=8.0) as client:
        for item in items:
            attempted += 1
            try:
                payload = json.loads(item["envelope_json"])
                r = await client.post(item["destination_url"], json=payload)
                if 200 <= r.status_code < 300:
                    mark_sent(conn, item["message_id"])
                    sent += 1
                else:
                    mark_attempt_failed(
                        conn, item["message_id"],
                        f"http {r.status_code}: {r.text[:200]}",
                    )
                    failed += 1
            except Exception as exc:
                mark_attempt_failed(
                    conn, item["message_id"], str(exc)[:200],
                )
                failed += 1
    conn.commit()
    return {
        "ok": True, "attempted": attempted,
        "sent": sent, "failed": failed,
    }
