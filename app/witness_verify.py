"""Check a logbook against an outside witness's log.

The logbook check alone (logbook.verify_chain) proves each entry is signed
and linked to the one before. It cannot catch the key holder: with the PIN,
an entry can be changed and every entry after it signed again, and the
chain checks clean. The outside witness was sent each entry's head
(app/head_witness.py) when it was made. This compares the two:

  rewritten   the logbook's entry at a witnessed place has another hash;
              the first one is named
  missing     the witness has heads past the logbook's end (deleted)
  fork        two different heads for one place in a chain, or heads that
              do not link (both hashes shown)
  spoofed     lines whose signature does not match, or another device's
              heads: listed, never trusted
  hole        entries the witness has heads before and after, but not
              theirs: lines removed from its log (heads go in order)
  not witnessed   entries with no head in this witness's log, as ranges,
              with the reason HOM3 knows (made before HOM3 kept heads,
              still waiting, or the witness was down); not tampering
  late        heads the collector received long after the time they say
              they were made (an outage, or a backdated entry)
  seals for a signer that signs with ML-DSA-87 too: which of
              the witness's head lines are under a post-quantum seal that
              checks (app/head_witness.py: the seal's signature under the
              key in the signer's key entry, and its digest over the very
              lines in this log). A seal that does not check, or whose
              digest is not the digest of the lines here, is a problem.
              Where two lines claim one place, the one a seal covers is
              named: the other was not made with the device's second
              key. Lines under no seal are listed, with the reason where
              HOM3 knows it (an older line, or after the newest seal in
              this log); they rest on Ed25519 alone.

It reads a copy of logbook.db (opened read-only) and the witness's files:
scripts/witness_collector.py's received.log, a folder witness's
hom3-heads.log, or any syslog file that holds HOM3's lines (a line counts
when it carries a head message; a collector's receive time is read when
the line starts with unix seconds, as witness_collector.py writes).
Duplicates are ignored and the order of lines does not matter.

What it cannot show: anything about an entry whose head has not reached
the witness, and whether an entry's content is true. ASCII-only.
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

LATE_S = 300
EARLY_S = 120
_RECV = re.compile(r"^(\d{9,11}(?:\.\d+)?) ")


class VerifyError(RuntimeError):
    pass


def open_copy(path: str) -> sqlite3.Connection:
    p = Path(path).resolve()
    if not p.is_file():
        raise VerifyError("logbook not found: %s" % p)
    conn = sqlite3.connect("file::memory:", uri=True)
    try:
        conn.execute("ATTACH DATABASE ? AS logbook", (p.as_uri() + "?mode=ro",))
        conn.execute("SELECT COUNT(*) FROM logbook.logbook_events").fetchone()
    except sqlite3.Error as exc:
        conn.close()
        raise VerifyError("cannot read %s (%s). Copy logbook.db with its -wal and -shm files, "
                          "or power HOM3 down first." % (p, exc))
    return conn


def _rows(conn: sqlite3.Connection, sql: str) -> list:
    try:
        return conn.execute(sql).fetchall()
    except sqlite3.Error:
        return []


def load_entries(conn: sqlite3.Connection) -> dict:
    """{signer: [entry, ...]} in chain order, each with seq and hash."""
    from app import logbook as lb
    cols = ("id", "ts", "kind", "payload_json", "signer", "prev_hash", "signature",
            "client_event_id", "timestamp_unix_seconds")
    out: dict = {}
    for r in conn.execute("SELECT %s FROM logbook.logbook_events ORDER BY id" % ", ".join(cols)):
        d = dict(zip(cols, r))
        out.setdefault(d["signer"], []).append(d)
    for lst in out.values():
        for i, d in enumerate(lst):
            d["seq"] = i + 1
            try:
                d["hash"] = lb._v1_prev_hash_for_event(lb._reconstruct_envelope_from_row(d))
            except Exception as exc:
                d["hash"] = "(cannot hash: %s)" % exc.__class__.__name__
    return out


def read_witness(paths: list, known: set) -> dict:
    from app import head_witness as hw
    recs, bad, foreign, other = [], [], [], 0
    seal_parts, seal_lines = [], 0
    for path in paths:
        name = os.path.basename(path)
        try:
            fh = open(path, "rb")
        except OSError as exc:
            raise VerifyError("cannot read %s (%s)" % (path, exc))
        with fh:
            for n, raw in enumerate(fh, 1):
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                msg = hw.head_from_line(line)
                where = "%s:%d" % (name, n)
                if msg is None:
                    smsg = hw.seal_from_line(line)      # A part of a post-quantum seal
                    if smsg is None:
                        other += 1
                        continue
                    seal_lines += 1
                    try:
                        part = hw.parse_seal_part(smsg)
                    except ValueError as exc:
                        bad.append({"where": where, "why": "seal line: %s" % exc})
                        continue
                    if known and part["signer"] not in known:
                        foreign.append({"where": where, "signer": part["signer"][:16], "seq": part["seq"]})
                        continue
                    seal_parts.append(part)
                    continue
                try:
                    head = hw.verify_message(msg)
                except ValueError as exc:
                    bad.append({"where": where, "why": str(exc)})
                    continue
                if known and head["signer"] not in known:
                    foreign.append({"where": where, "signer": head["signer"][:16], "seq": head["seq"]})
                    continue
                m = _RECV.match(line)
                recs.append({"head": head, "recv": float(m.group(1)) if m else None, "where": where})
    return {"recs": recs, "bad": bad, "foreign": foreign, "other_lines": other,
            "seal_parts": seal_parts, "seal_lines": seal_lines}


SEAL_STATES = 64                # how many ways through forked places a seal check follows before it gives up


def check_seals(parts: list, by_place: dict, pq_keys: dict) -> dict:
    """The post-quantum seals in a witness's log against its head
    lines. by_place is {(signer, seq): [records]} (every head line that
    passed its Ed25519 check; more than one record where lines disagree),
    pq_keys {signer: ML-DSA-87 public key, or None for a signer without
    one}. Returns what verify() reports: the seals that check, the
    places each covers (and, at a place with several lines, which one),
    and what is wrong."""
    from app import head_witness as hw
    seals, loose = hw.assemble_seals(parts)
    out = {"whole": len(seals), "loose_lines": loose, "checked": 0, "bad": [], "mismatch": [], "no_key": [],
           "uncheckable": [], "covered": {}, "from": {}}
    good: dict = {}
    for s in seals:
        pub = pq_keys.get(s["signer"])
        if pub is None:
            out["no_key"].append({"signer": s["signer"][:16], "seq": s["seq"]})
        elif not hw.verify_seal(s, pub):
            out["bad"].append({"signer": s["signer"][:16], "from": s["from"], "seq": s["seq"]})
        else:
            good.setdefault((s["signer"], s["from"]), []).append(s)
    for (signer, frm), lst in sorted(good.items()):
        lst.sort(key=lambda s: s["seq"])
        # every way through the places since the last seal that checked:
        # digest -> (the record chosen at the last place, the way before it)
        states = {hw.seal_start(signer, frm): None}
        at = frm - 1
        for s in lst:
            broken = None
            while at < s["seq"] and broken is None:
                at += 1
                cands = by_place.get((signer, at)) or []
                if not cands:
                    broken = "the head line for seq %d is not in this log" % at
                    break
                nxt = {}
                for digest, way in states.items():
                    for c in cands:
                        nxt.setdefault(hw.seal_step(digest, c["head"]), (c, way))
                if len(nxt) > SEAL_STATES:
                    broken = "too many disagreeing lines before seq %d to follow" % at
                    break
                states = nxt
            if broken is not None:
                out["uncheckable"].append({"signer": signer[:16], "from": frm, "seq": s["seq"], "why": broken})
                break                       # later seals with this start need the same lines
            want = bytes.fromhex(s["digest"])
            if want not in states:
                out["mismatch"].append({"signer": signer[:16], "from": frm, "seq": s["seq"]})
                continue                    # a later seal may still check: the ways stay as they are
            out["checked"] += 1
            way, place = states[want], s["seq"]
            while way is not None:          # the device sealed this one way: note the line at each place
                out["covered"][(signer, place)] = way[0]
                way, place = way[1], place - 1
            states = {want: None}           # and go on from it
            out["from"][signer] = min(frm, out["from"].get(signer, frm))
    return out


def _ranges(nums: list) -> list:
    out = []
    for n in sorted(nums):
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def _fmt_t(t: Any) -> str:
    if t is None:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(int(t)))


def verify(logbook_path: str, witness_paths: list, late_s: int = LATE_S) -> dict:
    from app import logbook as lb
    conn = open_copy(logbook_path)
    try:
        ok, bad_id, msg = lb.verify_chain(conn)
        chain = {"ok": bool(ok), "first_bad_event_id": bad_id, "message": msg}
        entries = load_entries(conn)
        known = {r[0] for r in _rows(conn, "SELECT pubkey_hex FROM logbook.logbook_signers")}
        known |= set(entries)
        # Each signer's post-quantum key, from its key entry in this copy
        from app import pq_sign as _pq
        pq_keys, pq_since = {}, {}
        for signer in entries:
            try:
                d = _pq.declaration(conn, signer)
            except Exception:
                d = None
            pq_keys[signer] = d["pub"] if d else None
            if d:
                pq_since[signer] = next((e["seq"] for e in entries[signer] if e["id"] == d["id"]), 1)
        kept = {r[0]: r[1] for r in _rows(conn, "SELECT event_id, hid FROM logbook.witness_heads")}
        outages = [{"witness": r[0], "from": r[1], "to": r[2], "error": r[3]}
                   for r in _rows(conn, "SELECT witness, from_unix, to_unix, error FROM logbook.witness_outages")]
    finally:
        conn.close()
    w = read_witness(witness_paths, known)
    rep: dict = {"chain_alone": chain, "witness_files": list(witness_paths), "lines_with_heads": len(w["recs"]),
                 "spoofed": w["bad"], "foreign": w["foreign"], "other_lines": w["other_lines"],
                 "duplicates": 0, "forks": [], "rewritten": [], "missing": [], "before_first": [],
                 "not_witnessed": [], "holes": [], "late": [], "early": [], "matched": 0, "renumbered": 0}
    by_place: dict = {}
    for r in w["recs"]:
        h = r["head"]
        place = (h["signer"], h["seq"])
        lst = by_place.setdefault(place, [])
        if any(x["head"] == h for x in lst):
            rep["duplicates"] += 1
            for x in lst:               # keep the earliest receive time
                if x["head"] == h and r["recv"] is not None and (x["recv"] is None or r["recv"] < x["recv"]):
                    x["recv"], x["where"] = r["recv"], r["where"]
            continue
        lst.append(r)
    single: dict = {}
    for (signer, seq), lst in sorted(by_place.items()):
        if len(lst) > 1:
            rep["forks"].append({"signer": signer[:16], "seq": seq,
                                 "heads": [{"hash": x["head"]["hash"], "prev": x["head"]["prev"],
                                            "id": x["head"]["id"], "where": x["where"]} for x in lst]})
        else:
            single[(signer, seq)] = lst[0]
    for (signer, seq), r in sorted(single.items()):
        prev = single.get((signer, seq - 1))
        if prev is not None and prev["head"]["hash"] != r["head"]["prev"]:
            rep["forks"].append({"signer": signer[:16], "seq": seq, "unlinked": True,
                                 "heads": [{"hash": prev["head"]["hash"], "id": prev["head"]["id"],
                                            "where": prev["where"]},
                                           {"prev": r["head"]["prev"], "hash": r["head"]["hash"],
                                            "id": r["head"]["id"], "where": r["where"]}]})
    # The post-quantum seals against these very lines
    sc = check_seals(w["seal_parts"], by_place, pq_keys)
    covered = sc["covered"]
    for f in rep["forks"]:
        if f.get("unlinked"):
            continue
        signer = next((s for (s, q) in by_place if s[:16] == f["signer"] and q == f["seq"]), None)
        c = covered.get((signer, f["seq"])) if signer else None
        if c is not None:
            for h in f["heads"]:
                h["sealed"] = (h["hash"] == c["head"]["hash"] and h["prev"] == c["head"]["prev"]
                               and h["id"] == c["head"]["id"])
    unsealed = []
    for signer in sorted({s for (s, _q) in by_place}):
        if pq_keys.get(signer) is None:
            continue
        have = sorted(q for (s, q) in by_place if s == signer and q >= pq_since.get(signer, 1)
                      and (s, q) not in covered)
        first = sc["from"].get(signer)
        for a, b in _ranges(have):
            if first is None:
                why = "this log holds no seal that checks for this signer"
            elif b < first:
                why = "made before this device sealed its heads (the first seal here starts at seq %d)" % first
            else:
                why = ("after the newest seal that checks here (a seal follows the last line of each send: a log "
                       "cut off before it, or lines that are not the device's)")
            unsealed.append({"signer": signer[:16], "seq": [a, b], "count": b - a + 1, "why": why})
    rep["seals"] = {"lines": w["seal_lines"], "whole": sc["whole"], "checked": sc["checked"],
                    "sealed_heads": len(covered), "bad": sc["bad"], "mismatch": sc["mismatch"],
                    "no_key": sc["no_key"], "uncheckable": sc["uncheckable"], "loose_lines": sc["loose_lines"],
                    "unsealed": unsealed,
                    "ed25519_only": sorted(s[:16] for s in {x for (x, _q) in by_place}
                                           if pq_keys.get(s) is None)}
    witnessed_seqs: dict = {}
    for (signer, seq), r in sorted(single.items()):
        witnessed_seqs.setdefault(signer, set()).add(seq)
        lst = entries.get(signer, [])
        h = r["head"]
        # For a signer with a second key, whether the witness's line is under a seal (None: no second key)
        sealed = ((signer, seq) in covered) if pq_keys.get(signer) is not None else None
        if seq > len(lst):
            rep["missing"].append({"signer": signer[:16], "seq": seq, "id": h["id"], "kind": h["kind"],
                                   "where": r["where"], "received": r["recv"], "sealed": sealed})
            continue
        e = lst[seq - 1]
        if e["hash"] != h["hash"]:
            rep["rewritten"].append({"signer": signer[:16], "seq": seq, "id": e["id"], "kind": e["kind"],
                                     "witness_hash": h["hash"], "logbook_hash": e["hash"],
                                     "witness_id": h["id"], "witness_kind": h["kind"],
                                     "where": r["where"], "received": r["recv"], "sealed": sealed})
            continue
        rep["matched"] += 1
        if e["id"] != h["id"]:
            rep["renumbered"] += 1
        if r["recv"] is not None:
            delay = r["recv"] - h["ts"]
            item = {"id": e["id"], "seq": seq, "kind": e["kind"], "says": h["ts"], "received": r["recv"],
                    "seconds": int(delay)}
            if delay > late_s:
                rep["late"].append(item)
            elif delay < -EARLY_S:
                rep["early"].append(item)
    for signer, seqs in witnessed_seqs.items():
        lst = entries.get(signer, [])
        m = min(seqs)
        first = single.get((signer, m))
        if first and m > 1 and len(lst) >= m - 1 and lst[m - 2]["hash"] != first["head"]["prev"]:
            rep["before_first"].append({"signer": signer[:16], "seq": m, "id": first["head"]["id"]})
    for signer, lst in entries.items():
        have = witnessed_seqs.get(signer, set())
        first_w, last_w = (min(have), max(have)) if have else (None, None)
        gaps = [e["seq"] for e in lst if e["seq"] not in have]
        for a, b in _ranges(gaps):
            span = lst[a - 1: b]
            ids = (span[0]["id"], span[-1]["id"])
            item = {"signer": signer[:16], "seq": [a, b], "ids": list(ids), "count": b - a + 1}
            t0, t1 = span[0]["timestamp_unix_seconds"] or 0, span[-1]["timestamp_unix_seconds"] or 0
            has_heads = any(e["id"] in kept for e in span)
            if first_w is not None and first_w < a and b < last_w:
                item["why"] = ("the witness has entries before and after these but not these: lines "
                               "removed from its log, or lost")
                rep["holes"].append(item)
                continue
            if not has_heads and (first_w is None or b < first_w):
                why = "made before HOM3 kept heads"
                if first_w is not None:
                    why += "; the first witnessed entry's prev hash pins them"
            elif not has_heads:
                why = "no head kept for them"
            elif first_w is not None and b < first_w:
                why = "not in this witness's log: it starts later (a log rotated, or a file started fresh)"
            else:
                why = ("not in this witness's log yet: sent after this copy of its log was made, "
                       "or still waiting to be sent")
                down = [o for o in outages if (o["from"] or 0) <= max(t1, int(time.time()))
                        and (o["to"] is None or o["to"] >= t0)]
                if down:
                    o = down[-1]
                    from app import head_witness as _hw
                    why += "; HOM3 noted %s down from %s%s (%s) -- its own note, not proof" % (
                        _hw._label(o["witness"]), _fmt_t(o["from"]),
                        (" to " + _fmt_t(o["to"])) if o["to"] else ", not back since", o["error"][:120])
            item["why"] = why
            rep["not_witnessed"].append(item)
    rep["problems"] = (len(rep["rewritten"]) + len(rep["missing"]) + len(rep["forks"]) + len(rep["spoofed"])
                       + len(rep["foreign"]) + len(rep["before_first"]) + len(rep["holes"])
                       + len(sc["bad"]) + len(sc["mismatch"]) + len(sc["no_key"]))
    rep["consistent"] = rep["problems"] == 0
    return rep


def _seal_note(items: list, what: str) -> list:
    """For findings that rest on the witness's lines: how many of
    those lines are under a post-quantum seal."""
    told = [x for x in items if x.get("sealed") is not None]
    if not told:
        return []
    no = sum(1 for x in told if not x["sealed"])
    if not no:
        return ["  the witness's line for each of the %d %s is under a post-quantum seal (ML-DSA-87)"
                % (len(told), what)]
    return ["  %d of the %d %s rest on a line under no post-quantum seal (Ed25519 alone): such a line is the "
            "device's own unless someone can forge Ed25519" % (no, len(told), what)]


def render(rep: dict) -> str:
    L = []
    c = rep["chain_alone"]
    L.append("Logbook check alone (signatures and links, no witness): %s%s" % (
        "PASS" if c["ok"] else "FAIL", "" if c["ok"] else (" at entry %s: %s" % (c["first_bad_event_id"], c["message"]))))
    L.append("Witness: %s -- %d line(s) with heads, %d other line(s), %d duplicate(s) ignored"
             % (", ".join(rep["witness_files"]), rep["lines_with_heads"], rep["other_lines"], rep["duplicates"]))
    L.append("Matched: %d entr%s the witness holds are in the logbook unchanged"
             % (rep["matched"], "y" if rep["matched"] == 1 else "ies"))
    if rep["rewritten"]:
        f = rep["rewritten"][0]
        L.append("REWRITTEN: %d entr%s differ from what the witness got. First: entry %s (seq %s, %s), "
                 "received %s (%s): the witness has hash %s..., the logbook %s..."
                 % (len(rep["rewritten"]), "y" if len(rep["rewritten"]) == 1 else "ies", f["id"], f["seq"],
                    f["kind"], _fmt_t(f["received"]), f["where"], f["witness_hash"][:16], f["logbook_hash"][:16]))
        L += _seal_note(rep["rewritten"], "rewritten")
    if rep["missing"]:
        a, b = rep["missing"][0], rep["missing"][-1]
        L.append("MISSING: %d witnessed entr%s not in the logbook (seq %s to %s, ids %s to %s): deleted"
                 % (len(rep["missing"]), "y is" if len(rep["missing"]) == 1 else "ies are", a["seq"], b["seq"],
                    a["id"], b["id"]))
        L += _seal_note(rep["missing"], "missing")
    for f in rep["forks"]:
        hs = "; ".join("hash %s... (id %s, %s%s)" % (
            h.get("hash", "")[:16], h.get("id"), h.get("where"),
            "" if "sealed" not in h else (", UNDER THE SEAL" if h["sealed"] else ", under no seal"))
            for h in f["heads"])
        L.append("FORK at seq %s (signer %s...)%s: %s" % (f["seq"], f["signer"],
                                                         " -- heads that do not link" if f.get("unlinked") else "", hs))
    for b in rep["before_first"]:
        L.append("CHANGED BEFORE THE FIRST WITNESSED ENTRY: entry %s's prev hash is not the logbook's entry "
                 "before it" % b["id"])
    for g in rep["holes"]:
        L.append("HOLE: entries %s..%s (seq %s..%s, %d): %s" % (g["ids"][0], g["ids"][1], g["seq"][0],
                                                               g["seq"][1], g["count"], g["why"]))
    for s in rep["spoofed"][:20]:
        L.append("SPOOFED OR DAMAGED, not trusted: %s -- %s" % (s["where"], s["why"]))
    for s in rep["foreign"][:20]:
        L.append("ANOTHER DEVICE'S HEAD, not trusted: %s (signer %s..., seq %s)" % (s["where"], s["signer"], s["seq"]))
    for g in rep["not_witnessed"]:
        L.append("not witnessed: entries %s..%s (seq %s..%s, %d): %s" % (g["ids"][0], g["ids"][1], g["seq"][0],
                                                                         g["seq"][1], g["count"], g["why"]))
    s = rep.get("seals") or {}
    if s:
        if s["whole"] or s["sealed_heads"]:
            L.append("Seals (ML-DSA-87): %d seal(s) check; %d of the witness's %d head line(s) are under one"
                     % (s["checked"], s["sealed_heads"], rep["lines_with_heads"] - rep["duplicates"]))
        elif s["lines"]:
            L.append("Seals (ML-DSA-87): %d seal line(s), none of which makes a whole seal" % s["lines"])
        for b in s["bad"]:
            L.append("SEAL DOES NOT CHECK, not trusted: signer %s..., seq %s to %s (its ML-DSA-87 signature is "
                     "not this signer's)" % (b["signer"], b["from"], b["seq"]))
        for b in s["mismatch"]:
            L.append("SEAL MISMATCH: signer %s..., seq %s to %s: the head lines in this log are not the ones the "
                     "device sealed" % (b["signer"], b["from"], b["seq"]))
        for b in s["no_key"]:
            L.append("SEAL FOR A SIGNER WITH NO POST-QUANTUM KEY IN THIS LOGBOOK, not trusted: signer %s..., seq %s"
                     % (b["signer"], b["seq"]))
        for b in s["uncheckable"]:
            L.append("seal not checked: signer %s..., seq %s to %s: %s" % (b["signer"], b["from"], b["seq"], b["why"]))
        if s["loose_lines"]:
            L.append("seal lines that make no whole seal: %d (a log cut off in the middle of a send, or lines "
                     "removed)" % s["loose_lines"])
        for u in s["unsealed"]:
            L.append("under no seal (Ed25519 alone): signer %s..., seq %s..%s (%d): %s"
                     % (u["signer"], u["seq"][0], u["seq"][1], u["count"], u["why"]))
        for signer in s["ed25519_only"]:
            L.append("signer %s... has no post-quantum key: its head lines carry Ed25519 signatures only" % signer)
    if rep["late"]:
        worst = max(rep["late"], key=lambda x: x["seconds"])
        L.append("late: %d head(s) received more than %ds after the time they say (an outage, or a "
                 "backdated entry). Latest: entry %s says %s, received %s (%ds)"
                 % (len(rep["late"]), LATE_S, worst["id"], _fmt_t(worst["says"]), _fmt_t(worst["received"]),
                    worst["seconds"]))
    if rep["early"]:
        L.append("early: %d head(s) received before the time they say (a clock ahead, or a false time)"
                 % len(rep["early"]))
    L.append("RESULT: %s" % ("CONSISTENT with the witness" if rep["consistent"] else
                             "NOT CONSISTENT with the witness (%d problem(s) above)" % rep["problems"]))
    return "\n".join(L)
