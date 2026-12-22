"""
OpenTimestamps anchor scheduler.

Per Home v0 addendum: every consequential Logbook event eventually anchors
to Bitcoin via OpenTimestamps. The chain MUST hold its own under offline
conditions; OTS is for inheritance-grade timestamp proof, not for chain
integrity. So:

  - Events emit immediately and the chain is verifiable without ever
    touching the internet.
  - This scheduler batches pending events (those with anchor_batch_id IS
    NULL), computes a merkle root over their signatures, and submits the
    root to four independent OTS calendars.
  - Calendar receipts are stored. When Bitcoin later confirms the root
    in a block, the receipt becomes a Bitcoin attestation.
  - Network down? Batch sits, retries on next tick.

Calendars (per addendum decision 2; geographically + politically diverse):

  1. https://a.pool.opentimestamps.org    (Peter Todd, default OTS)
  2. https://b.pool.opentimestamps.org    (Peter Todd, geo-diverse)
  3. https://a.pool.eternitywall.com      (Eternity Wall, separate operator)
  4. https://btc.calendar.catallaxy.com   (Catallaxy, separate operator)

Threshold for firing a batch (per addendum §4):
  - 10 pending events, OR
  - 1 hour since last successful batch
  whichever comes first.

The merkle tree:
  - leaves = sha256(signature_bytes) of each event in batch order
  - batches use RFC 6962 (app/merkle6962.py: a
    leaf and a node are hashed apart, nothing is copied); the functions
    below are the tree used before, duplicate-last-on-odd (Bitcoin
    style), kept so older batches still verify
  - Each event records the merkle proof path so individual events can be
    verified against the calendar timestamp independently.
"""
from __future__ import annotations
from app.net import guarded_async_client, guarded_client

import asyncio
import hashlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any


# Calendars — submitting to multiple means independent custody of the
# timestamp proof. Loss of any one doesn't invalidate the others.
CALENDARS: list[str] = [
    "https://a.pool.opentimestamps.org",
    "https://b.pool.opentimestamps.org",
    "https://a.pool.eternitywall.com",
    "https://btc.calendar.catallaxy.com",
]

# Threshold rules
BATCH_MIN_EVENTS = 10
BATCH_MAX_AGE_SECONDS = 3600
SCHEDULER_TICK_SECONDS = 60   # how often the scheduler wakes up to check

# Per-calendar HTTP timeout for OTS submission.  Lower = faster shutdown
# response.  Higher = more forgiving of slow networks.  4 calendars submit
# in parallel via asyncio.gather, so the worst-case batch latency = timeout.
# Set to 5s in pass3b so Ctrl-C never waits longer than ~5s for the
# network to unblock.
OTS_SUBMIT_TIMEOUT_SECONDS = 5.0

# Shutdown coordination — set to True by the FastAPI lifespan shutdown
# handler and by the killswitch.  Long-running background loops (scheduler
# tick, batch retry) check this between operations and exit promptly.
_shutting_down: bool = False


def is_shutting_down() -> bool:
    return _shutting_down


def signal_shutdown() -> None:
    """Called by the app's lifespan shutdown handler / killswitch.
    Background tasks check is_shutting_down() between operations and
    exit at the next safe point."""
    global _shutting_down
    _shutting_down = True


# We track when the last successful batch ran so we honor the max-age rule.
_last_batch_ts: float = 0.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def merkle_root(leaves_hex: list[str]) -> str:
    """SHA-256 merkle root with duplicate-last-on-odd convention.

    Returns 64-char hex of the root. Empty input returns the all-zero root
    (only theoretically reachable; the caller filters that case)."""
    if not leaves_hex:
        return "0" * 64
    layer = [bytes.fromhex(h) for h in leaves_hex]
    while len(layer) > 1:
        if len(layer) % 2 == 1:
            layer.append(layer[-1])
        next_layer = []
        for i in range(0, len(layer), 2):
            h = hashlib.sha256(layer[i] + layer[i + 1]).digest()
            next_layer.append(h)
        layer = next_layer
    return layer[0].hex()


def merkle_proof(leaves_hex: list[str], index: int) -> list[dict[str, str]]:
    """Compute the merkle proof for a given leaf index.

    Returns a list of {"sibling": hex, "side": "left"|"right"} entries.
    Verifier hashes upward: at each step, combine current with sibling on
    the indicated side.
    """
    if not leaves_hex or index < 0 or index >= len(leaves_hex):
        raise ValueError("invalid leaf index")
    layer = [bytes.fromhex(h) for h in leaves_hex]
    proof: list[dict[str, str]] = []
    idx = index
    while len(layer) > 1:
        if len(layer) % 2 == 1:
            layer.append(layer[-1])
        sib_idx = idx ^ 1
        side = "right" if (idx % 2 == 0) else "left"
        proof.append({"sibling": layer[sib_idx].hex(), "side": side})
        next_layer = []
        for i in range(0, len(layer), 2):
            h = hashlib.sha256(layer[i] + layer[i + 1]).digest()
            next_layer.append(h)
        layer = next_layer
        idx //= 2
    return proof


def verify_merkle_proof(
    leaf_hex: str, proof: list[dict[str, str]], expected_root_hex: str
) -> bool:
    """Verifier-side: given a leaf and a proof, recompute the root and
    compare. Used in tests + by future audit tooling."""
    h = bytes.fromhex(leaf_hex)
    for step in proof:
        sib = bytes.fromhex(step["sibling"])
        if step["side"] == "right":
            h = hashlib.sha256(h + sib).digest()
        else:
            h = hashlib.sha256(sib + h).digest()
    return h.hex() == expected_root_hex


def pending_batch_ready(conn: sqlite3.Connection) -> tuple[bool, str]:
    """Should we fire a batch now? Returns (ready, reason).

    Ready when at least one pending event is not an anchor entry, AND
      - >= BATCH_MIN_EVENTS pending, OR
      - the oldest such event is > BATCH_MAX_AGE_SECONDS old

    An anchor/v1 entry (the note every batch writes about itself) does not
    start a batch on its own: it rides along with the next real entry, or
    each note would call for another batch. "anchor now" anchors whatever is
    pending (prepare_batch_sync, force=True).
    """
    from app import logbook as _lb
    pending = _lb.pending_anchor_count(conn)
    if pending == 0:
        return False, "no pending events"
    # the oldest pending event that is not an anchor entry
    row = conn.execute(
        "SELECT ts FROM logbook.logbook_events "
        "WHERE anchor_batch_id IS NULL AND kind != 'anchor/v1' "
        "ORDER BY id ASC LIMIT 1"
    ).fetchone()
    if row is None:
        return False, f"{pending} pending, anchor entries only (they ride with the next entry)"
    if pending >= BATCH_MIN_EVENTS:
        return True, f"{pending} pending >= {BATCH_MIN_EVENTS}"
    try:
        oldest_ts = datetime.fromisoformat(row[0]).timestamp()
    except Exception:
        return False, "cannot parse oldest ts"
    age = time.time() - oldest_ts
    if age >= BATCH_MAX_AGE_SECONDS:
        return True, f"{pending} pending, oldest age {age:.0f}s"
    return False, f"{pending} pending, oldest age {age:.0f}s (< {BATCH_MAX_AGE_SECONDS})"


def build_batch(conn: sqlite3.Connection) -> dict[str, Any]:
    """Take all currently-pending events, compute their merkle root, write
    a new logbook_anchors row, link the events to it. Returns metadata.

    Does NOT touch the network; submission is a separate step so we can
    test deterministic batching offline.
    """
    rows = conn.execute(
        "SELECT id, signature FROM logbook.logbook_events "
        "WHERE anchor_batch_id IS NULL ORDER BY id ASC"
    ).fetchall()
    if not rows:
        return {"ok": False, "error": "no pending events"}

    event_ids = [r[0] for r in rows]
    sig_leaves = [
        hashlib.sha256(bytes.fromhex(r[1])).hexdigest() for r in rows
    ]
    # An RFC 6962 tree (app/merkle6962.py); the batch says which in
    # logbook_anchor_trees, so batches made before keep their own
    from app import merkle6962 as _m6962
    root = _m6962.root_hex(sig_leaves, _m6962.CURRENT)
    submitted_ts = _now_iso()
    cur = conn.execute(
        """INSERT INTO logbook.logbook_anchors
           (submitted_ts, calendar_urls, merkle_root, event_count)
           VALUES (?, ?, ?, ?)""",
        (submitted_ts, json.dumps(CALENDARS), root, len(event_ids)),
    )
    batch_id = cur.lastrowid
    _m6962.set_version(conn, batch_id, _m6962.CURRENT)
    # Link events to this batch (per-event)
    conn.executemany(
        "UPDATE logbook.logbook_events SET anchor_batch_id = ? WHERE id = ?",
        [(batch_id, eid) for eid in event_ids],
    )
    return {
        "ok": True,
        "batch_id": batch_id,
        "event_ids": event_ids,
        "merkle_root": root,
        "submitted_ts": submitted_ts,
        "leaves": sig_leaves,
        "merkle_tree": _m6962.CURRENT,
    }


async def submit_to_calendars(merkle_root_hex: str) -> dict[str, Any]:
    """Submit the merkle root to all calendars.

    One HTTP POST to each calendar, by HOM3's own code, so one calendar
    that fails does not stop the others.

    Returns a dict mapping calendar URL → status string.
    """
    results: dict[str, Any] = {}
    try:
        import httpx
    except ImportError:
        return {c: "httpx-unavailable" for c in CALENDARS}

    # OTS calendar POST takes the digest bytes; returns a partial timestamp
    # proof which we store for later upgrade (when the calendar's aggregator
    # commits the root to a Bitcoin transaction).
    digest = bytes.fromhex(merkle_root_hex)
    from app import egress_guard
    for _cal in CALENDARS:
        egress_guard.check(_cal, why="OTS calendar")
    async with guarded_async_client(timeout=OTS_SUBMIT_TIMEOUT_SECONDS) as client:
        async def _submit_one(url: str) -> tuple[str, Any]:
            try:
                r = await client.post(
                    f"{url}/digest",
                    content=digest,
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Accept": "application/vnd.opentimestamps.v1",
                    },
                )
                if r.status_code == 200:
                    return url, {
                        "status": "submitted",
                        "receipt_bytes": len(r.content),
                        "receipt_hex": r.content.hex()[:200],  # the first 100 bytes, as before
                        # The whole answer too, so app/anchor_proofs.py can
                        # complete the proof later (a real answer is a few hundred
                        # bytes; anything huge is not kept)
                        "ots_hex": r.content.hex() if len(r.content) <= 16384 else "",
                    }
                return url, {"status": f"http-{r.status_code}"}
            except Exception as exc:
                return url, {"status": "error", "error": str(exc)[:200]}

        tasks = [_submit_one(c) for c in CALENDARS]
        for completed in await asyncio.gather(*tasks, return_exceptions=False):
            url, result = completed
            results[url] = result
    return results


async def submit_existing_anchor(batch_id: int) -> dict[str, Any]:
    """Do the network IO for an already-persisted anchor row.

    Called as a background task from the anchor-fire route to keep the
    HTTP route handler from blocking on OTS calendar submission.

    Takes no connection: it manages its own short-lived ones in three
    discrete phases, so none is held across the network await:
      1. open conn, read merkle_root, close
      2. await submit_to_calendars (NO connection held)
      3. open conn, write receipt_blob, close; then emit anchor/v1
    Safe to retry -- receipt is overwritten rather than duplicated.
    """
    from app import db as _db

    # Phase 1: read merkle_root in a short-lived connection
    with _db.connect() as conn:
        row = conn.execute(
            "SELECT merkle_root FROM logbook.logbook_anchors WHERE id = ?",
            (batch_id,),
        ).fetchone()
    if not row:
        return {"ok": False, "error": f"no anchor row with id {batch_id}"}
    merkle_root = row["merkle_root"]

    if is_shutting_down():
        return {"ok": False, "skipped": "shutdown in progress"}

    # Phase 2: network submission with NO connection held
    submission = await submit_to_calendars(merkle_root)

    # Phase 3: write receipt in a fresh short-lived connection
    receipt_blob = json.dumps(submission).encode("utf-8")
    with _db.connect() as conn:
        conn.execute(
            "UPDATE logbook.logbook_anchors SET receipt_blob = ? WHERE id = ?",
            (receipt_blob, batch_id),
        )
        conn.commit()

    # Emit anchor/v1 chain event (opens its own connection internally)
    try:
        from app import ops_chain
        from app import merkle6962 as _m6962  # The tree, in the signed entry
        ops_chain.emit("anchor/v1", {
            "batch_id": batch_id,
            "merkle_root": merkle_root,
            "merkle_tree": _m6962.tree_id(batch_id),
            "calendars_contacted": [c for c in CALENDARS],
            "submission_summary": {
                c: r.get("status", "?") if isinstance(r, dict) else str(r)
                for c, r in submission.items()
            },
        })
    except Exception:
        pass

    return {"ok": True, "batch_id": batch_id, "submission": submission}


def prepare_batch_sync(conn: sqlite3.Connection,
                       force: bool = False) -> dict[str, Any]:
    """Synchronous prepare-only path for the route handler.

    Builds the batch, commits the local logbook_anchors row, returns
    immediately. The OTS calendar submission is queued as a background
    task by the caller. Safe and fast — no network IO.

    Returns:
        On success with events to anchor:
            {ok: True, batch_id, merkle_root, event_count, reason}
        On no-batch-ready (NOT an error — just nothing to do):
            {ok: True, skipped: reason, event_count: 0}
        On internal failure:
            {ok: False, error: reason}

    Changed no-batch-ready from ok:False to ok:True. Operator-
    observed that the UI showed ok:false for the common "nothing to
    anchor" case which read as failure. Skipped-because-nothing-to-do
    is success, not failure — the operation completed normally.
    Genuine failures (build errors, DB issues) still return ok:False.
    """
    ready, reason = pending_batch_ready(conn)
    if force and not ready:
        # The OPERATOR pressed "anchor now" — the button means NOW.
        # Thresholds (10 events / 1 hour) exist to keep the BACKGROUND
        # batcher polite to OTS calendars; an explicit operator action
        # overrides them whenever there is anything pending at all.
        from app import logbook as _lb
        if _lb.pending_anchor_count(conn) > 0:
            ready, reason = True, "operator force (anchor now)"
    if not ready:
        # Surface the pending count, oldest age and threshold so the
        # operator can see why nothing was anchored (waiting for N more
        # events or T more seconds).
        from app import logbook as _lb
        pending = _lb.pending_anchor_count(conn)
        result = {
            "ok": True,
            "skipped": reason,
            "event_count": 0,
            "pending": pending,
            "threshold_min_events": BATCH_MIN_EVENTS,
            "threshold_max_age_seconds": BATCH_MAX_AGE_SECONDS,
        }
        # If there are pending events but they're not old enough, give
        # the operator a hint at the wait time.
        if pending > 0:
            row = conn.execute(
                "SELECT ts FROM logbook.logbook_events "
                "WHERE anchor_batch_id IS NULL AND kind != 'anchor/v1' "
                "ORDER BY id ASC LIMIT 1"
            ).fetchone()
            if row:
                try:
                    oldest_ts = datetime.fromisoformat(row[0]).timestamp()
                    age = time.time() - oldest_ts
                    result["oldest_pending_age_seconds"] = int(age)
                    needed_events = max(0, BATCH_MIN_EVENTS - pending)
                    needed_age = max(0, BATCH_MAX_AGE_SECONDS - age)
                    result["fires_when"] = (
                        f"{needed_events} more events OR "
                        f"{int(needed_age)}s elapsed (whichever first)"
                    )
                except Exception:
                    pass
        return result

    batch = build_batch(conn)
    if not batch["ok"]:
        return batch
    conn.commit()
    return {
        "ok": True,
        "batch_id": batch["batch_id"],
        "merkle_root": batch["merkle_root"],
        "event_count": len(batch["event_ids"]),
        "reason": reason,
    }


async def fire_batch_if_ready(conn: sqlite3.Connection) -> dict[str, Any]:
    """Combined: check, build, submit. Idempotent — if no batch ready,
    returns {"ok": False, "skipped": <reason>}. Safe to call frequently."""
    global _last_batch_ts
    ready, reason = pending_batch_ready(conn)
    if not ready:
        return {"ok": False, "skipped": reason}

    batch = build_batch(conn)
    if not batch["ok"]:
        return batch
    conn.commit()  # commit the batch + event-linkages before network IO

    # Pass3b: don't start a 5s network call if we're already shutting down
    if is_shutting_down():
        return {"ok": False, "skipped": "shutdown in progress"}

    submission = await submit_to_calendars(batch["merkle_root"])

    # Record the per-calendar results as JSON. Each calendar's whole answer
    # is in it ("ots_hex"); app/anchor_proofs.py keeps the
    # proofs and completes them from there.
    receipt_blob = json.dumps(submission).encode("utf-8")
    conn.execute(
        "UPDATE logbook.logbook_anchors SET receipt_blob = ? WHERE id = ?",
        (receipt_blob, batch["batch_id"]),
    )
    conn.commit()
    _last_batch_ts = time.time()

    # Emit a synthetic anchor/v1 event so the chain itself records the
    # anchor activity (recursive — its own anchor will land in the NEXT
    # batch). This is the "chain knows about its own anchoring" property.
    try:
        from app import ops_chain
        from app import merkle6962 as _m6962  # The tree, in the signed entry
        ops_chain.emit("anchor/v1", {
            "batch_id": batch["batch_id"],
            "merkle_root": batch["merkle_root"],
            "merkle_tree": _m6962.tree_id(batch["batch_id"]),
            "event_count": len(batch["event_ids"]),
            "calendars_contacted": [c for c in CALENDARS],
            "submission_summary": {
                c: r.get("status", "?") if isinstance(r, dict) else str(r)
                for c, r in submission.items()
            },
        })
    except Exception:
        pass

    return {
        "ok": True,
        "batch_id": batch["batch_id"],
        "merkle_root": batch["merkle_root"],
        "event_count": len(batch["event_ids"]),
        "submission": submission,
        "reason": reason,
    }


async def scheduler_loop(get_conn) -> None:
    """Long-running background task. Call from main.py lifespan startup.

    `get_conn` is a callable that returns a context manager yielding a
    fresh DB connection (typically `db.connect`).

    The loop sleeps in 1-second slices so Ctrl-C / lifespan
    shutdown gets caught within ~1s instead of waiting up to 60s for
    the next tick.  And it checks `is_shutting_down()` between iterations
    to exit before doing any new network work.
    """
    while True:
        if is_shutting_down():
            return
        tick_started_ms = None
        try:
            import time as _t
            tick_started_ms = _t.monotonic() * 1000

            # Split into two distinct connection scopes.
            # Phase 1: prepare batch in a SHORT-LIVED connection. Connection
            # is fully closed before any await of HTTP. db.connect() has no
            # process-wide lock: if we hold the connection across the await,
            # SQLite's WAL still permits readers but writers wait for
            # busy_timeout, and excess holds can cascade.
            from app import db as _db
            with _db.connect() as conn:
                prep = prepare_batch_sync(conn)
            # connection is now closed; safe to await without blocking

            if prep.get("ok") and not prep.get("skipped"):
                # Phase 2: submit to OTS calendars (network IO, may take
                # up to OTS_SUBMIT_TIMEOUT_SECONDS). NO connection held.
                # Then phase 3 opens a fresh connection to write the
                # receipt.
                if is_shutting_down():
                    # Skip network IO at shutdown — receipt stays NULL,
                    # retried on next launch.
                    return

                # Network submission outside any DB connection
                try:
                    submission_result = await submit_to_calendars(
                        prep["merkle_root"]
                    )
                except Exception as e:
                    submission_result = None
                    try:
                        from app import db as _db2
                        _db2.log_event(
                            "anchors", "warn",
                            f"OTS calendar submission failed: "
                            f"{type(e).__name__}: {str(e)[:120]}",
                        )
                    except Exception:
                        pass

                # Phase 3: write the receipt back. The function opens its
                # own short-lived connection internally; we do NOT hold a
                # connection across this call.
                if submission_result is not None:
                    try:
                        _write_submission_receipt(
                            prep["batch_id"], submission_result,
                        )
                    except Exception as e:
                        try:
                            _db.log_event(
                                "anchors", "warn",
                                f"submission receipt write failed: "
                                f"{type(e).__name__}: {str(e)[:120]}",
                            )
                        except Exception:
                            pass

            # per-tick heartbeat. Only logs on non-trivial tick
            # (something actually happened) to avoid log noise.
            elapsed_ms = _t.monotonic() * 1000 - tick_started_ms
            if prep.get("ok") and not prep.get("skipped"):
                try:
                    _db.log_event(
                        "anchors", "info",
                        f"anchor tick: batch_id={prep.get('batch_id')} "
                        f"elapsed={elapsed_ms:.0f}ms",
                    )
                except Exception:
                    pass
            elif elapsed_ms > 1000:
                # Tick took unusually long even though nothing to anchor —
                # report this so the operator sees if pending_batch_ready
                # is itself slow.
                try:
                    _db.log_event(
                        "anchors", "warn",
                        f"slow anchor tick: no batch ready, elapsed={elapsed_ms:.0f}ms",
                    )
                except Exception:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # Never let the scheduler die on a transient error.
            try:
                from app import db as _db3
                _db3.log_event(
                    "anchors", "error",
                    f"scheduler tick error: {type(e).__name__}: {str(e)[:160]}",
                )
            except Exception:
                pass
        # Complete the calendars' proofs (app/anchor_proofs.py): keep
        # them whole, ask again for the Bitcoin block, send old batches
        # again. It opens its own short connections and never raises.
        try:
            from app import anchor_proofs as _ap
            await _ap.tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        # Sleep in 1-second slices to be responsive to cancellation/shutdown
        slept = 0.0
        while slept < SCHEDULER_TICK_SECONDS:
            if is_shutting_down():
                return
            await asyncio.sleep(1.0)
            slept += 1.0


def _write_submission_receipt(
    batch_id: int,
    submission_result: dict[str, Any],
) -> None:
    """Split out the receipt write so the scheduler's connection
    scopes are explicit. This function is the ONLY place that does the
    UPDATE + anchor/v1 emit, and it's called only when network submission
    already returned a result.

    Made synchronous (it never awaited anything) and
    self-contained (opens + closes its own short-lived connection rather
    than receiving one held open by the caller). This removes a
    held-connection-across-await in the scheduler loop -- the receipt
    write is now a discrete synchronous step after the network await
    completes, not work done inside a connection that spans the await.
    """
    from app import db as _db
    with _db.connect() as conn:
        receipt_blob = json.dumps(submission_result).encode("utf-8")
        conn.execute(
            "UPDATE logbook.logbook_anchors SET receipt_blob = ? WHERE id = ?",
            (receipt_blob, batch_id),
        )
        row = conn.execute(
            "SELECT merkle_root FROM logbook.logbook_anchors WHERE id = ?",
            (batch_id,),
        ).fetchone()
        conn.commit()
        merkle_root = row["merkle_root"] if row else None
    # ops_chain.emit opens its own connection; call it AFTER ours closes.
    if merkle_root is not None:
        try:
            from app import ops_chain
            from app import merkle6962 as _m6962  # The tree, in the signed entry
            ops_chain.emit("anchor/v1", {
                "batch_id": batch_id,
                "merkle_root": merkle_root,
                "merkle_tree": _m6962.tree_id(batch_id),
                "calendars_contacted": [c for c in CALENDARS],
                "submission_summary": {
                    c: r.get("status", "?") if isinstance(r, dict) else str(r)
                    for c, r in submission_result.items()
                },
            })
        except Exception:
            pass


def anchor_status(conn: sqlite3.Connection) -> dict[str, Any]:
    """For the Logbook Shelf UI: how many events are pending anchor,
    when was the last successful batch, etc."""
    from app import logbook as _lb
    pending = _lb.pending_anchor_count(conn)
    row = conn.execute(
        "SELECT id, submitted_ts, merkle_root, event_count, confirmed_ts "
        "FROM logbook.logbook_anchors ORDER BY id DESC LIMIT 1"
    ).fetchone()
    last_batch = None
    if row is not None:
        last_batch = {
            "id": row[0] if not hasattr(row, "keys") else row["id"],
            "submitted_ts": row[1] if not hasattr(row, "keys") else row["submitted_ts"],
            "merkle_root": row[2] if not hasattr(row, "keys") else row["merkle_root"],
            "event_count": row[3] if not hasattr(row, "keys") else row["event_count"],
            "confirmed_ts": row[4] if not hasattr(row, "keys") else row["confirmed_ts"],
        }
    # What the calendars' proofs say so far (app/anchor_proofs.py)
    bitcoin: dict[str, Any] = {}
    try:
        from app import anchor_proofs as _ap
        bitcoin = _ap.summary(conn)
    except Exception:
        bitcoin = {}
    return {
        "pending_events": pending,
        "bitcoin": bitcoin,
        "last_batch": last_batch,
        "calendars": CALENDARS,
        "threshold_events": BATCH_MIN_EVENTS,
        "threshold_age_seconds": BATCH_MAX_AGE_SECONDS,
    }
