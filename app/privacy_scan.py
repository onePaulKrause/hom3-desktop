"""
privacy_scan: pre-cut gate against private identifiers in the tree.

The operator keeps their private terms (vessel name, ports, corridor,
principals, station ids) in data/private_terms.txt -- one term per
line, '#' comments allowed. That file is operator-private: it is never
shipped in any build and this scanner ignores it as a match source.

Run before cutting anything public:

    python3 -m app.privacy_scan

Scans app/, scripts/, docs/, data/, and root *.md / *.txt for the terms
(case-insensitive), prints every hit as path:line:term, and exits
non-zero if any are found. No terms are embedded here; the list is
yours.

ASCII-only. Stdlib only.
"""
from __future__ import annotations

import os
import sys

TERMS_FILE = os.environ.get(
    "HOM3_PRIVATE_TERMS", os.path.join("data", "private_terms.txt"))

SCAN_DIRS = ("app", "scripts", "docs", "data")
TEXT_EXT = (".py", ".html", ".css", ".js", ".md", ".txt", ".json",
            ".ps1", ".sh", ".cfg", ".toml", ".yaml", ".yml")


def load_terms():
    if not os.path.isfile(TERMS_FILE):
        return []
    out = []
    with open(TERMS_FILE, "r", encoding="utf-8", errors="replace") as f:
        for ln in f:
            t = ln.strip()
            if t and not t.startswith("#"):
                out.append(t)
    return out


def iter_files():
    for d in SCAN_DIRS:
        if not os.path.isdir(d):
            continue
        for root, dirs, files in os.walk(d):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for fn in files:
                p = os.path.join(root, fn)
                if os.path.abspath(p) == os.path.abspath(TERMS_FILE):
                    continue
                if fn.endswith(TEXT_EXT):
                    yield p
    for fn in os.listdir("."):
        if os.path.isfile(fn) and fn.endswith((".md", ".txt")):
            yield fn


def main():
    terms = load_terms()
    if not terms:
        print("privacy_scan: no terms file at " + TERMS_FILE +
              " -- create it (one private term per line) to enable the gate")
        return 0
    lows = [(t, t.lower()) for t in terms]
    hits = 0
    for path in iter_files():
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for i, ln in enumerate(f, 1):
                    low = ln.lower()
                    for orig, tl in lows:
                        if tl in low:
                            print("%s:%d: contains private term (%s)" %
                                  (path, i, orig))
                            hits += 1
        except OSError:
            continue
    if hits:
        print("privacy_scan: %d hit(s) -- scrub before any public cut" % hits)
        return 1
    print("privacy_scan: clean (%d terms checked)" % len(terms))
    return 0


if __name__ == "__main__":
    sys.exit(main())
