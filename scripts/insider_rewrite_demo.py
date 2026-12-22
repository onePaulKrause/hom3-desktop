"""The insider test: what the outside witness adds, shown on a copy.

A key holder with the PIN can change an entry and sign every entry after it
again; the logbook check alone then passes. This does exactly that, to a
COPY of the logbook, so you can see the check pass and the witness catch it.

  python scripts/insider_rewrite_demo.py --data DATA_FOLDER --out NEW_FOLDER [--back 5]

  1. copies DATA_FOLDER\\logbook.db into NEW_FOLDER (which must not exist)
     with SQLite's backup, so HOM3 may keep running;
  2. asks for your PIN and opens the device key from DATA_FOLDER (read
     only; nothing in DATA_FOLDER is written);
  3. in the copy, the entry --back from the end of your device's chain
     (default 5) gets "insider_demo": true added to what it says, and it
     and every entry after it are signed again;
  4. runs the logbook check alone on the copy (it passes);
  5. with --witness (the collector's received.log), checks the copy
     against it, as scripts/verify_witness.py does: the first rewritten
     entry is named.

A device key that signs with ML-DSA-87 as well as Ed25519 holds both
keys under the one PIN, so a key holder signs the rewritten entries again
with both, and the logbook check alone still passes. A second signature
does not stop the key's own holder; the outside witness does.
Nor does the root's certificate. It says whose key this is, not what
the key signed, so the rewritten copy carries it unchanged.
ASCII-only.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def copy_logbook(src: Path, out: Path) -> Path:
    out.mkdir(parents=False, exist_ok=False)
    dst = out / "logbook.db"
    s = sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    return dst


def rewrite_tail(db_path: Path, signer, back: int = 5) -> dict:
    """Change one entry of signer's chain in db_path and sign it and every
    later entry again, as a key holder could. Returns what changed."""
    import json
    from app import logbook as lb
    from app.canonical import canonicalize
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, ts, kind, payload_json, signer, prev_hash, signature, client_event_id, "
            "timestamp_unix_seconds FROM logbook_events WHERE signer = ? ORDER BY id", (signer.pubkey_hex,))]
        if len(rows) < back or back < 1:
            raise SystemExit("this device's chain has %d entries; --back must be 1 to %d" % (len(rows), len(rows)))
        start = len(rows) - back
        prev_hash = lb.GENESIS_PREV_HASH if start == 0 else lb._v1_prev_hash_for_event(
            lb._reconstruct_envelope_from_row(rows[start - 1]))
        # From the signer's pq-key/v1 entry on, each entry has an ML-DSA-87 signature too
        pq = getattr(signer, "pq", None)
        key_row = conn.execute("SELECT id FROM logbook_events WHERE signer = ? AND kind = 'pq-key/v1' "
                               "ORDER BY id LIMIT 1", (signer.pubkey_hex,)).fetchone()
        pq_from = key_row["id"] if (pq is not None and key_row is not None) else None
        twice = 0
        for i in range(start, len(rows)):
            r = rows[i]
            payload = json.loads(r["payload_json"])
            if i == start:
                payload["insider_demo"] = True
            env = lb._build_envelope_v1(client_event_id=r["client_event_id"], kind=r["kind"], payload=payload,
                                        prev_hash=prev_hash, signer_pubkey=signer.pubkey_hex,
                                        timestamp_unix_seconds=r["timestamp_unix_seconds"], signature="")
            sig = signer.private_key.sign(lb._signing_bytes_v1(env)).hex()
            env["signature"] = sig
            conn.execute("UPDATE logbook_events SET payload_json = ?, prev_hash = ?, signature = ? WHERE id = ?",
                         (canonicalize(payload).decode("utf-8"), prev_hash, sig, r["id"]))
            if pq_from is not None and r["id"] >= pq_from:
                from app import pq_sign
                conn.execute("INSERT OR REPLACE INTO logbook_pq_sigs (event_id, alg, sig) VALUES (?, ?, ?)",
                             (r["id"], pq_sign.ALG, pq.sign(pq_sign.ENTRY_DOMAIN + canonicalize(env))))
                twice += 1
            prev_hash = lb._v1_prev_hash_for_event(env)
        conn.commit()
    finally:
        conn.close()
    return {"changed_id": rows[start]["id"], "resigned": len(rows) - start, "last_id": rows[-1]["id"],
            "with_both": twice}


def chain_alone(db_path: Path) -> tuple:
    from app import logbook as lb
    conn = sqlite3.connect("file::memory:", uri=True)
    try:
        conn.execute("ATTACH DATABASE ? AS logbook", (db_path.resolve().as_uri() + "?mode=ro",))
        return lb.verify_chain(conn)
    finally:
        conn.close()


def main(argv: list) -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.environ.setdefault("LLM_OPS_DATA_DIR", tempfile.mkdtemp(prefix="hom3-insider-demo-"))
    ap = argparse.ArgumentParser(description="rewrite the tail of a COPY of the logbook, as a key holder could")
    ap.add_argument("--data", required=True, help="HOM3's data folder (read only)")
    ap.add_argument("--out", required=True, help="a new folder for the copy")
    ap.add_argument("--back", type=int, default=5)
    ap.add_argument("--witness", action="append", default=[], help="the collector's received.log")
    a = ap.parse_args(argv)
    data, out = Path(a.data), Path(a.out)
    if not (data / "logbook.db").is_file():
        print("no logbook.db in %s" % data)
        return 2
    if out.exists():
        print("%s exists already; give a new folder" % out)
        return 2
    if out.resolve().is_relative_to(data.resolve()):
        print("the copy must not go inside the data folder")
        return 2
    from app import keys, keystore
    from app import logbook as lb
    ks = keystore.get_keystore(base_dir=data)
    name = keys.ks_name_for_device(0, keys.PURPOSE_SIGNING)
    if not ks.exists(name):
        print("no device key in %s" % data)
        return 2
    pin = getpass.getpass("HOM3 PIN (opens the device key; nothing is saved): ")
    priv = ks.retrieve(name, pin)
    signer = lb.Signer.from_private_bytes(priv, name="insider-demo", derivation_path=keys.derivation_path(0))
    from app import pq_sign
    try:                                    # The device's ML-DSA-87 key, under the same PIN
        signer.pq = pq_sign.open_slot(ks, pin, 0, signer.pubkey_hex)
    except pq_sign.PQError as exc:
        print("this device signs with ML-DSA-87 too and that key cannot be used here: %s" % exc)
        return 2
    db = copy_logbook(data / "logbook.db", out)
    print("copied the logbook to %s" % db)
    res = rewrite_tail(db, signer, a.back)
    print("rewrote entry %s and signed it and %d entr%s after it again (through %s), in the copy only"
          % (res["changed_id"], res["resigned"] - 1, "y" if res["resigned"] == 2 else "ies", res["last_id"]))
    if res["with_both"]:
        print("%d of them with both keys (Ed25519 and ML-DSA-87): the PIN opens both" % res["with_both"])
    ok, bad, msg = chain_alone(db)
    print("logbook check alone on the copy: %s" % ("PASS (it cannot see this)" if ok else "FAIL at %s: %s" % (bad, msg)))
    if not a.witness:
        return 0
    from app import witness_verify as wv
    rep = wv.verify(str(db), a.witness)
    print("")
    print("checked against the witness (%s):" % ", ".join(a.witness))
    print(wv.render(rep))
    return 0 if not rep["consistent"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
