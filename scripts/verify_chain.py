#!/usr/bin/env python3
"""
HOM3 — Logbook chain verification CLI.

Walks the chain forward, recomputing prev_hash links and verifying every
signature. Designed to be runnable independently of the web app — an auditor
or any auditor can clone the codebase, copy the data dir, and verify the
chain without needing keys or PINs (public-key cryptography only).

Usage:
    python scripts/verify_chain.py                  # verify all chains
    python scripts/verify_chain.py --signer <hex>   # verify one signer
    python scripts/verify_chain.py --json           # machine-readable output
    python scripts/verify_chain.py --recent N       # last N events only

Exit codes:
    0 — chain verified
    1 — chain broken (output identifies first bad event)
    2 — operational error (no DB, etc.)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


def main() -> None:
    p = argparse.ArgumentParser(description="Verify the Logbook chain")
    p.add_argument("--signer", type=str, default=None,
                   help="Verify only this signer's chain (pubkey hex)")
    p.add_argument("--from-id", type=int, default=None,
                   help="Start verification from this event id (forward)")
    p.add_argument("--json", action="store_true",
                   help="Machine-readable JSON output")
    p.add_argument("--recent", type=int, default=None,
                   help="Show summary of last N events alongside verification")
    args = p.parse_args()

    try:
        from app import db, logbook
    except ImportError as exc:
        print(f"ERROR: failed to import app modules: {exc}", file=sys.stderr)
        sys.exit(2)

    try:
        with db.connect() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM logbook.logbook_events"
            ).fetchone()[0]
            signers = list(conn.execute(
                "SELECT pubkey_hex, name, registered_ts "
                "FROM logbook.logbook_signers"
            ))
            ok, bad_id, reason = logbook.verify_chain(
                conn,
                signer_pubkey_hex=args.signer,
                from_id=args.from_id,
            )
            recent = []
            if args.recent:
                recent = logbook.list_events(conn, limit=args.recent)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(2)

    if args.json:
        result = {
            "ok": ok,
            "first_bad_event_id": bad_id,
            "reason": reason if not ok else "chain verified",
            "total_events": total,
            "signers": [
                {"pubkey_hex": s[0], "name": s[1], "registered_ts": s[2]}
                for s in signers
            ],
        }
        if recent:
            result["recent_events"] = [
                {k: v for k, v in e.items()
                 if k in ("id", "ts", "kind", "signer", "anchor_batch_id")}
                for e in recent
            ]
        print(json.dumps(result, indent=2))
    else:
        print("=" * 60)
        print("HOM3 — Logbook chain verification")
        print("=" * 60)
        print(f"Total events:    {total}")
        print(f"Registered signers: {len(signers)}")
        for s in signers:
            print(f"  - {s[1]:30s} {s[0][:16]}…  registered {s[2]}")
        print()
        if ok:
            print("✓ chain verified")
        else:
            print(f"✗ CHAIN BROKEN at event id {bad_id}")
            print(f"  reason: {reason}")
        if recent:
            print()
            print(f"Last {len(recent)} events:")
            for e in recent:
                anchor = (f"#{e['anchor_batch_id']}"
                          if e['anchor_batch_id'] else "—")
                print(f"  [{e['id']:5d}] {e['ts']} {e['kind']:18s} "
                      f"signer={e['signer'][:8]}…  anchor={anchor}")

    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
