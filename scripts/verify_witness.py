"""Check a copy of HOM3's logbook against an outside witness's log.

  python scripts/verify_witness.py --logbook COPY\\logbook.db --witness received.log
      [--witness another.log] [--late 300]

The logbook check alone passes for a key holder who changes an entry and
signs everything after it again; checked against the heads a witness was
sent, the first changed entry is named. What each finding means is in
app/witness_verify.py. Reads only: the logbook is opened read-only (a copy
is best; HOM3's data folder is never written). Exit 0 consistent, 1 not
consistent, 2 could not run. ASCII-only.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list) -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.environ.setdefault("LLM_OPS_DATA_DIR", tempfile.mkdtemp(prefix="hom3-verify-witness-"))
    ap = argparse.ArgumentParser(description="check a logbook copy against an outside witness's log")
    ap.add_argument("--logbook", required=True)
    ap.add_argument("--witness", action="append", required=True)
    ap.add_argument("--late", type=int, default=300)
    a = ap.parse_args(argv)
    from app import witness_verify as wv
    try:
        rep = wv.verify(a.logbook, a.witness, a.late)
    except wv.VerifyError as exc:
        print("could not run: %s" % exc)
        return 2
    print(wv.render(rep))
    return 0 if rep["consistent"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
