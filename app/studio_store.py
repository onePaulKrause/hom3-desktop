"""
studio_store: the merged Social + Content Creation pipeline (v4h).

One surface, one gate. Items move through a single pipeline:

    CREATION (idea/asset)  ->  DRAFT  ->  POSTED

The POST gate is the one clear action: it stamps posted_ts and
REGISTERS the content (SHA-256 over title+body) so every post carries
a local provenance record -- what went out, exactly, and when.
Local-first: no platform credentials ship; the operator carries the
registered content to the platform, and the record stands either way.

Nothing is removed, everything is kept and streamlined:
  * WORKFLOWS are registered by name -- reusable step lists with
    default platforms -- attachable to any item; per-item step state
    persists (checkbox progress).
  * PROJECTS spin off from any item: the item gains a project slug and,
    if the item is assigned, the project CONTEXT is bound to that
    team/agent through the v4g agents registry (guarded import -- the
    Studio works standalone if agents are absent).
  * ASSIGNMENT: every item can carry team:<id> or agent:<id>.

Storage: data/studio.db sqlite sidecar (operator-private,
NEVER-CLOBBER). Timestamps are ints; ASCII-only source.
Soli Deo Gloria.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time

DB = os.environ.get("HOM3_STUDIO_DB", os.path.join("data", "studio.db"))

KINDS = ("creation", "draft", "posted")

PLATFORMS = ("x", "instagram", "youtube", "tiktok", "linkedin",
             "hackernoon", "farcaster", "nostr", "site")


def _now() -> int:
    return int(time.time())


def _slug(s: str) -> str:
    out = "".join(c if (c.isalnum() or c in "-_") else "-"
                  for c in str(s).lower()).strip("-")
    while "--" in out:
        out = out.replace("--", "-")
    return out[:48]


def _db():
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    db = sqlite3.connect(DB)
    db.execute(
        "CREATE TABLE IF NOT EXISTS st_items ("
        "id INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
        "title TEXT NOT NULL, body TEXT NOT NULL,"
        "platforms TEXT NOT NULL DEFAULT '',"
        "tags TEXT NOT NULL DEFAULT '',"
        "project TEXT NOT NULL DEFAULT '',"
        "assigned TEXT NOT NULL DEFAULT '',"
        "workflow TEXT NOT NULL DEFAULT '',"
        "step_state TEXT NOT NULL DEFAULT '',"
        "created INTEGER NOT NULL, updated INTEGER NOT NULL,"
        "posted_ts INTEGER, content_sha TEXT)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS st_workflows ("
        "id TEXT PRIMARY KEY, name TEXT NOT NULL,"
        "steps TEXT NOT NULL, platforms TEXT NOT NULL DEFAULT '',"
        "created INTEGER NOT NULL)")
    db.commit()
    return db


_COLS = ("id", "kind", "title", "body", "platforms", "tags", "project",
         "assigned", "workflow", "step_state", "created", "updated",
         "posted_ts", "content_sha")


def _row(r) -> dict:
    d = dict(zip(_COLS, r))
    d["platforms"] = [p for p in (d["platforms"] or "").split(",") if p]
    d["tags"] = [t for t in (d["tags"] or "").split(",") if t]
    try:
        d["step_state"] = json.loads(d["step_state"] or "[]")
    except Exception:
        d["step_state"] = []
    return d


def _csv(vals, cap=24) -> str:
    out = []
    for v in (vals or [])[:32]:
        tok = _slug(v)[:cap]
        if tok and tok not in out:
            out.append(tok)
    return ",".join(out)


def create_item(spec: dict) -> dict:
    db = _db()
    ts = _now()
    kind = spec.get("kind") if spec.get("kind") in KINDS else "creation"
    cur = db.execute(
        "INSERT INTO st_items (kind, title, body, platforms, tags,"
        " project, assigned, workflow, step_state, created, updated)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (kind, str(spec.get("title", ""))[:160],
         str(spec.get("body", ""))[:20000],
         _csv(spec.get("platforms")), _csv(spec.get("tags")),
         _slug(spec.get("project", "")),
         str(spec.get("assigned", ""))[:80],
         _slug(spec.get("workflow", "")),
         json.dumps(spec.get("step_state") or [],
                    separators=(",", ":")),
         ts, ts))
    db.commit()
    return get_item(cur.lastrowid)


def get_item(iid: int) -> dict:
    db = _db()
    r = db.execute("SELECT * FROM st_items WHERE id=?",
                   (int(iid),)).fetchone()
    if not r:
        raise KeyError("no such item")
    return _row(r)


def update_item(iid: int, spec: dict) -> dict:
    db = _db()
    it = get_item(iid)
    fields, vals = [], []

    def setf(col, val):
        fields.append(col + "=?")
        vals.append(val)

    if "title" in spec:
        setf("title", str(spec["title"])[:160])
    if "body" in spec:
        setf("body", str(spec["body"])[:20000])
    if "platforms" in spec:
        setf("platforms", _csv(spec["platforms"]))
    if "tags" in spec:
        setf("tags", _csv(spec["tags"]))
    if "project" in spec:
        setf("project", _slug(spec["project"]))
    if "assigned" in spec:
        setf("assigned", str(spec["assigned"])[:80])
    if "workflow" in spec:
        setf("workflow", _slug(spec["workflow"]))
    if "step_state" in spec:
        setf("step_state", json.dumps(spec["step_state"] or [],
                                      separators=(",", ":")))
    if "kind" in spec and spec["kind"] in KINDS and \
            spec["kind"] != "posted":
        setf("kind", spec["kind"])   # posting only via the gate
    if not fields:
        return it
    setf("updated", _now())
    vals.append(int(iid))
    db.execute("UPDATE st_items SET " + ",".join(fields) +
               " WHERE id=?", vals)
    db.commit()
    return get_item(iid)


def post_item(iid: int) -> dict:
    """THE GATE. Stamps the moment and registers the exact content:
    sha-256 over title + newline + body. The record is the receipt."""
    db = _db()
    it = get_item(iid)
    ts = _now()
    sha = hashlib.sha256(
        (it["title"] + "\n" + it["body"]).encode("utf-8")).hexdigest()
    db.execute("UPDATE st_items SET kind='posted', posted_ts=?,"
               " content_sha=?, updated=? WHERE id=?",
               (ts, sha, ts, int(iid)))
    db.commit()
    return get_item(iid)


def delete_item(iid: int) -> None:
    db = _db()
    db.execute("DELETE FROM st_items WHERE id=?", (int(iid),))
    db.commit()


def list_state() -> dict:
    db = _db()
    rows = db.execute(
        "SELECT * FROM st_items ORDER BY updated DESC").fetchall()
    items = [_row(r) for r in rows]
    wf = [dict(id=r[0], name=r[1],
               steps=json.loads(r[2] or "[]"),
               platforms=[p for p in (r[3] or "").split(",") if p],
               created=r[4])
          for r in db.execute(
              "SELECT * FROM st_workflows ORDER BY created").fetchall()]
    return {
        "creations": [i for i in items if i["kind"] == "creation"],
        "drafts": [i for i in items if i["kind"] == "draft"],
        "posted": sorted([i for i in items if i["kind"] == "posted"],
                         key=lambda i: -(i["posted_ts"] or 0)),
        "workflows": wf,
        "platforms": list(PLATFORMS),
    }


# --------------------------------------------------------------------
# registered workflows
# --------------------------------------------------------------------

def save_workflow(spec: dict) -> dict:
    db = _db()
    name = str(spec.get("name", "")).strip()[:64]
    if not name:
        raise ValueError("workflow needs a name")
    wid = _slug(spec.get("id") or name)
    steps = [str(s)[:200] for s in (spec.get("steps") or [])[:40]
             if str(s).strip()]
    db.execute(
        "INSERT INTO st_workflows (id, name, steps, platforms, created)"
        " VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
        " name=excluded.name, steps=excluded.steps,"
        " platforms=excluded.platforms",
        (wid, name, json.dumps(steps, separators=(",", ":")),
         _csv(spec.get("platforms")), _now()))
    db.commit()
    return {"id": wid, "name": name, "steps": steps,
            "platforms": [p for p in _csv(
                spec.get("platforms")).split(",") if p]}


def delete_workflow(wid: str) -> None:
    db = _db()
    db.execute("DELETE FROM st_workflows WHERE id=?", (_slug(wid),))
    db.commit()


# --------------------------------------------------------------------
# project spin-off (agents registry integration, guarded)
# --------------------------------------------------------------------

def spin_project(iid: int, name: str) -> dict:
    """Give the item a project slug; if the item is assigned, bind the
    project CONTEXT to that team/agent in the agents registry. Studio
    stays fully functional when the registry is absent."""
    slug = _slug(name)
    if not slug:
        raise ValueError("project needs a name")
    it = update_item(iid, {"project": slug})
    bound = ""
    if it.get("assigned"):
        try:
            from app import agents_registry as ar
            ar.assign("project:" + slug, it["assigned"])
            bound = it["assigned"]
        except Exception:
            bound = ""
    return {"item": it, "project": slug, "bound": bound}
