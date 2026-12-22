"""
charthouse_engine: HOM3 sovereign memory.

Legendary memory: categorized, integer-weighted, cross-app, multi-agent,
fully visible, fully operator-editable, tamper-evident. In house, on box.

Layers:
  L0 STRATA   existing per-app SQLite files, attached READ-ONLY and
              federated at query time. NEVER written, NEVER migrated.
  L1 LEDGER   append-only, hash-chained event log (add/revise/reweight/
              ferry/tombstone). An edit is a new event, never a mutation.
  L2 STATE    derived cache + FTS index, rebuildable from L1.
  L3 MANIFEST per-agent boot context (fleet invariants + own legendary
              tier + top working memories), deterministic and hashable.

Weights are integers 0..1000, visible and manually set; every reweight
is a logged event with a reason. No floats, no hidden decay.

Storage: data/charthouse.db. Timestamps int. ASCII-only.
Ed25519 witness is a documented hook (sign_hook); the hash chain is the
tamper-evidence shipped here. Soli Deo Gloria.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time

DB = os.environ.get("HOM3_CHARTHOUSE_DB",
                    os.path.join("data", "charthouse.db"))
GENESIS = "0" * 64
TIERS = ((900, "LEGENDARY"), (700, "CORE"), (400, "WORKING"),
         (100, "LOG"), (0, "CHAFF"))
IDENT = re.compile(r"^[A-Za-z0-9_]+$")
BASE_CATS = ("invariant", "identity", "decision", "fact", "preference",
             "task", "contact", "episode", "artifact", "credentialref")


def _now() -> int:
    return int(time.time())


def _canon(o) -> str:
    return json.dumps(o, sort_keys=True, separators=(",", ":"))


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sign_hook(line: str):
    """HOOK: wire the hom3sync Ed25519 signer here to witness each event
    into the logbook. The append-only hash chain stands on its own."""
    return None


def tier(w: int) -> str:
    for floor, name in TIERS:
        if w >= floor:
            return name
    return "CHAFF"


def _db():
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    db = sqlite3.connect(DB)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(
        "CREATE TABLE IF NOT EXISTS ch_ledger("
        " seq INTEGER PRIMARY KEY, line TEXT NOT NULL);"
        "CREATE TABLE IF NOT EXISTS ch_state("
        " id TEXT PRIMARY KEY, agent TEXT, scope TEXT, app TEXT,"
        " cat TEXT, w INTEGER, ts INTEGER, txt TEXT, grants TEXT,"
        " dead INTEGER, uses INTEGER);"
        "CREATE TABLE IF NOT EXISTS ch_strata("
        " id INTEGER PRIMARY KEY, path TEXT, tbl TEXT, col TEXT,"
        " added INTEGER);"
        "CREATE TABLE IF NOT EXISTS ch_meta(k TEXT PRIMARY KEY, v TEXT);")
    fts = "1"
    try:
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS ch_fts "
                   "USING fts5(id UNINDEXED, txt)")
    except sqlite3.OperationalError:
        fts = "0"
    db.execute("INSERT OR REPLACE INTO ch_meta(k,v) VALUES('fts',?)",
               (fts,))
    db.commit()
    return db


def _has_fts(db) -> bool:
    row = db.execute("SELECT v FROM ch_meta WHERE k='fts'").fetchone()
    return bool(row) and row[0] == "1"


def _apply(db, rec, fts):
    op, mid = rec["op"], rec["id"]
    if op == "add":
        db.execute("INSERT OR REPLACE INTO ch_state VALUES"
                   "(?,?,?,?,?,?,?,?,?,0,0)",
                   (mid, rec["agent"], rec["scope"], rec.get("app", ""),
                    rec["cat"], int(rec["w"]), int(rec["ts"]),
                    rec["txt"], "[]"))
        if fts:
            db.execute("INSERT INTO ch_fts(id,txt) VALUES(?,?)",
                       (mid, rec["txt"]))
    elif op == "revise":
        db.execute("UPDATE ch_state SET txt=?, ts=? WHERE id=?",
                   (rec["txt"], int(rec["ts"]), mid))
        if fts:
            db.execute("DELETE FROM ch_fts WHERE id=?", (mid,))
            db.execute("INSERT INTO ch_fts(id,txt) VALUES(?,?)",
                       (mid, rec["txt"]))
    elif op == "reweight":
        db.execute("UPDATE ch_state SET w=? WHERE id=?",
                   (int(rec["w"]), mid))
    elif op == "ferry":
        row = db.execute("SELECT grants FROM ch_state WHERE id=?",
                         (mid,)).fetchone()
        if row:
            grants = json.loads(row[0])
            if rec["to"] not in grants:
                grants.append(rec["to"])
            db.execute("UPDATE ch_state SET grants=? WHERE id=?",
                       (_canon(grants), mid))
    elif op == "tombstone":
        db.execute("UPDATE ch_state SET dead=1 WHERE id=?", (mid,))
        if fts:
            db.execute("DELETE FROM ch_fts WHERE id=?", (mid,))


def _emit(db, rec):
    if not db.in_transaction:               # nothing else adds a line in between
        db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        "SELECT line FROM ch_ledger ORDER BY seq DESC LIMIT 1").fetchone()
    rec["prev"] = _sha(row[0].encode("ascii")) if row else GENESIS
    line = _canon(rec)
    sign_hook(line)
    db.execute("INSERT INTO ch_ledger(line) VALUES(?)", (line,))
    _apply(db, rec, _has_fts(db))
    db.commit()
    return rec


def _score(w, ts, uses, now):
    age_days = (now - ts) // 86400
    return int(w) + min(int(uses), 50) * 2 + max(0, 100 - age_days)


# ---- public API ----

def add(txt, agent="operator", cat="fact", w=400, scope="private",
        app="") -> dict:
    txt = str(txt).strip()
    if not txt:
        raise ValueError("txt required")
    w = max(0, min(1000, int(w)))
    ts = _now()
    mid = "m_" + _sha((str(ts) + agent + txt).encode("utf-8"))[:12]
    db = _db()
    rec = _emit(db, {"v": 1, "op": "add", "id": mid, "ts": ts,
                     "agent": agent, "scope": scope, "app": app,
                     "cat": cat, "w": w, "txt": txt})
    db.close()
    return {"id": mid, "tier": tier(w), "w": w, "agent": agent,
            "cat": cat, "scope": scope}


def _visible(db, agent, cat=None, minw=None):
    q = ("SELECT id,agent,scope,app,cat,w,ts,txt,grants,uses,dead "
         "FROM ch_state WHERE dead=0 AND "
         "(scope='fleet' OR agent=? OR grants LIKE ?)")
    p = [agent, '%"' + agent + '"%']
    if cat:
        q += " AND cat=?"
        p.append(cat)
    if minw is not None:
        q += " AND w>=?"
        p.append(int(minw))
    return db.execute(q, p).fetchall()


def recall(agent, query, k=5, cat=None) -> list:
    query = str(query).strip()
    if not query:
        return []
    db = _db()
    ids = None
    if _has_fts(db):
        match = " ".join('"%s"' % t for t in query.split() if t)
        if match:
            ids = set(r[0] for r in db.execute(
                "SELECT id FROM ch_fts WHERE ch_fts MATCH ?",
                (match,)).fetchall())
    now = _now()
    hits = []
    for row in _visible(db, agent, cat):
        mid, ag, scope, app, rcat, w, ts, txt, grants, uses, _ = row
        if ids is not None:
            if mid not in ids:
                continue
        elif query.lower() not in txt.lower():
            continue
        hits.append((_score(w, ts, uses, now), mid, rcat, app, w, txt))
    hits.sort(reverse=True)
    hits = hits[:max(1, int(k))]
    out = []
    for s, mid, rcat, app, w, txt in hits:
        db.execute("UPDATE ch_state SET uses=uses+1 WHERE id=?", (mid,))
        out.append({"id": mid, "score": s, "tier": tier(w), "w": w,
                    "cat": rcat, "app": app, "txt": txt})
    db.commit()
    db.close()
    return out


def _require(db, mid):
    if not db.execute("SELECT 1 FROM ch_state WHERE id=?",
                      (mid,)).fetchone():
        raise KeyError("no such memory: " + mid)


def revise(mid, txt, reason="") -> dict:
    db = _db()
    _require(db, mid)
    _emit(db, {"v": 1, "op": "revise", "id": mid, "ts": _now(),
               "txt": str(txt).strip(), "reason": reason})
    db.close()
    return {"id": mid, "op": "revise"}


def reweight(mid, w, reason="") -> dict:
    w = max(0, min(1000, int(w)))
    db = _db()
    _require(db, mid)
    _emit(db, {"v": 1, "op": "reweight", "id": mid, "ts": _now(),
               "w": w, "reason": reason})
    db.close()
    return {"id": mid, "w": w, "tier": tier(w)}


def ferry(mid, to, reason="") -> dict:
    to = str(to).strip()
    if not to:
        raise ValueError("target agent required")
    db = _db()
    _require(db, mid)
    _emit(db, {"v": 1, "op": "ferry", "id": mid, "ts": _now(),
               "to": to, "reason": reason})
    db.close()
    return {"id": mid, "to": to}


def tombstone(mid, reason="") -> dict:
    db = _db()
    _require(db, mid)
    _emit(db, {"v": 1, "op": "tombstone", "id": mid, "ts": _now(),
               "reason": reason})
    db.close()
    return {"id": mid, "op": "tombstone"}


def muster(agent=None, cat=None, minw=None) -> list:
    db = _db()
    q = ("SELECT id,agent,scope,app,cat,w,ts,uses,dead,txt "
         "FROM ch_state WHERE 1=1")
    p = []
    if agent:
        q += " AND agent=?"
        p.append(agent)
    if cat:
        q += " AND cat=?"
        p.append(cat)
    if minw is not None:
        q += " AND w>=?"
        p.append(int(minw))
    rows = db.execute(q + " ORDER BY w DESC, ts DESC", p).fetchall()
    db.close()
    return [{"id": r[0], "agent": r[1], "scope": r[2], "app": r[3],
             "cat": r[4], "w": r[5], "tier": tier(r[5]), "ts": r[6],
             "uses": r[7], "dead": bool(r[8]), "txt": r[9]}
            for r in rows]


def boot_manifest(agent, k=12) -> dict:
    """L3: deterministic per-agent boot context, hashable."""
    db = _db()
    now = _now()
    fleet = db.execute(
        "SELECT id,cat,w,txt FROM ch_state WHERE dead=0 AND "
        "(scope='fleet' OR w>=900) ORDER BY w DESC, id").fetchall()
    working = []
    for row in _visible(db, agent):
        mid, ag, scope, app, rcat, w, ts, txt, grants, uses, _ = row
        if w < 900 and scope != "fleet":
            working.append((_score(w, ts, uses, now), mid, w, txt))
    working.sort(reverse=True)
    db.close()
    ctx = ([{"id": r[0], "cat": r[1], "w": r[2], "txt": r[3]}
            for r in fleet] +
           [{"id": m, "w": w, "txt": t} for _, m, w, t in working[:k]])
    digest = _sha(_canon({"agent": agent, "ctx": ctx}).encode("utf-8"))
    return {"agent": agent, "count": len(ctx), "hash": digest,
            "context": ctx}


# ---- L0: read-only federation over existing app databases ----

def register_stratum(path, tbl, col) -> dict:
    if not (os.path.exists(path) and IDENT.match(tbl) and IDENT.match(col)):
        raise ValueError("need existing path and identifier table/col")
    db = _db()
    db.execute("INSERT INTO ch_strata(path,tbl,col,added) VALUES(?,?,?,?)",
               (path, tbl, col, _now()))
    db.commit()
    db.close()
    return {"path": path, "tbl": tbl, "col": col}


def list_strata() -> list:
    db = _db()
    rows = db.execute(
        "SELECT id,path,tbl,col FROM ch_strata ORDER BY id").fetchall()
    db.close()
    return [{"id": r[0], "path": r[1], "tbl": r[2], "col": r[3]}
            for r in rows]


def layer0_query(path, tbl, col, query, limit=25) -> dict:
    """Query an existing app DB READ-ONLY. Proves non-mutation by hashing
    the file before and after."""
    if not (os.path.exists(path) and IDENT.match(tbl) and IDENT.match(col)):
        raise ValueError("need existing path and identifier table/col")
    with open(path, "rb") as f:
        pre = _sha(f.read())
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        rows = con.execute(
            "SELECT rowid, %s FROM %s WHERE %s LIKE ? LIMIT ?"
            % (col, tbl, col), ("%" + query + "%", int(limit))).fetchall()
    finally:
        con.close()
    with open(path, "rb") as f:
        post = _sha(f.read())
    base = os.path.basename(path)
    hits = [{"ref": "layer0:%s:%s:%d" % (base, tbl, int(r[0])),
             "text": str(r[1])[:200]} for r in rows]
    return {"hits": hits, "count": len(hits), "sha_pre": pre[:16],
            "sha_post": post[:16],
            "readonly_ok": pre == post}


def verify() -> dict:
    db = _db()
    prev = GENESIS
    n = 0
    ok = True
    bad = 0
    for (line,) in db.execute("SELECT line FROM ch_ledger ORDER BY seq"):
        n += 1
        try:
            rec = json.loads(line)
        except ValueError:
            ok, bad = False, n
            break
        if rec.get("prev") != prev:
            ok, bad = False, n
            break
        prev = _sha(line.encode("ascii"))
    db.close()
    return {"ok": ok, "records": n, "head": prev[:16], "bad_record": bad}


def rebuild() -> dict:
    db = _db()
    db.execute("DELETE FROM ch_state")
    fts = _has_fts(db)
    if fts:
        db.execute("DELETE FROM ch_fts")
    n = 0
    for (line,) in db.execute(
            "SELECT line FROM ch_ledger ORDER BY seq").fetchall():
        _apply(db, json.loads(line), fts)
        n += 1
    db.commit()
    active = db.execute(
        "SELECT COUNT(*) FROM ch_state WHERE dead=0").fetchone()[0]
    db.close()
    return {"events": n, "active": active}


def state() -> dict:
    db = _db()
    total = db.execute(
        "SELECT COUNT(*) FROM ch_state WHERE dead=0").fetchone()[0]
    by_tier = {}
    for floor, name in TIERS:
        c = db.execute("SELECT COUNT(*) FROM ch_state WHERE dead=0 "
                       "AND w>=? AND w<?",
                       (floor, floor + 100000 if name == "LEGENDARY"
                        else _next_floor(floor))).fetchone()[0]
        by_tier[name] = c
    led = db.execute("SELECT COUNT(*) FROM ch_ledger").fetchone()[0]
    db.close()
    return {"active": total, "ledger_events": led, "by_tier": by_tier,
            "cats": list(BASE_CATS)}


def _next_floor(floor):
    order = [t[0] for t in TIERS]
    i = order.index(floor)
    return order[i - 1] if i > 0 else 1001
