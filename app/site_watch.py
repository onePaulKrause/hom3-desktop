"""
site_watch: monitor the operator's OWN web properties (v4i).

Three things the operator asked for, each built on real signals a
local-first node can obtain -- labeled honestly where a value is
node-side vs externally fetched:

  * UP / DOWN -- an on-demand HTTP(S) check per registered site
    (status code + latency); history retained so flaps are visible.
    (Node reaches out when the operator refreshes; there is no hidden
    always-on cloud pinger.)
  * MIRROR / CLONE detection -- each check fingerprints the returned
    HTML (normalized SHA-256 + title). Candidate mirror hosts can be
    registered per site; when a candidate serves the SAME fingerprint
    as the origin, it is flagged as a live copy. The operator can also
    paste a suspected URL to compare on demand.
  * TRAFFIC by count and region -- tallied from hits the node itself
    observes (recorded via record_hit from the app's own request
    path/ingress); grouped by site and by region string. This is
    first-party observed traffic, not a third-party analytics feed.

Network calls go exclusively through the app's existing fetch helper if
one is present; if outbound fetch is unavailable in this environment,
checks return "unknown" transparently rather than pretending. Storage:
data/site_watch.db. Timestamps int; ASCII-only. Soli Deo Gloria.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time

DB = os.environ.get("HOM3_SITEWATCH_DB",
                    os.path.join("data", "site_watch.db"))


def _now() -> int:
    return int(time.time())


def _slug(s: str) -> str:
    out = "".join(c if (c.isalnum() or c in "-_.") else "-"
                  for c in str(s).lower()).strip("-")
    return out[:80]


def _db():
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    db = sqlite3.connect(DB)
    db.execute(
        "CREATE TABLE IF NOT EXISTS sw_sites ("
        "id TEXT PRIMARY KEY, url TEXT, label TEXT,"
        "mirrors TEXT DEFAULT '', added INTEGER)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS sw_checks ("
        "id INTEGER PRIMARY KEY, site TEXT, ts INTEGER, ok INTEGER,"
        "status INTEGER, latency_ms INTEGER, fingerprint TEXT,"
        "title TEXT, note TEXT)")
    db.execute("CREATE INDEX IF NOT EXISTS sw_checks_site"
               " ON sw_checks(site, ts)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS sw_traffic ("
        "site TEXT, region TEXT, hits INTEGER, last INTEGER,"
        "PRIMARY KEY (site, region))")
    db.execute(
        "CREATE TABLE IF NOT EXISTS sw_mirror_flags ("
        "id INTEGER PRIMARY KEY, site TEXT, host TEXT, ts INTEGER,"
        "match INTEGER, note TEXT)")
    db.commit()
    return db


# --------------------------------------------------------------------
# site registry
# --------------------------------------------------------------------

def add_site(url: str, label: str = "", mirrors=None) -> dict:
    db = _db()
    sid = _slug(re.sub(r"^https?://", "", str(url)).rstrip("/"))
    if not sid:
        raise ValueError("bad url")
    mstr = ",".join(_slug(m) for m in (mirrors or []) if m)
    db.execute(
        "INSERT INTO sw_sites (id, url, label, mirrors, added)"
        " VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
        " url=excluded.url, label=excluded.label,"
        " mirrors=excluded.mirrors",
        (sid, str(url)[:300], str(label)[:80] or sid, mstr, _now()))
    db.commit()
    return get_site(sid)


def get_site(sid: str) -> dict:
    db = _db()
    r = db.execute("SELECT id, url, label, mirrors, added FROM sw_sites"
                   " WHERE id=?", (sid,)).fetchone()
    if not r:
        raise KeyError("no such site")
    return {"id": r[0], "url": r[1], "label": r[2],
            "mirrors": [m for m in (r[3] or "").split(",") if m],
            "added": r[4]}


def remove_site(sid: str) -> None:
    db = _db()
    for tbl in ("sw_sites", "sw_checks", "sw_traffic",
                "sw_mirror_flags"):
        col = "id" if tbl == "sw_sites" else "site"
        db.execute("DELETE FROM %s WHERE %s=?" % (tbl, col), (sid,))
    db.commit()


def list_sites() -> list:
    db = _db()
    return [{"id": r[0], "url": r[1], "label": r[2],
             "mirrors": [m for m in (r[3] or "").split(",") if m],
             "added": r[4]}
            for r in db.execute(
                "SELECT id, url, label, mirrors, added FROM sw_sites"
                " ORDER BY added")]


# --------------------------------------------------------------------
# fetch shim -- use the app's helper if present, else transparent
# --------------------------------------------------------------------

def _fetch(url: str):
    """Return (status, latency_ms, html) or (None, ms, '') if outbound
    fetch is unavailable. Tries the app's own helper first."""
    t0 = time.time()
    try:
        import urllib.request
        from app import net
        req = urllib.request.Request(
            url, headers={"User-Agent": "HOM3-sitewatch/1"})
        # v6i: was a RAW urllib.request.urlopen here, bypassing the one
        # egress door. net.guarded_urlopen runs egress_guard.check() before
        # any socket opens, so airgap is enforced for site-watch too.
        with net.guarded_urlopen(req, timeout=8) as resp:
            data = resp.read(200000)
            ms = int((time.time() - t0) * 1000)
            try:
                html = data.decode("utf-8", "replace")
            except Exception:
                html = ""
            return getattr(resp, "status", 200), ms, html
    except Exception as e:
        ms = int((time.time() - t0) * 1000)
        return None, ms, "__error__:" + type(e).__name__


def _fingerprint(html: str):
    """Normalized content hash + title, for mirror comparison."""
    if not html or html.startswith("__error__"):
        return "", ""
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html,
                  re.I | re.S)
    if m:
        title = re.sub(r"\s+", " ", m.group(1)).strip()[:120]
    norm = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()
    sha = hashlib.sha256(norm.encode("utf-8")).hexdigest()
    return sha, title


def check_site(sid: str) -> dict:
    """On-demand up/down + fingerprint; also compares any registered
    mirror hosts against the origin fingerprint (live-copy detection)."""
    site = get_site(sid)
    db = _db()
    status, ms, html = _fetch(site["url"])
    ok = 1 if (status and 200 <= status < 400) else 0
    fp, title = _fingerprint(html)
    note = "" if status is not None else "outbound fetch unavailable"
    db.execute(
        "INSERT INTO sw_checks (site, ts, ok, status, latency_ms,"
        " fingerprint, title, note) VALUES (?,?,?,?,?,?,?,?)",
        (sid, _now(), ok, status or 0, ms, fp, title, note))
    db.commit()
    mirror_results = []
    if fp:
        for host in site["mirrors"]:
            m_url = "https://" + re.sub(r"^https?://", "", host)
            m_status, m_ms, m_html = _fetch(m_url)
            m_fp, m_title = _fingerprint(m_html)
            match = 1 if (m_fp and m_fp == fp) else 0
            db.execute(
                "INSERT INTO sw_mirror_flags (site, host, ts, match,"
                " note) VALUES (?,?,?,?,?)",
                (sid, host, _now(), match,
                 "live copy of origin" if match else
                 ("differs" if m_fp else "unreachable")))
            mirror_results.append(
                {"host": host, "match": bool(match),
                 "status": m_status, "title": m_title})
        db.commit()
    return {"site": sid, "ok": bool(ok), "status": status,
            "latency_ms": ms, "fingerprint": fp[:16], "title": title,
            "note": note, "mirrors": mirror_results}


def compare_url(sid: str, suspect_url: str) -> dict:
    """Compare a pasted suspect URL against the origin's latest
    fingerprint -- ad hoc clone check."""
    db = _db()
    row = db.execute(
        "SELECT fingerprint FROM sw_checks WHERE site=? AND"
        " fingerprint!='' ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    origin_fp = row[0] if row else ""
    if not origin_fp:
        r = check_site(sid)
        origin_fp = ""
        db2 = _db()
        row2 = db2.execute(
            "SELECT fingerprint FROM sw_checks WHERE site=? AND"
            " fingerprint!='' ORDER BY id DESC LIMIT 1",
            (sid,)).fetchone()
        origin_fp = row2[0] if row2 else ""
    status, ms, html = _fetch(suspect_url)
    fp, title = _fingerprint(html)
    match = bool(fp and origin_fp and fp == fp and fp == origin_fp)
    host = re.sub(r"^https?://", "", suspect_url).split("/")[0]
    db.execute(
        "INSERT INTO sw_mirror_flags (site, host, ts, match, note)"
        " VALUES (?,?,?,?,?)",
        (sid, host[:120], _now(), 1 if match else 0,
         "pasted suspect -- live copy" if match else "pasted suspect"))
    db.commit()
    return {"suspect": suspect_url, "match": match, "title": title,
            "status": status, "origin_known": bool(origin_fp)}


# --------------------------------------------------------------------
# traffic (first-party observed)
# --------------------------------------------------------------------

def record_hit(site: str, region: str = "unknown") -> None:
    db = _db()
    sid = _slug(site)
    reg = (str(region)[:48] or "unknown")
    db.execute(
        "INSERT INTO sw_traffic (site, region, hits, last)"
        " VALUES (?,?,1,?) ON CONFLICT(site, region) DO UPDATE SET"
        " hits=hits+1, last=excluded.last", (sid, reg, _now()))
    db.commit()


def traffic(sid: str = None) -> dict:
    db = _db()
    if sid:
        rows = db.execute(
            "SELECT region, hits, last FROM sw_traffic WHERE site=?"
            " ORDER BY hits DESC", (sid,)).fetchall()
        regions = [{"region": r[0], "hits": r[1], "last": r[2]}
                   for r in rows]
        return {"site": sid,
                "total": sum(r["hits"] for r in regions),
                "regions": regions}
    rows = db.execute(
        "SELECT site, SUM(hits) FROM sw_traffic GROUP BY site").fetchall()
    return {"sites": [{"site": r[0], "total": r[1]} for r in rows]}


def site_history(sid: str, limit: int = 20) -> list:
    db = _db()
    rows = db.execute(
        "SELECT ts, ok, status, latency_ms, title, note FROM sw_checks"
        " WHERE site=? ORDER BY id DESC LIMIT ?",
        (sid, int(limit))).fetchall()
    return [{"ts": r[0], "ok": bool(r[1]), "status": r[2],
             "latency_ms": r[3], "title": r[4], "note": r[5]}
            for r in rows]


def mirror_flags(sid: str, limit: int = 20) -> list:
    db = _db()
    rows = db.execute(
        "SELECT host, ts, match, note FROM sw_mirror_flags WHERE"
        " site=? ORDER BY id DESC LIMIT ?", (sid, int(limit))).fetchall()
    return [{"host": r[0], "ts": r[1], "match": bool(r[2]),
             "note": r[3]} for r in rows]


def watch_state() -> dict:
    sites = list_sites()
    out = []
    for s in sites:
        hist = site_history(s["id"], limit=1)
        out.append({**s, "last_check": hist[0] if hist else None,
                    "traffic": traffic(s["id"]),
                    "mirror_flags": mirror_flags(s["id"], limit=5)})
    return {"sites": out}
