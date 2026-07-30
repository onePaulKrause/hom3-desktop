"""
helm_verify_standalone: the independent reader for a Helm voyage bundle.

The bundle is the artifact; this is the verifier-side read. Runs against
the zip alone -- no database, no app state. What it proves:

  1. EVENTS      every logbook envelope in events.jsonl verifies against
                 its own embedded Ed25519 signer pubkey (self-
                 authenticating; signature covers the JCS-canonical
                 envelope with signature="").
  2. SEAL CHAIN  voyage_seal/v1 payloads chain seal-to-seal from the
                 64-zero genesis; each seal_hash recomputes from its
                 core fields.
  3. MERKLE      each seal's merkle_root recomputes from the content-
                 addressed batch files it names; every batch file's
                 sha256 matches its filename.
  4. LAYER-02    the forecast marker appears in NO member of the bundle,
                 checked at the byte level. Routing data never enters
                 the attestation artifact.
  5. MANIFEST    detached manifest signature, when present.

Scope stated plainly: the per-signer logbook prev_hash walks the WHOLE
operator chain (other rooms interleave between voyage events), so full
chain-walk verification is a database-side operation. Bundle-level
integrity = self-authenticating envelopes + the voyage seal chain.
Tamper-evident, not tamper-proof.

Usage:  python -m app.helm_verify_standalone <bundle.zip>
Exit 0 on PASS, 1 on any failure. ASCII-only. Soli Deo Gloria.
"""
from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from typing import Any

FORECAST_MARKER = b"FORECAST-LAYER02"
GENESIS_SEAL = "0" * 64


def _canon(v: Any) -> bytes:
    from app.canonical import canonicalize
    return canonicalize(v)


def _verify_sig(pub_hex: str, sig_hex: str, msg: bytes) -> bool:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PublicKey,
    )
    try:
        Ed25519PublicKey.from_public_bytes(
            bytes.fromhex(pub_hex)).verify(bytes.fromhex(sig_hex), msg)
        return True
    except Exception:
        return False


def _merkle(leaves: list[str]) -> str:
    if not leaves:
        return hashlib.sha256(b"helm-empty-segment").hexdigest()
    level = [bytes.fromhex(x) for x in leaves]
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [hashlib.sha256(level[i] + level[i + 1]).digest()
                 for i in range(0, len(level), 2)]
    return level[0].hex()


def verify_bundle(path: str) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    try:
        z = zipfile.ZipFile(path)
    except Exception as exc:
        return {"ok": False, "checks": [
            {"name": "open", "ok": False, "detail": str(exc)[:120]}]}
    with z:
        names = z.namelist()

        # -- 4. Layer-02 forecast marker: byte-level absence everywhere --
        tainted = [n for n in names if FORECAST_MARKER in z.read(n)]
        check("layer02_forecast_absent", not tainted,
              ("clean across %d members" % len(names)) if not tainted
              else "marker found in: " + ", ".join(tainted[:4]))

        # -- manifest ------------------------------------------------------
        try:
            man = json.loads(z.read("manifest.json"))
            check("manifest_parse", True,
                  man.get("format", "?") + " voyage " +
                  str(man.get("voyage", "?")))
        except Exception as exc:
            check("manifest_parse", False, str(exc)[:120])
            man = {}

        # -- 5. detached manifest signature (when present) ------------------
        if "manifest.sig" in names and "manifest.signer" in names:
            ok = _verify_sig(
                z.read("manifest.signer").decode().strip(),
                z.read("manifest.sig").decode().strip(),
                z.read("manifest.json"))
            check("manifest_signature", ok,
                  "detached Ed25519 over canonical manifest")
        else:
            check("manifest_signature", True,
                  "absent (exported while locked) -- events still "
                  "self-authenticate")

        # -- 1. every event envelope self-verifies ---------------------------
        envs: list[dict] = []
        bad_sig = 0
        try:
            for line in z.read("events.jsonl").decode().splitlines():
                if not line.strip():
                    continue
                env = json.loads(line)
                envs.append(env)
                unsigned = dict(env)
                unsigned["signature"] = ""
                if not _verify_sig(env["signer_pubkey"], env["signature"],
                                   _canon(unsigned)):
                    bad_sig += 1
        except Exception as exc:
            check("event_signatures", False, str(exc)[:120])
        else:
            check("event_signatures", bad_sig == 0,
                  "%d envelopes, %d bad signatures" % (len(envs), bad_sig))

        # -- 2. seal chain ---------------------------------------------------
        seals = sorted(
            (e["payload"] for e in envs if e.get("kind") == "voyage_seal/v1"),
            key=lambda p: p["seq"])
        chain_ok, why = True, "%d seals" % len(seals)
        prev = GENESIS_SEAL
        for i, s in enumerate(seals, start=1):
            core = {k: s[k] for k in (
                "voyage", "seq", "t0", "t1", "state", "fix_lat_e6",
                "fix_lon_e6", "merkle_root", "prev_seal_hash", "n_batches")}
            recomputed = hashlib.sha256(_canon(core)).hexdigest()
            if s["seq"] != i:
                chain_ok, why = False, "seq gap at %d" % i
                break
            if s["prev_seal_hash"] != prev:
                chain_ok, why = False, "broken link at seq %d" % i
                break
            if s.get("seal_hash") != recomputed:
                chain_ok, why = False, "seal_hash mismatch at seq %d" % i
                break
            prev = recomputed
        check("seal_chain", chain_ok and len(seals) > 0,
              why if len(seals) else "no seals in bundle")

        # -- 3. merkle roots from content-addressed batches -------------------
        merkle_ok, mwhy, n_leaves = True, "", 0
        for s in seals:
            leaf_name = "seals/%04d.leaves.json" % s["seq"]
            try:
                leaves = json.loads(z.read(leaf_name))
            except Exception:
                merkle_ok, mwhy = False, "missing " + leaf_name
                break
            if len(leaves) != s["n_batches"]:
                merkle_ok, mwhy = False, "leaf count mismatch seq %d" % s["seq"]
                break
            for sha in leaves:
                try:
                    body = z.read("batches/" + sha + ".json")
                except Exception:
                    merkle_ok, mwhy = False, "missing batch " + sha[:12]
                    break
                if hashlib.sha256(body).hexdigest() != sha:
                    merkle_ok, mwhy = False, "batch hash mismatch " + sha[:12]
                    break
            if not merkle_ok:
                break
            if _merkle(leaves) != s["merkle_root"]:
                merkle_ok, mwhy = False, "root mismatch seq %d" % s["seq"]
                break
            n_leaves += len(leaves)
        check("merkle_roots", merkle_ok,
              mwhy or ("%d batches verified across %d seals"
                       % (n_leaves, len(seals))))

        # -- witness presence (informational binding note) --------------------
        bound = sum(1 for s in seals
                    if (s.get("_celestial_witness") or {}).get(
                        "location_bound"))
        check("celestial_binding", True,
              "%d/%d seals position-bound (advisory; recompute requires "
              "DE440s)" % (bound, len(seals)))

    ok = all(c["ok"] for c in checks)
    return {"ok": ok, "checks": checks,
            "voyage": man.get("voyage"), "n_events": len(envs),
            "n_seals": len(seals)}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python -m app.helm_verify_standalone <bundle.zip>")
        return 1
    rep = verify_bundle(argv[1])
    for c in rep["checks"]:
        print(("PASS  " if c["ok"] else "FAIL  ") + c["name"].ljust(26) +
              c["detail"])
    print("VERDICT: " + ("PASS -- bundle verifies independently"
                         if rep["ok"] else "FAIL"))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
