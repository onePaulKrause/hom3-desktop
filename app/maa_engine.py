"""
maa_engine: HOM3 Master-at-Arms -- sovereign application-security
suite. Eight tools that run ON THE BOX, airgap-capable, zero telemetry.

The cloud AppSec suites require shipping your source (and often your
secrets) into their cloud to be told you are secure. MAA never lets code
leave the box, and every run is a hash-chained receipt you can verify.

Tools:
  hashwatch    per-file SHA-256, baseline + drift diff.
  secretsweep  regex + entropy secret detection; fingerprints only.
  sbomforge    SBOM from requirements/package-lock/Cargo.lock.
  vendorlock   unpinned-dependency + risky-install heuristics.
  sealci       build attestation: one tree-root hash over the source.
  configsentry local posture: world-writable, .env exposure.
  licenseledger SPDX scan + the two-track AGPL rule (house invariant).
  staticsweep  dangerous-call SAST + house-gate lint (ASCII, shell=True).

Findings are one canonical record each (integers only):
  {"v":1,"ts":..,"tool":"..","sev":0|1|2,"code":"..","path":"..",
   "line":N,"detail":".."}
sev 0=INFO 1=WARN 2=CRIT. Runs persist to data/maa.db (hash-chained).
Default scan root is the HOM3 tree itself (self-audit). ASCII-only.
Soli Deo Gloria.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time

DB = os.environ.get("HOM3_MAA_DB", os.path.join("data", "maa.db"))
GENESIS = "0" * 64
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "data",
             ".hashwatch", "_vendor"}
TEXT_EXT = {".py", ".js", ".ts", ".html", ".css", ".json", ".txt",
            ".md", ".toml", ".cfg", ".ini", ".sh", ".ps1", ".yml",
            ".yaml", ".rs"}
MAX_BYTES = 2 * 1024 * 1024
# The scanner never scans its own signature file: matching our own rule
# strings is meaningless noise, standard for any SAST/secret tool.
SELF = {"maa_engine.py"}

SECRET_PATTERNS = (
    ("AWS_AKID", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("GITHUB_PAT", re.compile(r"ghp_[A-Za-z0-9]{36}")),
    ("SLACK_TOKEN", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("PRIVATE_KEY", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |)"
                               r"PRIVATE KEY-----")),
    ("GENERIC_SECRET", re.compile(
        r"(?i)(?:api[_-]?key|secret|passwd|password|token)\s*[:=]\s*"
        r"['\"][A-Za-z0-9_\-/+]{16,}['\"]")),
)
DANGER = (
    ("EVAL", re.compile(r"\beval\s*\("), 2),
    ("EXEC", re.compile(r"\bexec\s*\("), 2),
    ("PICKLE_LOAD", re.compile(r"pickle\.loads?\s*\("), 2),
    ("SHELL_TRUE", re.compile(r"shell\s*=\s*True"), 2),
    ("SQL_CONCAT", re.compile(
        r"(?i)(?:select|insert|update|delete)\b.*\"\s*\+"), 1),
    ("WEAK_HASH", re.compile(r"hashlib\.(md5|sha1)\s*\("), 1),
    ("IP_LITERAL", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), 1),
)
IP_ALLOW = re.compile(r"\b(?:0\.0\.0\.0|127\.0\.0\.1|255\.255"
                      r"\.255\.255|1\.2\.3\.4)\b")


def _now() -> int:
    return int(time.time())


def _canon(o) -> str:
    return json.dumps(o, sort_keys=True, separators=(",", ":"))


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _db():
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    db = sqlite3.connect(DB)
    db.executescript(
        "CREATE TABLE IF NOT EXISTS maa_ledger("
        " seq INTEGER PRIMARY KEY, line TEXT NOT NULL);"
        "CREATE TABLE IF NOT EXISTS maa_baseline("
        " k TEXT PRIMARY KEY, v TEXT, ts INTEGER);")
    db.commit()
    return db


def _chain(db, rec):
    if not db.in_transaction:               # nothing else adds a line in between
        db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        "SELECT line FROM maa_ledger ORDER BY seq DESC LIMIT 1").fetchone()
    rec["prev"] = _sha_bytes(row[0].encode("ascii")) if row else GENESIS
    db.execute("INSERT INTO maa_ledger(line) VALUES(?)", (_canon(rec),))
    db.commit()


def _iter_files(root):
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d not in SKIP_DIRS)
        for name in sorted(fn):
            full = os.path.join(dp, name)
            if os.path.islink(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield full, rel


def _read_text(full):
    try:
        if os.path.getsize(full) > MAX_BYTES:
            return None
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _finding(tool, sev, code, path, line, detail):
    return {"v": 1, "ts": _now(), "tool": tool, "sev": int(sev),
            "code": code, "path": path, "line": int(line),
            "detail": detail}


def _entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = {}
    for c in s:
        counts[c] = counts.get(c, 0) + 1
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


# ---- tools ----

def tool_hashwatch(root):
    db = _db()
    cur = {}
    for full, rel in _iter_files(root):
        try:
            with open(full, "rb") as f:
                cur[rel] = _sha_bytes(f.read())
        except OSError:
            continue
    row = db.execute(
        "SELECT v FROM maa_baseline WHERE k='hashwatch'").fetchone()
    findings = []
    if row:
        old = json.loads(row[0])
        added = sorted(set(cur) - set(old))
        removed = sorted(set(old) - set(cur))
        modified = sorted(p for p in cur if p in old and cur[p] != old[p])
        for p in modified:
            findings.append(_finding("hashwatch", 1, "MODIFIED", p, 0,
                                      "hash changed since baseline"))
        for p in added:
            findings.append(_finding("hashwatch", 0, "ADDED", p, 0, "new"))
        for p in removed:
            findings.append(_finding("hashwatch", 1, "REMOVED", p, 0,
                                      "gone since baseline"))
    else:
        findings.append(_finding("hashwatch", 0, "BASELINE", "", 0,
                                 "%d files baselined" % len(cur)))
    db.execute("INSERT OR REPLACE INTO maa_baseline VALUES"
               "('hashwatch',?,?)", (_canon(cur), _now()))
    db.commit()
    db.close()
    return findings


def accept_hashwatch(root):
    db = _db()
    cur = {}
    for full, rel in _iter_files(root):
        try:
            with open(full, "rb") as f:
                cur[rel] = _sha_bytes(f.read())
        except OSError:
            continue
    db.execute("INSERT OR REPLACE INTO maa_baseline VALUES"
               "('hashwatch',?,?)", (_canon(cur), _now()))
    db.commit()
    db.close()
    return {"accepted": len(cur)}


def tool_secretsweep(root):
    findings = []
    for full, rel in _iter_files(root):
        if os.path.basename(rel) in SELF:
            continue
        ext = os.path.splitext(rel)[1].lower()
        if ext and ext not in TEXT_EXT:
            continue
        text = _read_text(full)
        if text is None:
            continue
        for i, ln in enumerate(text.splitlines(), 1):
            for code, pat in SECRET_PATTERNS:
                m = pat.search(ln)
                if m:
                    fp = _sha_bytes(m.group(0).encode("utf-8"))[:16]
                    findings.append(_finding(
                        "secretsweep", 2, code, rel, i, "fp=" + fp))
            for tok in re.findall(r"['\"][A-Za-z0-9_\-/+]{24,}['\"]", ln):
                body = tok[1:-1]
                if _entropy(body) >= 4.3 and not body.isalpha():
                    fp = _sha_bytes(body.encode("utf-8"))[:16]
                    findings.append(_finding(
                        "secretsweep", 1, "HIGH_ENTROPY", rel, i,
                        "entropy fp=" + fp))
    if not findings:
        findings.append(_finding("secretsweep", 0, "CLEAN", "", 0,
                                 "no secrets detected"))
    return findings


def _parse_requirements(text):
    comps = []
    for ln in text.splitlines():
        ln = ln.split("#", 1)[0].strip()
        if not ln or ln.startswith("-"):
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)\s*(==|>=|<=|~=|>|<)?\s*"
                     r"([A-Za-z0-9_.\-]*)", ln)
        if m:
            comps.append((m.group(1), m.group(2) or "", m.group(3) or ""))
    return comps


def tool_sbomforge(root):
    findings = []
    comps = []
    req = os.path.join(root, "requirements.txt")
    if os.path.isfile(req):
        text = _read_text(req) or ""
        for name, op, ver in _parse_requirements(text):
            comps.append({"eco": "pypi", "name": name, "ver": ver})
    lock = os.path.join(root, "package-lock.json")
    if os.path.isfile(lock):
        try:
            data = json.loads(_read_text(lock) or "{}")
            pkgs = data.get("packages", data.get("dependencies", {}))
            for key, meta in list(pkgs.items())[:2000]:
                nm = key.split("node_modules/")[-1] or key
                if nm:
                    ver = meta.get("version", "") if isinstance(
                        meta, dict) else ""
                    comps.append({"eco": "npm", "name": nm, "ver": ver})
        except ValueError:
            findings.append(_finding("sbomforge", 1, "PARSE_FAIL",
                                     "package-lock.json", 0, "bad json"))
    cargo = os.path.join(root, "Cargo.lock")
    if os.path.isfile(cargo):
        text = _read_text(cargo) or ""
        for m in re.finditer(r'name\s*=\s*"([^"]+)"\s*\n'
                             r'version\s*=\s*"([^"]+)"', text):
            comps.append({"eco": "cargo", "name": m.group(1),
                          "ver": m.group(2)})
    db = _db()
    db.execute("INSERT OR REPLACE INTO maa_baseline VALUES"
               "('sbom',?,?)", (_canon(comps), _now()))
    db.commit()
    db.close()
    findings.insert(0, _finding("sbomforge", 0, "SBOM", "", 0,
                                "%d components" % len(comps)))
    return findings, comps


def tool_vendorlock(root):
    findings = []
    req = os.path.join(root, "requirements.txt")
    if os.path.isfile(req):
        text = _read_text(req) or ""
        for name, op, ver in _parse_requirements(text):
            if op != "==" or not ver:
                findings.append(_finding(
                    "vendorlock", 1, "UNPINNED", "requirements.txt", 0,
                    "%s not pinned to exact version" % name))
    for full, rel in _iter_files(root):
        if os.path.basename(rel) == "setup.py":
            text = _read_text(full) or ""
            if re.search(r"(urllib|requests|socket|subprocess)", text):
                findings.append(_finding(
                    "vendorlock", 2, "INSTALL_NETWORK", rel, 0,
                    "network/subprocess call in install script"))
    if not findings:
        findings.append(_finding("vendorlock", 0, "CLEAN", "", 0,
                                 "all deps pinned; no risky installers"))
    return findings


def tool_sealci(root):
    leaves = []
    for full, rel in _iter_files(root):
        try:
            with open(full, "rb") as f:
                leaves.append(_sha_bytes(
                    (rel + ":" + _sha_bytes(f.read())).encode("utf-8")))
        except OSError:
            continue
    leaves.sort()
    if not leaves:
        root_hash = _sha_bytes(b"empty")
    else:
        cur = leaves
        while len(cur) > 1:
            nxt = []
            for i in range(0, len(cur), 2):
                a = cur[i]
                b = cur[i + 1] if i + 1 < len(cur) else cur[i]
                nxt.append(_sha_bytes((a + b).encode("ascii")))
            cur = nxt
        root_hash = cur[0]
    db = _db()
    prev = db.execute(
        "SELECT v FROM maa_baseline WHERE k='sealci'").fetchone()
    reproduced = bool(prev) and prev[0] == root_hash
    db.execute("INSERT OR REPLACE INTO maa_baseline VALUES"
               "('sealci',?,?)", (root_hash, _now()))
    _chain(db, {"v": 1, "op": "seal", "ts": _now(),
                "root": root_hash, "files": len(leaves)})
    db.commit()
    db.close()
    sev = 0 if (not prev or reproduced) else 1
    detail = ("attestation root=%s (%s)" %
              (root_hash[:16],
               "reproduced" if reproduced else
               ("first seal" if not prev else "CHANGED vs last seal")))
    return [_finding("sealci", sev, "ATTEST", "", 0, detail)], root_hash


def tool_configsentry(root):
    findings = []
    for full, rel in _iter_files(root):
        try:
            mode = os.stat(full).st_mode
        except OSError:
            continue
        if mode & 0o002:
            findings.append(_finding("configsentry", 2, "WORLD_WRITABLE",
                                     rel, 0, "others can write"))
        base = os.path.basename(rel).lower()
        if base == ".env" or base.endswith(".env"):
            findings.append(_finding("configsentry", 1, "ENV_IN_TREE",
                                     rel, 0, "secret file inside tree"))
        if base.endswith((".pem", ".key")) and "static" in rel.lower():
            findings.append(_finding("configsentry", 2, "KEY_IN_STATIC",
                                     rel, 0, "private key under web root"))
    if not findings:
        findings.append(_finding("configsentry", 0, "CLEAN", "", 0,
                                 "no posture issues found"))
    return findings


def tool_licenseledger(root):
    findings = []
    seen_agpl = []
    for full, rel in _iter_files(root):
        if os.path.basename(rel) in SELF:
            continue
        ext = os.path.splitext(rel)[1].lower()
        if ext and ext not in TEXT_EXT:
            continue
        text = _read_text(full)
        if text is None:
            continue
        head = "\n".join(text.splitlines()[:40])
        m = re.search(r"SPDX-License-Identifier:\s*([A-Za-z0-9.\-+ ]+)",
                      head)
        if m:
            findings.append(_finding("licenseledger", 0, "SPDX", rel, 0,
                                     m.group(1).strip()))
        if re.search(r"AGPL|Affero General Public License", head):
            seen_agpl.append(rel)
    for rel in seen_agpl:
        findings.append(_finding(
            "licenseledger", 2, "AGPL_IN_TREE", rel, 0,
            "two-track rule: AGPL-marked source inside HOM3 tree"))
    if not findings:
        findings.append(_finding("licenseledger", 0, "NONE", "", 0,
                                 "no SPDX headers found"))
    return findings


def tool_staticsweep(root):
    findings = []
    for full, rel in _iter_files(root):
        if os.path.basename(rel) in SELF:
            continue
        ext = os.path.splitext(rel)[1].lower()
        text = _read_text(full)
        if text is None:
            continue
        lines = text.splitlines()
        if ext == ".py":
            for i, ln in enumerate(lines, 1):
                for ch in ln:
                    if ord(ch) > 127:
                        findings.append(_finding(
                            "staticsweep", 1, "NON_ASCII", rel, i,
                            "house gate: non-ASCII byte in source"))
                        break
        if ext and ext not in TEXT_EXT:
            continue
        for i, ln in enumerate(lines, 1):
            for code, pat, sev in DANGER:
                if pat.search(ln):
                    if code == "IP_LITERAL" and IP_ALLOW.search(ln):
                        continue
                    findings.append(_finding(
                        "staticsweep", sev, code, rel, i,
                        "pattern match (pattern-grade, not dataflow)"))
    if not findings:
        findings.append(_finding("staticsweep", 0, "CLEAN", "", 0,
                                 "no dangerous patterns or gate breaks"))
    return findings


TOOLS = ("hashwatch", "secretsweep", "sbomforge", "vendorlock",
         "sealci", "configsentry", "licenseledger", "staticsweep")


def run_tool(name, root="."):
    root = root or "."
    if not os.path.isdir(root):
        raise ValueError("scan root not a directory: " + root)
    if name == "hashwatch":
        f = tool_hashwatch(root)
    elif name == "secretsweep":
        f = tool_secretsweep(root)
    elif name == "sbomforge":
        f, _ = tool_sbomforge(root)
    elif name == "vendorlock":
        f = tool_vendorlock(root)
    elif name == "sealci":
        f, _ = tool_sealci(root)
    elif name == "configsentry":
        f = tool_configsentry(root)
    elif name == "licenseledger":
        f = tool_licenseledger(root)
    elif name == "staticsweep":
        f = tool_staticsweep(root)
    else:
        raise KeyError("unknown tool: " + name)
    crit = sum(1 for x in f if x["sev"] == 2)
    warn = sum(1 for x in f if x["sev"] == 1)
    db = _db()
    _chain(db, {"v": 1, "op": "run", "ts": _now(), "tool": name,
                "crit": crit, "warn": warn, "n": len(f)})
    db.close()
    return {"tool": name, "findings": f, "crit": crit, "warn": warn,
            "total": len(f)}


def run_all(root="."):
    results = []
    tcrit = twarn = 0
    for name in TOOLS:
        try:
            r = run_tool(name, root)
        except Exception as e:
            r = {"tool": name, "findings": [
                _finding(name, 1, "TOOL_ERROR", "", 0, repr(e)[:120])],
                "crit": 0, "warn": 1, "total": 1}
        tcrit += r["crit"]
        twarn += r["warn"]
        results.append(r)
    return {"results": results, "crit": tcrit, "warn": twarn,
            "tools": len(TOOLS)}


def verify() -> dict:
    db = _db()
    prev = GENESIS
    n = 0
    ok = True
    bad = 0
    for (line,) in db.execute("SELECT line FROM maa_ledger ORDER BY seq"):
        n += 1
        try:
            rec = json.loads(line)
        except ValueError:
            ok, bad = False, n
            break
        if rec.get("prev") != prev:
            ok, bad = False, n
            break
        prev = _sha_bytes(line.encode("ascii"))
    db.close()
    return {"ok": ok, "records": n, "head": prev[:16], "bad_record": bad}


def recent_runs(limit=25) -> list:
    db = _db()
    rows = db.execute(
        "SELECT line FROM maa_ledger ORDER BY seq DESC LIMIT ?",
        (int(limit),)).fetchall()
    db.close()
    out = []
    for (line,) in rows:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out
