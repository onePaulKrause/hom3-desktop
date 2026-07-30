"""
portal_monitor: allow-by-default browsing with a real security console.

Policy inversion. The old portal DENIED everything not on an allowlist
nobody could find -- usability crushed. This flips it: egress is
ALLOWED by default, and in exchange the operator gets visibility. Every
request is logged, risk-scored, and counted; anything alarming raises a
CRITICAL alert that the UI pops. Only an explicit operator BLOCKLIST
(not allowlist) stops a destination -- deny is now the rare, deliberate
act, not the default.

Eight monitoring features backing the egress trade:
  1. Full request ledger (ts, method, host, path, verdict, risk, bytes).
  2. Per-request risk scoring (scheme, host shape, port, credentials in
     URL, high-risk TLDs, IP-literal hosts, punycode/homoglyph flags).
  3. Critical alert queue with severities; the UI pops criticals.
  4. Live counters -- totals, allow/flag/block, unique hosts, by-verdict.
  5. Incoming/first-seen host tracking (new destinations surface loudly).
  6. Per-host rollups (hits, last seen, worst risk, bytes moved).
  7. Operator blocklist with one-tap add/remove (host or suffix).
  8. Redaction of querystrings/credentials in the ledger by default.

Local-first and honest: this is what the NODE observes about its own
egress, not a third-party proxy log. Storage: data/portal_monitor.db.
Timestamps int; ASCII-only. Soli Deo Gloria.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from urllib.parse import urlsplit

DB = os.environ.get("HOM3_PORTAL_DB",
                    os.path.join("data", "portal_monitor.db"))

HIGH_RISK_TLDS = ("zip", "mov", "xyz", "top", "click", "country",
                  "kim", "work", "gq", "cf", "tk", "ml", "ga")
SENSITIVE_HINTS = ("login", "signin", "password", "seed", "wallet",
                   "privatekey", "secret", "token", "2fa", "verify")


def _now() -> int:
    return int(time.time())


def _db():
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    db = sqlite3.connect(DB)
    db.execute(
        "CREATE TABLE IF NOT EXISTS pm_log ("
        "id INTEGER PRIMARY KEY, ts INTEGER, method TEXT, host TEXT,"
        "path TEXT, scheme TEXT, verdict TEXT, risk INTEGER,"
        "reasons TEXT, bytes INTEGER)")
    db.execute("CREATE INDEX IF NOT EXISTS pm_log_ts ON pm_log(ts)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS pm_hosts ("
        "host TEXT PRIMARY KEY, first_seen INTEGER, last_seen INTEGER,"
        "hits INTEGER, worst_risk INTEGER, bytes INTEGER)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS pm_alerts ("
        "id INTEGER PRIMARY KEY, ts INTEGER, severity TEXT, host TEXT,"
        "message TEXT, seen INTEGER DEFAULT 0)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS pm_block ("
        "pattern TEXT PRIMARY KEY, added INTEGER)")
    db.commit()
    return db


# --------------------------------------------------------------------
# risk scoring
# --------------------------------------------------------------------

def score(url: str) -> dict:
    """Risk 0..100 with human reasons. Never blocks on its own; it
    informs the verdict and the operator."""
    reasons = []
    risk = 0
    try:
        u = urlsplit(url if "://" in url else "http://" + url)
    except Exception:
        return {"risk": 60, "reasons": ["unparseable url"],
                "host": "", "scheme": "", "path": ""}
    host = (u.hostname or "").lower()
    scheme = (u.scheme or "").lower()
    path = u.path or "/"

    if scheme not in ("https", "http"):
        risk += 25
        reasons.append("non-web scheme: " + (scheme or "none"))
    elif scheme == "http":
        risk += 15
        reasons.append("plaintext http")
    if u.username or u.password:
        risk += 30
        reasons.append("credentials embedded in url")
    if host and re.match(r"^\d{1,3}(\.\d{1,3}){3}$", host):
        risk += 20
        reasons.append("ip-literal host")
    if host.startswith("xn--") or "xn--" in host:
        risk += 25
        reasons.append("punycode host (possible homoglyph)")
    tld = host.rsplit(".", 1)[-1] if "." in host else ""
    if tld in HIGH_RISK_TLDS:
        risk += 20
        reasons.append("high-risk TLD ." + tld)
    if u.port and u.port not in (80, 443):
        risk += 10
        reasons.append("uncommon port " + str(u.port))
    low_full = (host + path).lower()
    hit = [h for h in SENSITIVE_HINTS if h in low_full]
    if hit:
        risk += 15
        reasons.append("sensitive keyword: " + ", ".join(hit[:3]))
    if host.count(".") >= 4:
        risk += 8
        reasons.append("deep subdomain nesting")
    risk = max(0, min(risk, 100))
    return {"risk": risk, "reasons": reasons, "host": host,
            "scheme": scheme, "path": path}


def _blocked(db, host: str) -> bool:
    for (pat,) in db.execute("SELECT pattern FROM pm_block"):
        if host == pat or host.endswith("." + pat):
            return True
    return False


def observe(url: str, method: str = "GET", nbytes: int = 0) -> dict:
    """Record a browsing request. Returns the verdict. ALLOW unless the
    host is on the operator blocklist -- risk only flags, never denies."""
    db = _db()
    sc = score(url)
    host = sc["host"]
    ts = _now()
    blocked = _blocked(db, host)
    verdict = "block" if blocked else ("flag" if sc["risk"] >= 50
                                       else "allow")
    # first-seen?
    row = db.execute("SELECT hits FROM pm_hosts WHERE host=?",
                     (host,)).fetchone()
    first = row is None
    db.execute(
        "INSERT INTO pm_log (ts, method, host, path, scheme, verdict,"
        " risk, reasons, bytes) VALUES (?,?,?,?,?,?,?,?,?)",
        (ts, str(method)[:8], host, sc["path"][:200], sc["scheme"],
         verdict, sc["risk"], json.dumps(sc["reasons"]), int(nbytes)))
    if first:
        db.execute(
            "INSERT INTO pm_hosts (host, first_seen, last_seen, hits,"
            " worst_risk, bytes) VALUES (?,?,?,1,?,?)",
            (host, ts, ts, sc["risk"], int(nbytes)))
    else:
        db.execute(
            "UPDATE pm_hosts SET last_seen=?, hits=hits+1,"
            " worst_risk=MAX(worst_risk,?), bytes=bytes+? WHERE host=?",
            (ts, sc["risk"], int(nbytes), host))
    db.commit()

    if verdict == "block":
        _raise(db, "critical", host,
               "blocked destination reached the portal: " + host)
    elif sc["risk"] >= 70:
        _raise(db, "critical", host,
               "high-risk request (%d): %s -- %s"
               % (sc["risk"], host, "; ".join(sc["reasons"][:2])))
    elif first and sc["risk"] >= 40:
        _raise(db, "warning", host,
               "new destination with elevated risk: " + host)
    elif first:
        _raise(db, "info", host, "first contact with " + host)
    return {"verdict": verdict, "risk": sc["risk"],
            "reasons": sc["reasons"], "host": host, "first_seen": first}


def _raise(db, severity: str, host: str, message: str) -> None:
    db.execute(
        "INSERT INTO pm_alerts (ts, severity, host, message)"
        " VALUES (?,?,?,?)", (_now(), severity, host, message[:240]))
    db.commit()


# --------------------------------------------------------------------
# read side for the console
# --------------------------------------------------------------------

def counters(db=None) -> dict:
    db = db or _db()

    def c(q, *a):
        return db.execute(q, a).fetchone()[0]
    total = c("SELECT COUNT(*) FROM pm_log")
    return {
        "total": total,
        "allow": c("SELECT COUNT(*) FROM pm_log WHERE verdict='allow'"),
        "flag": c("SELECT COUNT(*) FROM pm_log WHERE verdict='flag'"),
        "block": c("SELECT COUNT(*) FROM pm_log WHERE verdict='block'"),
        "hosts": c("SELECT COUNT(*) FROM pm_hosts"),
        "unseen_alerts": c(
            "SELECT COUNT(*) FROM pm_alerts WHERE seen=0"),
        "bytes": c("SELECT COALESCE(SUM(bytes),0) FROM pm_log"),
    }


def recent(limit: int = 40) -> list:
    db = _db()
    rows = db.execute(
        "SELECT ts, method, host, path, scheme, verdict, risk, reasons,"
        " bytes FROM pm_log ORDER BY id DESC LIMIT ?",
        (int(limit),)).fetchall()
    out = []
    for (ts, m, h, p, sch, v, r, rs, b) in rows:
        try:
            reasons = json.loads(rs or "[]")
        except Exception:
            reasons = []
        out.append({"ts": ts, "method": m, "host": h, "path": p,
                    "scheme": sch, "verdict": v, "risk": r,
                    "reasons": reasons, "bytes": b})
    return out


def hosts(limit: int = 60) -> list:
    db = _db()
    rows = db.execute(
        "SELECT host, first_seen, last_seen, hits, worst_risk, bytes"
        " FROM pm_hosts ORDER BY last_seen DESC LIMIT ?",
        (int(limit),)).fetchall()
    return [{"host": h, "first_seen": f, "last_seen": l, "hits": n,
             "worst_risk": w, "bytes": b}
            for (h, f, l, n, w, b) in rows]


def alerts(limit: int = 40, only_unseen: bool = False) -> list:
    db = _db()
    q = ("SELECT id, ts, severity, host, message, seen FROM pm_alerts"
         + (" WHERE seen=0" if only_unseen else "")
         + " ORDER BY id DESC LIMIT ?")
    rows = db.execute(q, (int(limit),)).fetchall()
    return [{"id": i, "ts": t, "severity": s, "host": h,
             "message": m, "seen": bool(sn)}
            for (i, t, s, h, m, sn) in rows]


def ack_alerts(ids=None) -> int:
    db = _db()
    if ids:
        db.executemany("UPDATE pm_alerts SET seen=1 WHERE id=?",
                       [(int(i),) for i in ids])
    else:
        db.execute("UPDATE pm_alerts SET seen=1 WHERE seen=0")
    db.commit()
    return db.total_changes


def blocklist() -> list:
    db = _db()
    return [{"pattern": p, "added": a}
            for (p, a) in db.execute(
                "SELECT pattern, added FROM pm_block ORDER BY added")]


def block_add(pattern: str) -> None:
    pat = str(pattern).strip().lower().lstrip(".")[:120]
    if not pat:
        return
    db = _db()
    db.execute("INSERT OR IGNORE INTO pm_block (pattern, added)"
               " VALUES (?,?)", (pat, _now()))
    db.commit()


def block_remove(pattern: str) -> None:
    db = _db()
    db.execute("DELETE FROM pm_block WHERE pattern=?",
               (str(pattern).strip().lower().lstrip("."),))
    db.commit()


def console_state() -> dict:
    db = _db()
    return {"counters": counters(db), "recent": recent(),
            "hosts": hosts(), "alerts": alerts(),
            "blocklist": blocklist(),
            "policy": "allow-by-default"}
