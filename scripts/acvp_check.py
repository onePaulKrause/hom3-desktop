"""Run NIST's ACVP test vectors against HOM3's own post-quantum code.

  python scripts/acvp_check.py FOLDER-OR-FILE [more ...] [--set NAME] [--limit N]

HOM3 has two pieces of post-quantum code of its own: SLH-DSA (FIPS 205)
key generation, signing and checking for the SHA-2 parameter sets
(app/slhdsa_sign.py, app/slhdsa_verify.py), and ML-DSA-87 (FIPS 204)
checking (app/mldsa_verify.py). NIST publishes test vectors for both in
its ACVP-Server repository on GitHub (gen-val/json-files: the folders
SLH-DSA-keyGen-FIPS205, SLH-DSA-sigGen-FIPS205, SLH-DSA-sigVer-FIPS205
and ML-DSA-sigVer-FIPS204). They are not in this tree. Download them,
point this script at the folder (or at single files), and it runs every
vector HOM3's code covers:

  SLH-DSA keyGen   the three seeds give NIST's secret and public key
  SLH-DSA sigGen   the signature is NIST's, byte for byte (the internal
                   interface, and the external one without pre-hash;
                   deterministic, or with the random bytes NIST gives)
  SLH-DSA sigVer   each signature is accepted or refused as NIST says
  ML-DSA sigVer    the same for ML-DSA-87, external interface, no pre-hash

It reads internalProjection.json (inputs and answers in one file), or
prompt.json with expectedResults.json beside it. What HOM3's code does
not cover is SKIPPED and counted as skipped, never as passed: the SHAKE
parameter sets, pre-hash signing, ML-DSA-44 and ML-DSA-65, ML-DSA's
internal interface, and anything this script does not recognize.

Signing the "s" parameter sets takes about a second per vector in plain
Python; --set SLH-DSA-SHA2-256s runs one set, --limit N the first N
vectors of each group.

What a pass means: HOM3's code gives NIST's answers on these vectors. It
is not a validation of HOM3; only a laboratory under NIST's program does
that. Reads the files given and writes nothing. Exit 0 when at least one
vector ran and none failed, 1 when any failed, 2 when nothing could be
run. ASCII-only.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAIR = ("prompt.json", "expectedResults.json")


def _hex(value, what):
    if not isinstance(value, str):
        raise ValueError("%s is missing" % what)
    return bytes.fromhex(value)


def _find(paths):
    """The vector files under the paths given: each internalProjection.json,
    or a prompt.json with its expectedResults.json where there is none."""
    found = []
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            found.append(p)
            continue
        if not p.is_dir():
            print("not found: %s" % p)
            continue
        folders = sorted({q.parent for q in p.rglob("*.json")})
        for d in folders:
            if (d / "internalProjection.json").is_file():
                found.append(d / "internalProjection.json")
            elif all((d / n).is_file() for n in PAIR):
                found.append(d / PAIR[0])
    return found


def _load(path):
    """One vector set as {"algorithm", "mode", "revision", "testGroups"}, each
    test carrying its inputs and NIST's answer. ACVP files are sometimes a
    two-item list with the version first."""
    def read(p):
        doc = json.loads(Path(p).read_text(encoding="utf-8"))
        if isinstance(doc, list):
            doc = [x for x in doc if isinstance(x, dict) and "testGroups" in x][0]
        return doc

    doc = read(path)
    if path.name == PAIR[0]:
        answers = read(path.with_name(PAIR[1]))
        by_group = {g.get("tgId"): {t.get("tcId"): t for t in g.get("tests", [])}
                    for g in answers.get("testGroups", [])}
        for g in doc.get("testGroups", []):
            for t in g.get("tests", []):
                for k, v in by_group.get(g.get("tgId"), {}).get(t.get("tcId"), {}).items():
                    t.setdefault(k, v)
    return doc


class Tally:
    def __init__(self):
        self.rows = {}                  # (file, what) -> [passed, failed, skipped]
        self.why = {}                   # (file, what) -> the reasons for skipping, in order seen
        self.failed = []                # (file, what, tcId, detail)

    def add(self, key, outcome, detail=""):
        row = self.rows.setdefault(key, [0, 0, 0])
        row[{"pass": 0, "fail": 1, "skip": 2}[outcome]] += 1
        if outcome == "skip" and detail not in self.why.setdefault(key, []):
            self.why[key].append(detail)


def _slh_group(g, mode, ss, sv, limit, only, tally, where):
    name = g.get("parameterSet")
    key = (where, "SLH-DSA %s %s" % (mode, name))
    tests = g.get("tests", [])
    if name not in sv._SLH_SETS:
        for _ in tests:
            tally.add(key, "skip", "HOM3 has the SHA-2 parameter sets only")
        return
    if only and name != only:
        for _ in tests:
            tally.add(key, "skip", "not the set asked for with --set")
        return
    interface = g.get("signatureInterface", "internal" if mode == "keyGen" else None)
    if mode != "keyGen":
        if interface not in ("internal", "external"):
            for _ in tests:
                tally.add(key, "skip", "signatureInterface %r is not one this script knows" % (interface,))
            return
        if interface == "external" and g.get("preHash", "pure") != "pure":
            for _ in tests:
                tally.add(key, "skip", "pre-hash signing: HOM3 does not use it")
            return
    for i, t in enumerate(tests):
        if limit and i >= limit:
            tally.add(key, "skip", "past --limit")
            continue
        try:
            if mode == "keyGen":
                got = ss.slh_keygen(name, _hex(t.get("skSeed"), "skSeed"), _hex(t.get("skPrf"), "skPrf"),
                                    _hex(t.get("pkSeed"), "pkSeed"))
                good = got == (_hex(t.get("sk"), "sk"), _hex(t.get("pk"), "pk"))
            else:
                message = _hex(t.get("message"), "message")
                if interface == "external":
                    ctx = _hex(t.get("context", ""), "context")
                    if len(ctx) > 255:
                        tally.add(key, "skip", "a context string longer than 255 bytes")
                        continue
                    framed = bytes((0, len(ctx))) + ctx + message
                else:
                    framed = message
                if mode == "sigGen":
                    if g.get("deterministic", t.get("deterministic")) is True:
                        addrnd = None
                    elif isinstance(t.get("additionalRandomness"), str):
                        addrnd = _hex(t["additionalRandomness"], "additionalRandomness")
                    else:
                        tally.add(key, "skip", "a hedged signature with no additionalRandomness given cannot be "
                                               "made again")
                        continue
                    got = ss.slh_sign_internal(name, _hex(t.get("sk"), "sk"), framed, addrnd)
                    good = got == _hex(t.get("signature"), "signature")
                else:
                    want = t.get("testPassed")
                    if not isinstance(want, bool):
                        raise ValueError("testPassed is missing")
                    pk = _hex(t.get("pk", g.get("pk")), "pk")
                    good = sv.slh_verify_internal(name, pk, framed, _hex(t.get("signature"), "signature")) is want
                    if interface == "external":                 # and through the entry the app uses
                        good = good and sv.slh_verify(name, pk, message, _hex(t.get("signature"), "signature"),
                                                      ctx) is want
        except Exception as exc:
            tally.add(key, "fail")
            tally.failed.append((where, key[1], t.get("tcId"), "%s: %s" % (type(exc).__name__, exc)))
            continue
        tally.add(key, "pass" if good else "fail")
        if not good:
            tally.failed.append((where, key[1], t.get("tcId"), "not NIST's answer"))
        sys.stdout.write("." if good else "F")
        sys.stdout.flush()


def _ml_group(g, mv, limit, tally, where):
    name = g.get("parameterSet")
    key = (where, "ML-DSA sigVer %s" % name)
    tests = g.get("tests", [])
    why = None
    if name != mv.ALG:
        why = "HOM3 checks ML-DSA-87 only"
    elif g.get("signatureInterface") != "external":
        why = "HOM3's checker has the external interface only"
    elif g.get("preHash", "pure") != "pure":
        why = "pre-hash signing: HOM3 does not use it"
    for i, t in enumerate(tests):
        if why or (limit and i >= limit):
            tally.add(key, "skip", why or "past --limit")
            continue
        try:
            want = t.get("testPassed")
            if not isinstance(want, bool):
                raise ValueError("testPassed is missing")
            good = mv.verify(_hex(t.get("pk", g.get("pk")), "pk"), _hex(t.get("message"), "message"),
                             _hex(t.get("signature"), "signature"), _hex(t.get("context", ""), "context")) is want
        except Exception as exc:
            tally.add(key, "fail")
            tally.failed.append((where, key[1], t.get("tcId"), "%s: %s" % (type(exc).__name__, exc)))
            continue
        tally.add(key, "pass" if good else "fail")
        if not good:
            tally.failed.append((where, key[1], t.get("tcId"), "not NIST's answer"))
        sys.stdout.write("." if good else "F")
        sys.stdout.flush()


def run(paths, only=None, limit=0):
    """Run every vector file under the paths. Returns the Tally."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.environ.setdefault("LLM_OPS_DATA_DIR", tempfile.mkdtemp(prefix="hom3-acvp-"))
    from app import mldsa_verify as mv
    from app import slhdsa_sign as ss
    from app import slhdsa_verify as sv
    tally = Tally()
    for path in _find(paths):
        where = "%s/%s" % (path.parent.name, path.name)
        try:
            doc = _load(path)
            alg, mode = doc.get("algorithm"), doc.get("mode")
            groups = doc.get("testGroups")
            if not isinstance(groups, list):
                raise ValueError("no testGroups")
        except Exception as exc:
            print("cannot read %s: %s" % (where, exc))
            continue
        print("%s: %s %s, revision %s, %d groups" % (where, alg, mode, doc.get("revision"), len(groups)))
        for g in groups:
            if alg == "SLH-DSA" and mode in ("keyGen", "sigGen", "sigVer"):
                _slh_group(g, mode, ss, sv, limit, only, tally, where)
            elif alg == "ML-DSA" and mode == "sigVer":
                _ml_group(g, mv, limit, tally, where)
            else:
                for _ in g.get("tests", []):
                    tally.add((where, "%s %s" % (alg, mode)), "skip", "not HOM3's own code (the cryptography "
                                                                     "package does it), or not known here")
        print()
    return tally


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(description="run NIST's ACVP vectors against HOM3's own SLH-DSA and ML-DSA-87 code")
    ap.add_argument("paths", nargs="+", help="folders or JSON files from NIST's ACVP-Server gen-val/json-files")
    ap.add_argument("--set", dest="only", default=None, help="one SLH-DSA parameter set, e.g. SLH-DSA-SHA2-256s")
    ap.add_argument("--limit", type=int, default=0, help="the first N vectors of each group")
    args = ap.parse_args(argv[1:])
    tally = run(args.paths, args.only, args.limit)
    passed = failed = skipped = 0
    print("%-58s %7s %7s %7s" % ("", "passed", "FAILED", "skipped"))
    for (where, what), (p, f, s) in sorted(tally.rows.items()):
        passed, failed, skipped = passed + p, failed + f, skipped + s
        print("%-58s %7d %7d %7d" % ((what + "  [" + where.split("/")[0] + "]")[:58], p, f, s))
        for why in tally.why.get((where, what), []):
            print("    skipped: %s" % why)
    for where, what, tc, detail in tally.failed[:40]:
        print("FAILED %s, %s, tcId %s: %s" % (where, what, tc, detail))
    if len(tally.failed) > 40:
        print("... and %d more" % (len(tally.failed) - 40))
    print()
    print("total: %d passed, %d failed, %d skipped" % (passed, failed, skipped))
    if failed:
        print("NOT OK: HOM3's code does not give NIST's answer on the vectors above.")
        return 1
    if not passed:
        print("NOTHING RAN: no vector here is one HOM3's own code covers (see the reasons above).")
        return 2
    print("OK: HOM3's own code gives NIST's answer on every vector it ran. Skipped vectors were not run "
          "and are not counted as passed. This is not a validation of HOM3.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
