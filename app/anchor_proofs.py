"""anchor_proofs -- the calendars' proofs, kept whole and completed.

This module

  - adopts every anchor batch: a calendar answer that is whole becomes a
    proof row; the others are recorded for what they are (cut short,
    refused, never sent);
  - asks the calendar named in each proof for the finished proof -- a few
    requests a minute, with growing waits -- and records the Bitcoin block
    the proof ends at;
  - sends a batch's same Merkle root again when none of its answers can be
    completed, one batch a minute. That batch's Bitcoin date then starts at
    the re-send, and its rows say so;
  - checks a Bitcoin block's header ONLY when the operator presses the
    button: known outbound hosts (listed in Security), refused under
    airgap.

It never changes a logbook entry. Of the batches' own rows it writes two
columns made for this and never used before: bitcoin_height (the block the
proof names) and confirmed_ts (that block's time, once its header has been
checked). Everything else lives in two tables of its own. All network goes
through app/net.py. tick() is called by the anchor scheduler once a minute
and never raises. ASCII-only.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from app import ots

FIRST_ASK_AFTER = 2 * 3600        # calendars need an hour or more to reach Bitcoin
UNSENT_AFTER = 15 * 60            # a batch with no answer at all after this was never sent
ASKS_PER_TICK = 4                 # requests to calendars in one pass
ASKS_ON_DEMAND = 8                # ... when the operator presses "ask now"
ADOPT_PER_TICK = 300              # batches looked at in one pass (local work)
PROOFS_WANTED = 2                 # finished proofs per batch before HOM3 stops asking
MIN_CONFIRMATIONS = 6
MAX_ANSWER = ots.MAX_BYTES
HTTP_TIMEOUT = 8.0
DEFAULT_BLOCK_SOURCES = ("https://blockstream.info/api", "https://mempool.space/api")
MAX_BLOCK_SOURCES = 3

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS logbook.logbook_anchor_proofs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id    INTEGER NOT NULL,
        source      TEXT NOT NULL,              -- where the root was sent ('' = nowhere)
        resend      INTEGER NOT NULL DEFAULT 0, -- 0: the batch's own submission, 1: sent again
        sent_ts     TEXT NOT NULL,
        state       TEXT NOT NULL,              -- pending bitcoin cut refused unsent bad gone
        proof       BLOB,                       -- OpenTimestamps timestamp for the batch's root
        calendar    TEXT,                       -- the calendar the proof names
        commitment  TEXT,                       -- hex: what to ask that calendar for
        height      INTEGER,                    -- Bitcoin block the proof ends at
        block_root  TEXT,                       -- that block's Merkle root must be this (hex, as explorers show it)
        tries       INTEGER NOT NULL DEFAULT 0,
        next_try    INTEGER NOT NULL DEFAULT 0, -- unix seconds
        note        TEXT NOT NULL DEFAULT '',
        updated_ts  TEXT NOT NULL,
        UNIQUE (batch_id, source, resend)
    )""",
    "CREATE INDEX IF NOT EXISTS logbook.idx_anchor_proofs_batch ON logbook_anchor_proofs (batch_id)",
    "CREATE INDEX IF NOT EXISTS logbook.idx_anchor_proofs_state ON logbook_anchor_proofs (state, next_try)",
    """CREATE TABLE IF NOT EXISTS logbook.logbook_anchor_blocks (
        height      INTEGER PRIMARY KEY,
        hash        TEXT NOT NULL,
        header      TEXT NOT NULL,              -- the 80-byte header, hex
        time        INTEGER NOT NULL,           -- the header's own time, unix seconds
        difficulty  INTEGER NOT NULL,
        checked_ts  TEXT NOT NULL,
        sources     TEXT NOT NULL               -- JSON: the hosts that served this header
    )""",
)

NOT_YET = "the calendar does not have it (yet)"
NOT_SENT = ("unsent", "refused")     # Answer states that mean no calendar holds the root

_busy = False
_pause_until = 0.0
_pause_step = 0
_last = {"ts": "", "note": ""}


class AnchorError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


# ---------------------------------------------------------------- hooks (tests replace these)

def _connect():
    from app import db
    return db.connect()


def _now() -> float:
    return time.time()


def _airgap() -> bool:
    try:
        from app import sec_tools
        return bool(sec_tools.airgap_on())
    except Exception:
        return False


def _shutting_down() -> bool:
    try:
        from app import anchors
        return bool(anchors.is_shutting_down())
    except Exception:
        return False


def _data_dir() -> Path:
    from app import config
    return Path(config.DATA_DIR)


def _log(severity: str, message: str) -> None:
    try:
        from app import db
        db.log_event("anchors", severity, message)
    except Exception:
        pass


async def _submit(root_hex: str) -> dict:
    """Send a root to the calendars: {url: {"status", "ots_hex", ...}}."""
    from app import anchors
    return await anchors.submit_to_calendars(root_hex)


async def _http(method: str, url: str, body: bytes | None = None, accept: str = "") -> tuple:
    """(status, body) through the guarded client. The body is capped."""
    from app.net import guarded_async_client
    headers = {"Accept": accept or "application/vnd.opentimestamps.v1"}
    async with guarded_async_client(timeout=HTTP_TIMEOUT) as client:
        async with client.stream(method, url, content=body, headers=headers) as r:
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > MAX_ANSWER:
                    raise ots.OtsError("the answer is too large")
            return r.status_code, bytes(buf)


# ---------------------------------------------------------------- small helpers

def _iso(unix: float | None = None) -> str:
    return datetime.fromtimestamp(_now() if unix is None else unix, timezone.utc).isoformat(timespec="seconds")


def _unix(iso: str) -> int:
    try:
        d = datetime.fromisoformat(str(iso))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return int(d.timestamp())
    except (ValueError, TypeError):
        return 0


def _host(url: str) -> str:
    m = re.match(r"https?://([^/]+)", str(url))
    return m.group(1) if m else str(url)[:60]


def _is_blocked(exc: BaseException) -> bool:
    return type(exc).__name__ == "EgressBlocked"


def ensure(conn) -> None:
    for stmt in SCHEMA:
        conn.execute(stmt)


def _wait(sent_unix: int, now: float) -> int:
    """How long until HOM3 asks a calendar again, by the proof's age."""
    age = now - sent_unix
    if age < 12 * 3600:
        return 3600
    if age < 3 * 86400:
        return 6 * 3600
    if age < 30 * 86400:
        return 86400
    return 7 * 86400


# ---------------------------------------------------------------- settings: where a block header is fetched

def _settings_path() -> Path:
    return _data_dir() / "logbook_anchors.json"


def clean_source(url) -> str:
    """One block source: the address of an Esplora-style API (blockstream
    and mempool both are; so is your own node's explorer). https only,
    except a machine on your own network. Raises AnchorError."""
    u = str(url or "").strip().rstrip("/")
    m = re.fullmatch(r"(https?)://([A-Za-z0-9.\-]{1,120})(:\d{1,5})?((?:/[A-Za-z0-9._~\-]{1,60}){0,4})", u)
    if not m or len(u) > 200:
        raise AnchorError(400, "a block source looks like https://host/api (letters, digits, dots, a port, a short path)")
    scheme, host, port, path = m.group(1), m.group(2).lower(), m.group(3) or "", m.group(4) or ""
    if scheme == "http":
        local = host == "localhost"
        try:
            ip = ipaddress.ip_address(host)
            local = ip.is_loopback or ip.is_private
        except ValueError:
            pass
        if not local:
            raise AnchorError(400, "http is only for a machine on your own network; use https for %s" % host)
    return "%s://%s%s%s" % (scheme, host, port, path)


def settings() -> dict:
    srcs = None
    try:
        raw = json.loads(_settings_path().read_text(encoding="utf-8"))
        srcs = [clean_source(s) for s in raw.get("block_sources", [])][:MAX_BLOCK_SOURCES]
    except (OSError, ValueError, AttributeError, TypeError, AnchorError):
        srcs = None
    custom = bool(srcs)
    return {"block_sources": srcs if custom else list(DEFAULT_BLOCK_SOURCES), "custom": custom,
            "defaults": list(DEFAULT_BLOCK_SOURCES)}


def set_block_sources(sources) -> dict:
    """Save the block sources (an empty list brings the defaults back)."""
    if not isinstance(sources, list) or len(sources) > MAX_BLOCK_SOURCES:
        raise AnchorError(400, "give up to %d block sources" % MAX_BLOCK_SOURCES)
    clean = []
    for s in sources:
        if str(s or "").strip():
            c = clean_source(s)
            if c not in clean:
                clean.append(c)
    p = _settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"block_sources": clean}, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return settings()


# ---------------------------------------------------------------- adopting batches (local work)

def _row_from_answer(root_hex: str, data: bytes) -> dict:
    """What one whole calendar answer is worth: the fields of a proof row."""
    try:
        node = ots.parse(data, bytes.fromhex(root_hex))
        blob = ots.serialize(node)
    except (ots.OtsError, ValueError) as e:
        return {"state": "bad", "note": "the calendar's answer cannot be read: %s" % e}
    done = ots.bitcoin(node)
    if done:
        h, block_root, _steps = done[0]
        return {"state": "bitcoin", "proof": blob, "height": h, "block_root": block_root[::-1].hex(),
                "note": "the proof ends at Bitcoin block %d" % h}
    waiting = ots.pending(node)
    for uri, commitment in waiting:
        if ots.calendar_ok(uri):
            return {"state": "pending", "proof": blob, "calendar": uri, "commitment": commitment.hex(),
                    "note": "the calendar holds it; not in a block yet"}
    if waiting:
        return {"state": "bad", "proof": blob,
                "note": "the answer names a calendar HOM3 does not ask: %s" % waiting[0][0][:80]}
    return {"state": "bad", "note": "the calendar's answer holds no attestation"}


def _put(conn, batch_id: int, source: str, resend: int, sent_ts: str, f: dict, now: float) -> None:
    """Insert or replace one proof row (batch, source, resend)."""
    old = conn.execute("SELECT id, tries FROM logbook.logbook_anchor_proofs WHERE batch_id = ? AND source = ? "
                       "AND resend = ?", (batch_id, source, resend)).fetchone()
    vals = (sent_ts, f["state"], f.get("proof"), f.get("calendar"), f.get("commitment"), f.get("height"),
            f.get("block_root"), int(f.get("tries", (old["tries"] if old else 0))), int(f.get("next_try", 0)),
            str(f.get("note", ""))[:300], _iso(now))
    if old:
        conn.execute("UPDATE logbook.logbook_anchor_proofs SET sent_ts = ?, state = ?, proof = ?, calendar = ?, "
                     "commitment = ?, height = ?, block_root = ?, tries = ?, next_try = ?, note = ?, updated_ts = ? "
                     "WHERE id = ?", vals + (old["id"],))
    else:
        conn.execute("INSERT INTO logbook.logbook_anchor_proofs (batch_id, source, resend, sent_ts, state, proof, "
                     "calendar, commitment, height, block_root, tries, next_try, note, updated_ts) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (batch_id, source, resend) + vals)


def _answers(receipt) -> dict | None:
    """The stored submission summary as {url: result}, or None."""
    if receipt is None:
        return None
    try:
        raw = bytes(receipt).decode("utf-8") if not isinstance(receipt, str) else receipt
        d = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return d if isinstance(d, dict) else {}


def _whole_answer(r: dict) -> bytes | None:
    """The calendar's whole answer if it was kept ("ots_hex"). An older batch
    has it only when it fit in the 100 bytes that were kept then."""
    try:
        if r.get("ots_hex"):
            return bytes.fromhex(r["ots_hex"])
        short = str(r.get("receipt_hex") or "")
        if short and len(short) == 2 * int(r.get("receipt_bytes") or -1):
            return bytes.fromhex(short)
    except (ValueError, TypeError):
        pass
    return None


def _rows_for_submission(conn, batch_id: int, root_hex: str, sent_ts: str, resend: int, answers: dict,
                         now: float) -> int:
    """Write the proof rows for one submission. Returns how many can be completed."""
    good = 0
    sent = _unix(sent_ts) or int(now)
    for url, r in answers.items():
        url = str(url)[:200]
        if not isinstance(r, dict):
            f = {"state": "refused", "note": "not sent: %s" % str(r)[:120]}
        elif r.get("status") != "submitted":
            f = {"state": "refused", "note": "the calendar did not take it: %s"
                 % str(r.get("error") or r.get("status") or "?")[:120]}
        else:
            data = _whole_answer(r)
            if data is None:
                f = {"state": "cut", "note": "only the first 100 of %s bytes of the answer were kept"
                     % (r.get("receipt_bytes") or "its")}
            else:
                f = _row_from_answer(root_hex, data)
        if f["state"] == "pending":
            f["next_try"] = max(sent + FIRST_ASK_AFTER, 0)
            good += 1
        elif f["state"] == "bitcoin":
            good += 1
        _put(conn, batch_id, url, resend, sent_ts, f, now)
    if not answers:
        _put(conn, batch_id, "", resend, sent_ts,
             {"state": "unsent", "note": "the stored answer cannot be read"}, now)
    return good


def adopt(conn, limit: int = ADOPT_PER_TICK) -> int:
    """Give proof rows to batches that have none yet. No network."""
    now = _now()
    rows = conn.execute(
        "SELECT a.id, a.submitted_ts, a.merkle_root, a.receipt_blob FROM logbook.logbook_anchors a "
        "WHERE NOT EXISTS (SELECT 1 FROM logbook.logbook_anchor_proofs p WHERE p.batch_id = a.id) "
        "ORDER BY a.id DESC LIMIT ?", (int(limit),)).fetchall()
    n = 0
    for b in rows:
        answers = _answers(b["receipt_blob"])
        if answers is None:
            if now - _unix(b["submitted_ts"]) < UNSENT_AFTER:
                continue                         # its submission may still be on the way
            _put(conn, b["id"], "", 0, b["submitted_ts"],
                 {"state": "unsent", "note": "never reached a calendar (offline, or airgap on)"}, now)
        else:
            _rows_for_submission(conn, b["id"], b["merkle_root"], b["submitted_ts"], 0, answers, now)
        _refresh_batch(conn, b["id"])
        n += 1
    return n


def _refresh_batch(conn, batch_id: int) -> None:
    """Set the batch's two columns from its proofs: bitcoin_height (the
    earliest block a proof names; the earliest CHECKED one once a block has
    been checked) and confirmed_ts (that checked block's time)."""
    rows = conn.execute("SELECT p.height, p.block_root, b.header, b.time FROM logbook.logbook_anchor_proofs p "
                        "LEFT JOIN logbook.logbook_anchor_blocks b ON b.height = p.height "
                        "WHERE p.batch_id = ? AND p.state = 'bitcoin' AND p.height IS NOT NULL",
                        (batch_id,)).fetchall()
    named = sorted(r["height"] for r in rows)
    checked = sorted((r["height"], r["time"]) for r in rows
                     if r["header"] and _header_root(r["header"]) == r["block_root"])
    if checked:
        height, when = checked[0][0], _iso(checked[0][1])
    else:
        height, when = (named[0] if named else None), None
    conn.execute("UPDATE logbook.logbook_anchors SET bitcoin_height = ?, confirmed_ts = ? WHERE id = ?",
                 (height, when, batch_id))


def _header_root(header_hex: str) -> str:
    """The Merkle root in a stored header, as explorers show it."""
    try:
        return bytes.fromhex(header_hex)[36:68][::-1].hex()
    except ValueError:
        return ""


# ---------------------------------------------------------------- the pass

async def tick(force: bool = False) -> dict:
    """One pass: adopt, send one batch again if one needs it, ask a few
    calendars. Never raises (asyncio cancellation aside)."""
    global _busy
    if _busy:
        return {"ok": False, "skipped": "a pass is already running"}
    _busy = True
    try:
        out = await _tick(force)
    except asyncio.CancelledError:
        raise
    except Exception as e:                       # never let the scheduler die on this
        out = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
        _log("warn", "anchor proofs: pass failed: %s" % out["error"])
    finally:
        _busy = False
    _last["ts"], _last["note"] = _iso(), _note(out)
    return out


def _note(out: dict) -> str:
    if out.get("error"):
        return out["error"]
    if out.get("network") == "airgap":
        return "airgap is on: nothing was asked"
    if out.get("network") == "paused":
        return "the calendars could not be reached; waiting before the next try"
    return "%d asked, %d finished, %d sent again" % (out.get("asked", 0), out.get("finished", 0),
                                                     out.get("resent", 0))


async def _tick(force: bool) -> dict:
    global _pause_until, _pause_step
    out = {"ok": True, "adopted": 0, "resent": 0, "asked": 0, "finished": 0, "network": "on"}
    with _connect() as conn:
        ensure(conn)
        out["adopted"] = adopt(conn)
        conn.commit()
    if _airgap():
        out["network"] = "airgap"
        return out
    now = _now()
    if now < _pause_until and not force:
        out["network"] = "paused"
        return out
    reached = failed = 0

    # 1. one batch whose answers cannot be completed: send its root again
    with _connect() as conn:
        b = conn.execute(
            "SELECT a.id, a.merkle_root FROM logbook.logbook_anchors a "
            "WHERE EXISTS (SELECT 1 FROM logbook.logbook_anchor_proofs p WHERE p.batch_id = a.id) "
            "AND NOT EXISTS (SELECT 1 FROM logbook.logbook_anchor_proofs p WHERE p.batch_id = a.id "
            "                AND p.state IN ('pending', 'bitcoin')) "
            "AND NOT EXISTS (SELECT 1 FROM logbook.logbook_anchor_proofs p WHERE p.batch_id = a.id "
            "                AND p.resend > 0 AND p.next_try > ?) "
            "ORDER BY a.id DESC LIMIT 1", (int(now),)).fetchone()
    if b is not None and not _shutting_down():
        try:
            answers = await _submit(b["merkle_root"])
        except Exception as e:
            if _is_blocked(e):
                out["network"] = "airgap"
                return out
            answers = None
        usable = isinstance(answers, dict) and any(
            isinstance(r, dict) and r.get("status") == "submitted" for r in answers.values())
        if usable:
            reached += 1
            now = _now()
            with _connect() as conn:
                good = _rows_for_submission(conn, b["id"], b["merkle_root"], _iso(now), 1, answers, now)
                if not good:                     # reached, but nothing usable: try again later, not at once
                    conn.execute("UPDATE logbook.logbook_anchor_proofs SET next_try = ?, tries = tries + 1 "
                                 "WHERE batch_id = ? AND resend = 1", (int(now) + 6 * 3600, b["id"]))
                _refresh_batch(conn, b["id"])
                conn.commit()
            out["resent"] = 1
        else:
            failed += 1

    # 2. ask calendars for finished proofs
    budget = ASKS_ON_DEMAND if force else ASKS_PER_TICK
    with _connect() as conn:
        rows = conn.execute(
            "SELECT p.id, p.batch_id, p.source, p.sent_ts, p.proof, p.calendar, p.commitment, p.tries, "
            "       p.note, a.merkle_root, "
            "       (SELECT COUNT(*) FROM logbook.logbook_anchor_proofs q "
            "        WHERE q.batch_id = p.batch_id AND q.state = 'bitcoin') AS done "
            "FROM logbook.logbook_anchor_proofs p JOIN logbook.logbook_anchors a ON a.id = p.batch_id "
            "WHERE p.state = 'pending' AND (p.next_try <= ? OR ?) "
            "ORDER BY done ASC, p.batch_id DESC, p.next_try ASC, p.id ASC LIMIT ?",
            (int(now), 1 if force else 0, budget * 4)).fetchall()
    asked_batches = {}
    for p in rows:
        if out["asked"] >= budget or _shutting_down():
            break
        if p["done"] + asked_batches.get(p["batch_id"], 0) >= PROOFS_WANTED:
            continue                             # this batch has (or is getting) enough finished proofs
        url = "%s/timestamp/%s" % (p["calendar"], p["commitment"])
        try:
            status, body = await _http("GET", url)
        except Exception as e:
            if _is_blocked(e):
                out["network"] = "airgap"
                break
            failed += 1
            with _connect() as conn:
                conn.execute("UPDATE logbook.logbook_anchor_proofs SET next_try = ?, note = ?, updated_ts = ? "
                             "WHERE id = ?", (int(_now()) + 600, "could not reach %s" % _host(p["calendar"]),
                                              _iso(), p["id"]))
                conn.commit()
            continue
        reached += 1
        out["asked"] += 1
        fin = _take_answer(p, status, body)
        if fin:
            out["finished"] += 1
            asked_batches[p["batch_id"]] = asked_batches.get(p["batch_id"], 0) + 1

    if failed and not reached:                   # nothing answered: the network is down
        _pause_step = min(_pause_step + 1, 4)
        _pause_until = _now() + 300 * (2 ** (_pause_step - 1))
        out["network"] = "paused"
    elif reached:
        _pause_step, _pause_until = 0, 0.0
    if out["finished"] or out["resent"]:
        _log("info", "anchor proofs: %d finished, %d batch sent again" % (out["finished"], out["resent"]))
    return out


def _take_answer(p, status: int, body: bytes) -> bool:
    """Record a calendar's answer to /timestamp/<commitment>. True when the
    proof now ends at a Bitcoin block."""
    now = _now()
    sent = _unix(p["sent_ts"]) or int(now)
    age = now - sent
    tries = int(p["tries"]) + 1
    f = {"tries": tries, "next_try": int(now) + _wait(sent, now)}
    finished = False
    if status == 200:
        try:
            node = ots.parse(bytes(p["proof"]), bytes.fromhex(p["merkle_root"]))
            if not ots.attach(node, bytes.fromhex(p["commitment"]), body):
                raise ots.OtsError("the stored proof no longer holds its commitment")
            f["proof"] = ots.serialize(node)
            done = ots.bitcoin(node)
        except (ots.OtsError, ValueError) as e:
            f.update(state="bad" if tries >= 5 else "pending",
                     note="the calendar's answer cannot be read: %s" % str(e)[:120])
        else:
            if done:
                h, block_root, _steps = done[0]
                f.update(state="bitcoin", height=h, block_root=block_root[::-1].hex(), next_try=0,
                         note="the proof ends at Bitcoin block %d" % h)
                finished = True
            else:
                f.update(state="pending", note="the calendar answered, but not with a Bitcoin block yet")
    elif status == 404:
        text = body[:120].decode("ascii", "replace").strip().lower()
        if "not found" in text:
            # twice in a row, at least a day apart, for a commitment old enough to be in a block
            twice = p["note"] == NOT_YET and (age > 30 * 86400 or (age > 7 * 86400 and tries >= 4))
            f.update(state="gone" if twice else "pending", next_try=int(now) + min(_wait(sent, now), 86400),
                     note="the calendar does not know this commitment" if twice else NOT_YET)
        else:
            f.update(state="pending", note="the calendar holds it; waiting for Bitcoin")
    else:
        f.update(state="pending", note="the calendar answered %d" % status)
    with _connect() as conn:
        sets = ["tries = ?", "next_try = ?", "note = ?", "updated_ts = ?", "state = ?"]
        vals = [f["tries"], f["next_try"], f["note"][:300], _iso(now), f["state"]]
        for k in ("proof", "height", "block_root"):
            if k in f:
                sets.append("%s = ?" % k)
                vals.append(f[k])
        conn.execute("UPDATE logbook.logbook_anchor_proofs SET %s WHERE id = ?" % ", ".join(sets),
                     vals + [p["id"]])
        _refresh_batch(conn, p["batch_id"])
        conn.commit()
    return finished


# ---------------------------------------------------------------- checking a block (the operator's click)

async def fetch_block(height: int) -> dict:
    """Fetch block `height`'s header from the block sources and check it:
    it is the block the sources name at that height, the sources agree, its
    proof-of-work holds at Bitcoin's difficulty and it has 6 confirmations.
    Records nothing; raises AnchorError. Runs only when asked (a click)."""
    if _airgap():
        raise AnchorError(423, "Airgap is on, so HOM3 will not contact a block source. Turn airgap off in "
                               "Security to check block %d, or look the block up yourself." % height)
    srcs = settings()["block_sources"]
    got, notes, tips = [], [], []
    for s in srcs:
        host = _host(s)
        try:
            st, body = await _http("GET", "%s/block-height/%d" % (s, height), accept="text/plain")
            if st != 200:
                notes.append("%s: no block %d (answered %d)" % (host, height, st))
                continue
            bh = body.decode("ascii", "replace").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{64}", bh):
                notes.append("%s: did not answer with a block hash" % host)
                continue
            st, body = await _http("GET", "%s/block/%s/header" % (s, bh), accept="text/plain")
            text = body.decode("ascii", "replace").strip().lower()
            if st != 200 or not re.fullmatch(r"[0-9a-f]{160}", text):
                notes.append("%s: did not answer with a block header" % host)
                continue
            header = bytes.fromhex(text)
            facts = ots.header_facts(header)
            if facts["hash"] != bh:
                notes.append("%s: served a header that is not the block it named" % host)
                continue
            tip = None
            try:
                st, body = await _http("GET", "%s/blocks/tip/height" % s, accept="text/plain")
                if st == 200 and re.fullmatch(rb"\s*\d{1,9}\s*", body):
                    tip = int(body)
            except Exception as e:
                if _is_blocked(e):
                    raise
            if tip is not None:
                tips.append(tip)
            got.append((host, header, facts))
        except ots.OtsError as e:
            notes.append("%s: %s" % (host, e))
        except Exception as e:
            if _is_blocked(e):
                raise AnchorError(423, "Airgap is on, so HOM3 will not contact a block source.") from None
            notes.append("%s: could not be reached" % host)
    if not got:
        raise AnchorError(502, "No block source gave block %d. %s" % (height, "; ".join(notes)[:300]))
    if len({h for _host_, h, _f in got}) > 1:
        raise AnchorError(409, "The block sources disagree about block %d (a reorganisation, or one of them "
                               "is wrong). Nothing was recorded; try again later." % height)
    host0, header, facts = got[0]
    now = _now()
    if facts["difficulty"] < ots.MIN_DIFFICULTY:
        raise AnchorError(409, "The header served for block %d has a difficulty of %d, far below Bitcoin's. "
                               "Nothing was recorded." % (height, facts["difficulty"]))
    if facts["time"] > now + 3 * 3600:
        raise AnchorError(409, "The header served for block %d is dated in the future. Nothing was recorded."
                          % height)
    if not tips:
        raise AnchorError(502, "The block sources did not say how long the chain is, so HOM3 cannot count "
                               "confirmations. Nothing was recorded; try again later.")
    confirmations = max(tips) - height + 1
    if confirmations < MIN_CONFIRMATIONS:
        raise AnchorError(409, "Block %d has %d confirmation%s; HOM3 records a block at %d. Try again in an "
                               "hour." % (height, max(confirmations, 0), "" if confirmations == 1 else "s",
                                          MIN_CONFIRMATIONS))
    return {"height": height, "hash": facts["hash"], "header": header.hex(), "time": facts["time"],
            "time_utc": _iso(facts["time"]), "difficulty": facts["difficulty"],
            "merkle_root": facts["merkle_root"][::-1].hex(), "confirmations": confirmations,
            "sources": [h for h, _b, _f in got], "checked_utc": _iso(now), "notes": notes}


async def check_block(height) -> dict:
    """Check the Bitcoin block this logbook's proofs end at (fetch_block),
    then record it: the proofs whose Merkle root the block holds stand, the
    others are set aside. Runs only when asked."""
    try:
        height = int(height)
    except (TypeError, ValueError):
        raise AnchorError(400, "which block?") from None
    with _connect() as conn:
        ensure(conn)
        proofs = conn.execute("SELECT id, batch_id, block_root, sent_ts FROM logbook.logbook_anchor_proofs "
                              "WHERE state = 'bitcoin' AND height = ?", (height,)).fetchall()
    if not proofs:
        raise AnchorError(404, "no proof in the logbook ends at block %s" % height)
    blk = await fetch_block(height)
    match, wrong = [], []
    for p in proofs:
        # a block mined before the root was sent cannot hold it
        if p["block_root"] == blk["merkle_root"] and blk["time"] >= _unix(p["sent_ts"]) - 3 * 3600:
            match.append(p)
        else:
            wrong.append(p)
    with _connect() as conn:
        ensure(conn)
        conn.execute("INSERT OR REPLACE INTO logbook.logbook_anchor_blocks (height, hash, header, time, "
                     "difficulty, checked_ts, sources) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (height, blk["hash"], blk["header"], blk["time"], blk["difficulty"], blk["checked_utc"],
                      json.dumps(blk["sources"])))
        for p in wrong:
            conn.execute("UPDATE logbook.logbook_anchor_proofs SET state = 'bad', note = ?, updated_ts = ? "
                         "WHERE id = ?", ("does NOT match Bitcoin block %d: the block's Merkle root is %s"
                                          % (height, blk["merkle_root"]), blk["checked_utc"], p["id"]))
        for bid in sorted({p["batch_id"] for p in proofs}):
            _refresh_batch(conn, bid)
        conn.commit()
    if wrong:
        _log("warn", "anchor proofs: %d proof(s) did not match Bitcoin block %d" % (len(wrong), height))
    return {"ok": True, "height": height, "hash": blk["hash"], "time": blk["time"],
            "time_utc": blk["time_utc"], "difficulty": blk["difficulty"], "confirmations": blk["confirmations"],
            "sources": blk["sources"], "batches": sorted({p["batch_id"] for p in match}),
            "mismatched": sorted({p["batch_id"] for p in wrong}), "notes": blk["notes"]}


# ---------------------------------------------------------------- what the pages show

def summary(conn) -> dict:
    """Counts for the logbook shelf, the Audit panel and Ethos."""
    ensure(conn)
    one = lambda sql, *a: int(conn.execute(sql, a).fetchone()[0] or 0)
    total = one("SELECT COUNT(*) FROM logbook.logbook_anchors")
    in_btc = one("SELECT COUNT(*) FROM logbook.logbook_anchors WHERE bitcoin_height IS NOT NULL")
    checked = one("SELECT COUNT(*) FROM logbook.logbook_anchors WHERE bitcoin_height IS NOT NULL "
                  "AND confirmed_ts IS NOT NULL")
    waiting = one("SELECT COUNT(DISTINCT batch_id) FROM logbook.logbook_anchor_proofs WHERE state = 'pending' "
                  "AND batch_id NOT IN (SELECT id FROM logbook.logbook_anchors WHERE bitcoin_height IS NOT NULL)")
    looked = one("SELECT COUNT(DISTINCT batch_id) FROM logbook.logbook_anchor_proofs")
    again = one("SELECT COUNT(DISTINCT batch_id) FROM logbook.logbook_anchor_proofs WHERE resend > 0")
    # Batches no calendar holds (every answer unsent or refused): not "sent", and not "sent again"
    not_sent = one("SELECT COUNT(*) FROM (SELECT batch_id FROM logbook.logbook_anchor_proofs GROUP BY batch_id "
                   "HAVING SUM(CASE WHEN state IN ('unsent', 'refused') THEN 0 ELSE 1 END) = 0)")
    last = conn.execute("SELECT MAX(bitcoin_height) FROM logbook.logbook_anchors").fetchone()[0]
    unchecked = [r[0] for r in conn.execute(
        "SELECT DISTINCT bitcoin_height FROM logbook.logbook_anchors WHERE bitcoin_height IS NOT NULL "
        "AND confirmed_ts IS NULL ORDER BY bitcoin_height DESC LIMIT 200")]
    heights = {int(r[0]): int(r[1]) for r in conn.execute(
        "SELECT id, bitcoin_height FROM logbook.logbook_anchors WHERE bitcoin_height IS NOT NULL "
        "ORDER BY id DESC LIMIT 500")}
    return {"batches": total, "in_bitcoin": in_btc, "checked": checked, "waiting": waiting,
            "to_send_again": max(looked - in_btc - waiting - not_sent, 0), "not_sent": not_sent,
            "not_looked_at": max(total - looked, 0),
            "sent_again": again, "last_block": last, "unchecked_blocks": unchecked, "heights": heights,
            "airgap": _airgap(), "paused": _now() < _pause_until, "last_pass": dict(_last)}


def _state(batch, proofs: list, block) -> tuple:
    """(state, plain words) for one batch."""
    bid = batch["id"]
    done = [p for p in proofs if p["state"] == "bitcoin"]
    waiting = [p for p in proofs if p["state"] == "pending"]
    again = any(p["resend"] for p in proofs)
    first = [p for p in proofs if not p["resend"]]
    never = bool(first) and all(p["state"] in NOT_SENT for p in first)
    late = ""
    if again and never:
        # A batch that never reached a calendar was not "sent again"
        late = (" It did not reach a calendar when it was made; its Merkle root was first taken on %s: the "
                "Bitcoin date counts from then." % max(p["sent_ts"] for p in proofs if p["resend"]))
    elif again:
        late = (" Its first answers from the calendars were not kept whole, so its Merkle root was sent again on "
                "%s: the Bitcoin date counts from then." % max(p["sent_ts"] for p in proofs if p["resend"]))
    if batch["bitcoin_height"] and batch["confirmed_ts"] and block:
        return "checked", ("In Bitcoin block %d, mined %s. HOM3 checked that block's header on %s (proof-of-work "
                           "and Merkle root; served by %s)." % (
                               batch["bitcoin_height"], batch["confirmed_ts"], block["checked_ts"],
                               ", ".join(json.loads(block["sources"])))) + late
    if batch["bitcoin_height"] and done:
        root = sorted(p["block_root"] for p in done if p["height"] == batch["bitcoin_height"])
        return "bitcoin", ("The calendars' proof ends at Bitcoin block %d. HOM3 has not checked that block: "
                           "press Check the block, or look it up in any explorer or your own node (its Merkle "
                           "root must be %s)." % (batch["bitcoin_height"], root[0] if root else "?")) + late
    if waiting:
        nxt = min((p["next_try"] for p in waiting), default=0)
        when = ("HOM3 asks again about %s." % _iso(nxt)) if nxt > _now() else "HOM3 asks again within minutes."
        return "waiting", ("Batch %d is held by %d calendar%s (sent %s). Calendars put batches into Bitcoin "
                           "within hours. %s" % (bid, len(waiting), "" if len(waiting) == 1 else "s",
                                                 max(p["sent_ts"] for p in waiting), when)) + late
    if not proofs:
        return "new", "Batch %d has not been looked at yet (HOM3 does that within a minute of starting)." % bid
    why = sorted({p["note"] for p in proofs if p["note"]})
    if all(p["state"] in NOT_SENT for p in proofs):
        # No calendar holds this batch's Merkle root, so nothing ties it to a time yet
        return "unsent", ("Batch %d has not reached a calendar. Why: %s. Until one holds its Merkle root, nothing "
                          "ties this batch to a time. HOM3 sends it; one batch a minute." % (bid, "; ".join(why)[:200] or "?"))
    return "queued", ("Batch %d has no answer that can be completed (%s). Its Merkle root will be sent to the "
                      "calendars again; HOM3 does one batch a minute." % (bid, "; ".join(why)[:200] or "none kept"))


def _batch_view(conn, batch, with_proof: bool = False) -> dict:
    proofs = [dict(r) for r in conn.execute(
        "SELECT id, source, resend, sent_ts, state, proof, calendar, commitment, height, block_root, tries, "
        "next_try, note, updated_ts FROM logbook.logbook_anchor_proofs WHERE batch_id = ? ORDER BY resend, id",
        (batch["id"],))]
    block = None
    if batch["bitcoin_height"]:
        block = conn.execute("SELECT height, hash, header, time, difficulty, checked_ts, sources FROM "
                             "logbook.logbook_anchor_blocks WHERE height = ?", (batch["bitcoin_height"],)).fetchone()
        if block is not None and not any(p["state"] == "bitcoin" and p["height"] == block["height"]
                                         and p["block_root"] == _header_root(block["header"]) for p in proofs):
            block = None
    state, text = _state(batch, proofs, block)
    from app import merkle6962         # Which tree made the root
    tree = merkle6962.version(conn, batch["id"])
    out = {"id": batch["id"], "made": batch["submitted_ts"], "entries": batch["event_count"],
           "merkle_root": batch["merkle_root"], "merkle_tree": tree, "merkle_tree_name": merkle6962.NAMES[tree],
           "state": state, "text": text,
           "height": batch["bitcoin_height"], "block_time": batch["confirmed_ts"],
           "block": ({"height": block["height"], "hash": block["hash"], "time": block["time"],
                      "time_utc": _iso(block["time"]), "difficulty": block["difficulty"],
                      "checked": block["checked_ts"], "sources": json.loads(block["sources"]),
                      "header": block["header"]} if block is not None else None),
           "proofs": [{"id": p["id"], "source": _host(p["source"]) if p["source"] else "", "again": bool(p["resend"]),
                       "sent": p["sent_ts"], "state": p["state"], "calendar": _host(p["calendar"] or ""),
                       "height": p["height"], "block_root": p["block_root"], "tries": p["tries"],
                       "next_try": _iso(p["next_try"]) if p["next_try"] and p["state"] == "pending" else "",
                       "note": p["note"]} for p in proofs]}
    if with_proof:
        out["_rows"] = proofs
    return out


_BATCH_COLS = "id, submitted_ts, merkle_root, event_count, confirmed_ts, bitcoin_height"


def batches(conn, page: int = 1, per: int = 25) -> dict:
    ensure(conn)
    page, per = max(int(page), 1), min(max(int(per), 1), 100)
    total = int(conn.execute("SELECT COUNT(*) FROM logbook.logbook_anchors").fetchone()[0])
    rows = conn.execute("SELECT %s FROM logbook.logbook_anchors ORDER BY id DESC LIMIT ? OFFSET ?" % _BATCH_COLS,
                        (per, (page - 1) * per)).fetchall()
    return {"page": page, "per": per, "total": total, "batches": [_batch_view(conn, b) for b in rows]}


def batch(conn, batch_id) -> dict | None:
    ensure(conn)
    b = conn.execute("SELECT %s FROM logbook.logbook_anchors WHERE id = ?" % _BATCH_COLS,
                     (int(batch_id),)).fetchone()
    return _batch_view(conn, b) if b is not None else None


def proof_parts(conn, batch_id) -> dict | None:
    """Everything a proof kit or a proof package carries for one batch:
      state, text      as the pages show them
      proofs           finished ones: the calendar, when it was sent, the
                       steps from the batch's Merkle root to the block's
                       Merkle root, the block height
      waiting          calendars that hold it but have no block yet
      blocks           {height: header, hash, time, ...} for checked blocks
      ots_hex          one standard .ots file (hex) holding every proof
    None when the logbook has no such batch."""
    ensure(conn)
    b = conn.execute("SELECT %s FROM logbook.logbook_anchors WHERE id = ?" % _BATCH_COLS,
                     (int(batch_id),)).fetchone()
    if b is None:
        return None
    v = _batch_view(conn, b, with_proof=True)
    root = bytes.fromhex(b["merkle_root"])
    merged, done, waiting, blocks = None, [], [], {}
    for p in v.pop("_rows"):
        if p["state"] not in ("pending", "bitcoin") or not p["proof"]:
            continue
        try:
            node = ots.parse(bytes(p["proof"]), root)
        except ots.OtsError:
            continue
        if p["state"] == "bitcoin":
            for h, block_root, steps in ots.bitcoin(node):
                done.append({"calendar": p["calendar"] or "", "sent_utc": p["sent_ts"], "sent_again": bool(p["resend"]),
                             "block_height": h, "block_merkle_root": block_root[::-1].hex(),
                             "steps": ots.steps_text(steps)})
                blk = conn.execute("SELECT height, hash, header, time, difficulty, checked_ts, sources FROM "
                                   "logbook.logbook_anchor_blocks WHERE height = ?", (h,)).fetchone()
                if blk is not None and _header_root(blk["header"]) == block_root[::-1].hex():
                    blocks[str(h)] = {"hash": blk["hash"], "header": blk["header"], "time": blk["time"],
                                      "time_utc": _iso(blk["time"]), "difficulty": blk["difficulty"],
                                      "checked_utc": blk["checked_ts"], "sources": json.loads(blk["sources"])}
        else:
            waiting.append({"calendar": p["calendar"] or "", "sent_utc": p["sent_ts"], "sent_again": bool(p["resend"])})
        merged = node if merged is None else ots.merge(merged, node)
    ots_hex = ""
    if merged is not None:
        try:
            ots_hex = ots.detached(root, merged).hex()
        except ots.OtsError:
            ots_hex = ""
    done.sort(key=lambda d: (d["block_height"], d["calendar"]))
    return {"batch": v["id"], "made_utc": v["made"], "merkle_root": v["merkle_root"], "state": v["state"],
            "text": v["text"], "block_height": v["height"], "proofs": done, "waiting": waiting, "blocks": blocks,
            "ots_hex": ots_hex}
