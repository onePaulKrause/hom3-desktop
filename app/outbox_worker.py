"""
outbox_worker -- the thing that actually delivers queued messages.

The outbox module has always had the full retry machinery: due_for_attempt(),
mark_sent(), mark_attempt_failed(), and the documented backoff schedule
(30s, 1m, 5m, 30m, 2h, 12h, then delivery_failed; give up after 24h). What it
never had was a caller. Messages queued, the UI showed "pending / retrying",
the panel printed the policy -- and nothing ever attempted delivery. Only the
manual retry button moved anything.

This module is that caller. It changes no schema and no policy; it just runs
the loop the policy always described.

AIRGAP: delivery uses net.guarded_async_client(), so egress_guard.check()
runs at the transport layer before any socket opens. Under airgap the attempt
raises, the message is marked failed-this-attempt with a clear reason, and it
retries on schedule once the egress door is open. That is correct behavior --
the queue survives the closed door instead of dropping.

SATELLITE: full envelopes cannot ride Iridium SBD (340-byte MO limit vs a
message body up to 1MB). So SBD does not carry envelopes. What
it can carry is a compact BEACON -- "message <id> is queued for <recipient>"
-- which is exactly the "smallest event headers, never bodies" design. That
is offered as an explicit operator action (see beacon_for), never automatic:
satellite time costs credits.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

POLL_SECONDS = 20.0          # how often to look for due messages
BATCH = 10                   # max deliveries per pass
TIMEOUT_SECONDS = 20.0


async def _deliver_one(item: dict[str, Any]) -> tuple[bool, str]:
    """POST one envelope to its destination gateway. Returns (ok, detail)."""
    from app import net
    url = item.get("destination_url") or ""
    try:
        envelope = json.loads(item["envelope_json"])
    except Exception as e:
        return False, "unreadable envelope: %s" % str(e)[:120]
    if isinstance(envelope, dict) and envelope.get("what") == "HOM3 at rest":
        # Sealed at rest (app/at_rest.py); a retry from the Comms page,
        # while this device is unlocked, puts it back first
        return False, ("the envelope is sealed at rest: retry it from the Comms page while this device "
                       "is unlocked")
    try:
        async with net.guarded_async_client(timeout=TIMEOUT_SECONDS) as client:
            r = await client.post(url, json=envelope)
        if 200 <= r.status_code < 300:
            return True, "HTTP %d" % r.status_code
        return False, "HTTP %d" % r.status_code
    except Exception as e:
        # egress_guard raises here under airgap -- a normal, recoverable state
        return False, "%s: %s" % (type(e).__name__, str(e)[:140])


async def drain_once(limit: int = BATCH) -> dict[str, Any]:
    """One pass: attempt every message whose backoff slot has arrived."""
    from app import db, outbox
    attempted = sent = failed = 0
    try:
        with db.connect() as conn:
            due = outbox.due_for_attempt(conn, limit=limit)
    except Exception as e:
        return {"ok": False, "error": str(e)[:160]}
    for item in due:
        attempted += 1
        ok, detail = await _deliver_one(item)
        try:
            with db.connect() as conn:
                if ok:
                    outbox.mark_sent(conn, item["message_id"])
                    sent += 1
                else:
                    outbox.mark_attempt_failed(conn, item["message_id"], detail)
                    failed += 1
                conn.commit()
        except Exception:
            pass
    return {"ok": True, "attempted": attempted, "sent": sent, "failed": failed}


async def drain_loop(stop_event: asyncio.Event | None = None) -> None:
    """Background worker. Cheap when the queue is empty (one indexed query)."""
    while True:
        if stop_event is not None and stop_event.is_set():
            return
        try:
            r = await drain_once()
            if r.get("sent"):
                print("[outbox] delivered %d" % r["sent"], flush=True)
        except Exception as e:
            print("[outbox] drain error: %s" % str(e)[:160], flush=True)
        try:
            if stop_event is not None:
                await asyncio.wait_for(stop_event.wait(), timeout=POLL_SECONDS)
                return
            await asyncio.sleep(POLL_SECONDS)
        except asyncio.TimeoutError:
            continue


# ---- satellite beacon (explicit operator action, never automatic) -------

BEACON_KIND = "outbox-beacon/v1"


def beacon_for(item: dict[str, Any]) -> bytes:
    """Build the compact SBD beacon for a queued message.

    Deliberately tiny -- it announces that something is waiting, it does not
    carry the message. Fields are truncated so the result always fits inside
    the 340-byte SBD limit even in the worst case.
    """
    env = {}
    try:
        env = json.loads(item.get("envelope_json") or "{}")
    except Exception:
        env = {}
    # A sealed message (app/sealed_comms.py) names its sender, its
    # receiver and its time in its statement; the beacon says the same
    # three things for it as for any other message
    if not isinstance(env, dict):
        env = {}
    _stmt = env.get("statement")
    if isinstance(_stmt, dict):
        _to, _frm = _stmt.get("to"), _stmt.get("from")
        env = {"recipient_pubkey": _to.get("ed25519") if isinstance(_to, dict) else "",
               "sender_pubkey": _frm.get("ed25519") if isinstance(_frm, dict) else "",
               "ts": _stmt.get("ts")}
    payload = {
        "k": BEACON_KIND,
        "mid": str(item.get("message_id", ""))[:32],
        "to": str(env.get("recipient_pubkey") or "")[:16],
        "frm": str(env.get("sender_pubkey") or "")[:16],
        "ts": str(env.get("ts") or "")[:20],
    }
    return json.dumps(payload, sort_keys=True,
                      separators=(",", ":")).encode("ascii", "replace")


def send_beacon(message_id: str) -> dict[str, Any]:
    """Send one SBD beacon for a queued message. Operator-initiated only:
    satellite time costs credits, so nothing here runs on a timer."""
    from app import db, iridium_sbd, outbox
    try:
        with db.connect() as conn:
            rows = outbox.list_outbox(conn, limit=200)
    except Exception as e:
        return {"ok": False, "error": str(e)[:160]}
    item = next((r for r in rows if r.get("message_id") == message_id), None)
    if item is None:
        return {"ok": False, "error": "message not in outbox"}
    blob = beacon_for(item)
    if len(blob) > iridium_sbd.SBD_MO_MAX_BYTES:
        return {"ok": False, "error": "beacon %d B over SBD limit" % len(blob)}
    r = iridium_sbd.send(blob)
    r["beacon_bytes"] = len(blob)
    return r
