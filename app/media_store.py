"""
media_store (v4j): pure on-node media library + capture persistence for
the merged MEDIA surface. No web framework imported here (engine/routes
split, matching the rest of HOM3). Local-first: nothing leaves the box.
Storage: data/media/ plus data/media_index.db. ASCII-only.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time

MEDIA_DIR = os.environ.get("HOM3_MEDIA_DIR", os.path.join("data", "media"))
DB = os.environ.get("HOM3_MEDIA_DB",
                    os.path.join("data", "media_index.db"))
SAFE = re.compile(r"[^A-Za-z0-9_.\-]")
KIND_EXT = {"audio": ".webm", "video": ".webm", "screen": ".webm"}
MAX_BLOB = 64 * 1024 * 1024


def _now() -> int:
    return int(time.time())


def _dir():
    return os.environ.get("HOM3_MEDIA_DIR", MEDIA_DIR)


def _dbpath():
    return os.environ.get("HOM3_MEDIA_DB", DB)


def _db():
    path = _dbpath()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE IF NOT EXISTS media_prov("
        " name TEXT PRIMARY KEY, sha TEXT, kind TEXT, ts INTEGER,"
        " bytes INTEGER)")
    db.commit()
    return db


def _sha_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def library() -> list:
    d = _dir()
    os.makedirs(d, exist_ok=True)
    db = _db()
    prov = {r[0]: (r[1], r[2]) for r in db.execute(
        "SELECT name, sha, kind FROM media_prov").fetchall()}
    db.close()
    out = []
    for name in sorted(os.listdir(d)):
        full = os.path.join(d, name)
        if not os.path.isfile(full):
            continue
        rec = {"name": name, "bytes": os.path.getsize(full),
               "verified": False, "kind": ""}
        if name in prov:
            sha, kind = prov[name]
            rec["kind"] = kind
            rec["verified"] = (_sha_file(full) == sha)
        out.append(rec)
    return out


def save_blob(kind, body) -> dict:
    kind = (kind or "video").lower()
    if kind not in KIND_EXT:
        kind = "video"
    if not body:
        raise ValueError("empty body")
    if len(body) > MAX_BLOB:
        raise ValueError("too large")
    d = _dir()
    os.makedirs(d, exist_ok=True)
    ts = _now()
    sha = hashlib.sha256(body).hexdigest()
    name = SAFE.sub("_", "%s_%d_%s%s" % (kind, ts, sha[:8], KIND_EXT[kind]))
    with open(os.path.join(d, name), "wb") as f:
        f.write(body)
    db = _db()
    db.execute("INSERT OR REPLACE INTO media_prov VALUES(?,?,?,?,?)",
               (name, sha, kind, ts, len(body)))
    db.commit()
    db.close()
    return {"name": name, "sha": sha[:16], "kind": kind, "bytes": len(body)}


def blob_path(name):
    safe = SAFE.sub("_", name or "")
    full = os.path.join(_dir(), safe)
    return full if (safe and os.path.isfile(full)) else None
