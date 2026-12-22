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
                 sha256 matches its filename. In the tree the seal
                 names: "merkle_tree": "rfc6962" is RFC 6962 (a leaf
                 and a node hashed apart, nothing copied); an older seal names none
                 and uses the older tree. Any other name fails.
  4. LAYER-02    the forecast marker appears in NO member of the bundle,
                 checked at the byte level. Routing data never enters
                 the attestation artifact.
  5. MANIFEST    detached manifest signature, required: without
                 it nothing shows the bundle is whole, so a bundle
                 exported while locked fails; export it again unlocked.
  6. ONE SIGNER  one key signs every event and the manifest, so
                 a manifest signed by some other key does not count.
  7. WHOLE       the bundle is the one the signed manifest describes
: every event of this voyage, none twice, and
                 its event, seal and batch counts and its list of seal
                 hashes; and one digest over every file, so a file
                 removed, added or changed fails. An older manifest has
                 no digest; its
                 counts and seal list are what is checked.
  8. POST-QUANTUM  for a device that signs with ML-DSA-87 as well as
                 Ed25519 (the manifest says so): the signer's
                 pq-key/v1 entry (pq/keys.jsonl) is signed with both
                 keys and carries the ML-DSA-87 public key; as many
                 events as the manifest says carry an ML-DSA-87
                 signature (pq/signatures.jsonl) that checks, and so
                 does the manifest (manifest.sig.pq). Checked with the
                 cryptography package when it knows ML-DSA (48 or
                 newer), else in plain Python (app/mldsa_verify.py). A
                 bundle whose manifest names none is Ed25519 only, and
                 the report says so.
  9. ROOT        where the signer's key entry names its home's root
: the root's certificate for that key
                 (pq/roots.jsonl) is the one the entry names, is for
                 this signer's two keys, and carries three signatures
                 that all check: Ed25519, ML-DSA-87 and
                 SLH-DSA-SHA2-256s (app/root_sign.py; SLH-DSA is
                 checked in plain Python, app/slhdsa_verify.py). The
                 report gives the root identity. A key entry that
                 names no root has no certificate, and the report
                 says so.

Scope stated plainly: the per-signer logbook prev_hash walks the WHOLE
operator chain (other rooms interleave between voyage events), so full
chain-walk verification is a database-side operation. Bundle-level
integrity = self-authenticating envelopes + the voyage seal chain + the
signed manifest that names the bundle's files.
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
    """The tree older seals were made with (a leaf and a node hashed
    alike, an odd last entry copied)."""
    if not leaves:
        return hashlib.sha256(b"helm-empty-segment").hexdigest()
    level = [bytes.fromhex(x) for x in leaves]
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [hashlib.sha256(level[i] + level[i + 1]).digest()
                 for i in range(0, len(level), 2)]
    return level[0].hex()


def _rfc6962(leaves: list[bytes]) -> bytes:
    """RFC 6962 section 2.1, the tree of the leaf data (here a
    batch's sha256, 32 bytes). Written out here, so this reader shares no
    tree code with the app that made the seals."""
    n = len(leaves)
    if n == 0:
        return hashlib.sha256(b"").digest()
    if n == 1:
        return hashlib.sha256(b"\x00" + leaves[0]).digest()
    k = 1
    while k * 2 < n:
        k *= 2
    return hashlib.sha256(b"\x01" + _rfc6962(leaves[:k]) + _rfc6962(leaves[k:])).digest()


MANIFEST_FILES = ("manifest.json", "manifest.sig", "manifest.signer", "manifest.sig.pq")
PQ_ENTRY = b"HOM3 logbook entry pq v1\n"
PQ_MANIFEST = b"HOM3 manifest pq v1\n"
PQ_IDENTITY = b"HOM3 signer identity v1\n"


def _mldsa87(pub: bytes, msg: bytes, sig: bytes) -> tuple[bool, str]:
    """(Ok, how) for one ML-DSA-87 signature: with the cryptography
    package when it knows ML-DSA, else in plain Python."""
    try:
        from cryptography.hazmat.primitives.asymmetric import mldsa
        key = mldsa.MLDSA87PublicKey.from_public_bytes(pub)
    except Exception:
        key = None
    if key is not None:
        try:
            key.verify(sig, msg)
            return True, "cryptography"
        except Exception:
            return False, "cryptography"
    from app import mldsa_verify
    return bool(mldsa_verify.verify(pub, msg, sig)), "plain Python"


def _post_quantum(z: zipfile.ZipFile, names: list[str], man: dict,
                  man_signer: Any, envs: list[dict]) -> tuple[bool, str]:
    """The bundle's ML-DSA-87 signatures, when its manifest says the
    device signs with both."""
    import base64
    said = man.get("post_quantum")
    extra = [n for n in names if n.startswith("pq/") or n == "manifest.sig.pq"]
    if said is None and not extra:
        return True, "none: this bundle's signer signs with Ed25519 only"
    try:
        if not isinstance(said, dict) or said.get("alg") != "ML-DSA-87":
            raise ValueError("post-quantum files are here and the signed manifest does not name ML-DSA-87")
        for need in ("pq/keys.jsonl", "pq/signatures.jsonl", "manifest.sig.pq"):
            if need not in names:
                raise ValueError("%s is missing (the signed manifest says this device signs with "
                                 "ML-DSA-87 too)" % need)
        how = ""
        keys: dict = {}
        for line in z.read("pq/keys.jsonl").decode("utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            ke = rec["entry"]
            if ke.get("kind") != "pq-key/v1" or (ke.get("payload") or {}).get("alg") != "ML-DSA-87":
                raise ValueError("a key entry is not an ML-DSA-87 pq-key/v1 entry")
            if not _verify_sig(ke["signer_pubkey"], ke["signature"], _canon(dict(ke, signature=""))):
                raise ValueError("a key entry's Ed25519 signature does not check")
            pub = base64.b64decode(str(ke["payload"].get("pub")).encode("ascii"), validate=True)
            good, how = _mldsa87(pub, PQ_ENTRY + _canon(ke),
                                 base64.b64decode(str(rec.get("signature")).encode("ascii"), validate=True))
            if not good:
                raise ValueError("a key entry's ML-DSA-87 signature does not check")
            keys[ke["signer_pubkey"]] = pub
        sigs: dict = {}
        for line in z.read("pq/signatures.jsonl").decode("utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                if rec.get("alg") != "ML-DSA-87":
                    raise ValueError("a signature is not ML-DSA-87")
                sigs[rec["entry_sha256"]] = base64.b64decode(str(rec.get("sig")).encode("ascii"), validate=True)
        n = 0
        for e in envs:
            stored = _canon(e)
            sig = sigs.get(hashlib.sha256(stored).hexdigest())
            if sig is None:
                continue
            pub = keys.get(e.get("signer_pubkey"))
            if pub is None:
                raise ValueError("an event's signer has no key entry in the bundle")
            good, how = _mldsa87(pub, PQ_ENTRY + stored, sig)
            if not good:
                raise ValueError("an event's ML-DSA-87 signature does not check")
            n += 1
        if n != said.get("signed_events"):
            raise ValueError("%d events carry an ML-DSA-87 signature; the signed manifest says %s"
                             % (n, said.get("signed_events")))
        if len(sigs) != n:
            raise ValueError("a signature here belongs to no event of the bundle")
        pub = keys.get(man_signer)
        if pub is None:
            raise ValueError("the manifest's signer has no key entry in the bundle")
        good, how = _mldsa87(pub, PQ_MANIFEST + z.read("manifest.json"),
                             base64.b64decode(z.read("manifest.sig.pq").decode("ascii").strip().encode("ascii"),
                                              validate=True))
        if not good:
            raise ValueError("the manifest's ML-DSA-87 signature does not check")
    except Exception as exc:
        return False, str(exc)[:240] or type(exc).__name__
    fp = hashlib.sha256(PQ_IDENTITY + bytes.fromhex(man_signer) + b"ML-DSA-87\n" + pub).hexdigest()
    return True, ("%d of %d events and the manifest are signed with ML-DSA-87 too (checked with %s); "
                  "identity %s" % (n, len(envs), how, fp))


def _members_sha256(z: zipfile.ZipFile, names: list[str]) -> str:
    """The digest the signed manifest carries: sha256 of the
    canonical, name-sorted list of [name, sha256 of the file] for every
    file but the manifest's own three (a name twice counts twice)."""
    pairs = sorted([n, hashlib.sha256(z.read(n)).hexdigest()]
                   for n in names if n not in MANIFEST_FILES)
    return hashlib.sha256(_canon(pairs)).hexdigest()


def _whole(z: zipfile.ZipFile, names: list[str], man: dict, man_ok: bool,
           envs: list[dict], seals: list[dict]) -> tuple[bool, str]:
    """Is this the bundle the signed manifest describes?"""
    if not man_ok:
        return False, ("not shown: it takes a signed manifest (see "
                       "manifest_signature)")
    vid = man.get("voyage")
    if any((e.get("payload") or {}).get("voyage") != vid for e in envs):
        return False, "an event of another voyage is in the bundle"
    sigs = [e.get("signature") for e in envs]
    if len(set(sigs)) != len(sigs):
        return False, "an event is in the bundle twice"
    n_b = sum(1 for n in names if n.startswith("batches/"))
    for what, have, want in (("events", len(envs), man.get("n_events")),
                             ("seals", len(seals), man.get("n_seals")),
                             ("batches", n_b, man.get("n_batches"))):
        if have != want:
            return False, ("%d %s in the bundle; the signed manifest says %s"
                           % (have, what, want))
    if [s.get("seal_hash") for s in seals] != man.get("seal_seq"):
        return False, "the seals are not the ones the signed manifest lists"
    told = "%d events, %d seals, %d batches" % (len(envs), len(seals), n_b)
    if "members_sha256" not in man:
        return True, (told + ", as the signed manifest says (a manifest "
                      "from an older HOM3: no file digest to check)")
    if _members_sha256(z, names) != man["members_sha256"]:
        return False, ("a file in the bundle is not the one the signed "
                       "manifest names (removed, added or changed)")
    return True, told + "; every file is the one the signed manifest names"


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
        man_ok, man_signer = False, None
        if "manifest.sig" in names and "manifest.signer" in names:
            man_signer = z.read("manifest.signer").decode().strip()
            man_ok = _verify_sig(
                man_signer,
                z.read("manifest.sig").decode().strip(),
                z.read("manifest.json"))
            check("manifest_signature", man_ok,
                  "detached Ed25519 over canonical manifest")
        else:
            # Required -- without it nothing shows the bundle is whole
            check("manifest_signature", False,
                  "absent (exported while locked): nothing shows the "
                  "bundle is whole; export it again while unlocked")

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
            if "merkle_tree" in s:            # The seal names its tree
                core["merkle_tree"] = s["merkle_tree"]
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
        merkle_ok, mwhy, n_leaves, n_new = True, "", 0, 0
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
            tree = s.get("merkle_tree")       # The tree the seal names
            if tree is None:                  # an older seal
                root = _merkle(leaves)
            elif tree == "rfc6962":
                root = _rfc6962([bytes.fromhex(x) for x in leaves]).hex()
                n_new += 1
            else:
                merkle_ok, mwhy = False, "unknown Merkle tree at seq %d" % s["seq"]
                break
            if root != s["merkle_root"]:
                merkle_ok, mwhy = False, "root mismatch seq %d" % s["seq"]
                break
            n_leaves += len(leaves)
        check("merkle_roots", merkle_ok,
              mwhy or ("%d batches verified across %d seals (RFC 6962: %d, "
                       "older tree: %d)" % (n_leaves, len(seals), n_new,
                                            len(seals) - n_new)))

        # -- 6. one key signs every event and the manifest -------------
        keys = {e.get("signer_pubkey") for e in envs}
        if man_signer is not None:
            keys.add(man_signer)
        check("one_signer", len(keys) == 1,
              ("one key: " + str(next(iter(keys)))[:16] + "...") if len(keys) == 1
              else "%d keys sign this bundle" % len(keys))

        # -- 7. the bundle is the one the signed manifest describes ----
        whole, wwhy = _whole(z, names, man, man_ok, envs, seals)
        check("bundle_complete", whole, wwhy)

        # -- 8. the ML-DSA-87 signatures, for a device that signs with both
        pq_ok, pq_why = _post_quantum(z, names, man, man_signer, envs)
        check("post_quantum", pq_ok, pq_why)

        # -- 9. the root's certificate for the signer's key, when its key entry
        # names a root
        root_ok, root_why = _root_certificates(z, names)
        check("root_certificate", root_ok, root_why)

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


def _root_certificates(z: zipfile.ZipFile, names: list[str]) -> tuple[bool, str]:
    """The root's certificate for the bundle's signer, when the
    signer's key entry (pq/keys.jsonl; the post-quantum step has checked
    its signatures) names its home's root: pq/roots.jsonl then holds that
    certificate, for this signer's two keys, from that root, and all
    three of the root's signatures check (app/root_sign.py). A
    certificate there that no key entry names fails."""
    import base64
    told: list = []
    try:
        from app import root_sign
        certs: dict = {}
        if "pq/roots.jsonl" in names:
            for line in z.read("pq/roots.jsonl").decode("utf-8").splitlines():
                if line.strip():
                    cert = json.loads(line)
                    certs[hashlib.sha256(_canon(cert)).hexdigest()] = cert
        named = set()
        if "pq/keys.jsonl" in names:
            for line in z.read("pq/keys.jsonl").decode("utf-8").splitlines():
                if not line.strip():
                    continue
                ke = json.loads(line)["entry"]
                p = ke.get("payload") or {}
                if "root" not in p and "root_cert_sha256" not in p:
                    continue
                sha = p.get("root_cert_sha256")
                cert = certs.get(sha) if isinstance(sha, str) else None
                if cert is None:
                    raise ValueError("a key entry names a root certificate that is not in pq/roots.jsonl")
                signer = ke["signer_pubkey"]
                pub = base64.b64decode(str(p.get("pub")).encode("ascii"), validate=True)
                fp = hashlib.sha256(PQ_IDENTITY + bytes.fromhex(signer) + b"ML-DSA-87\n" + pub).hexdigest()
                good, why = root_sign.check(cert, signer, fp, p.get("root"), sha)
                if not good:
                    raise ValueError("the root certificate does not stand: " + why)
                named.add(sha)
                told.append(str(p.get("root")))
        if set(certs) - named:
            raise ValueError("a certificate in pq/roots.jsonl is not one a key entry of the bundle names")
        algs = root_sign.TEXT
    except Exception as exc:
        return False, str(exc)[:240] or type(exc).__name__
    if not told:
        return True, ("none: no key entry in this bundle names a root (an Ed25519-only signer, or a key "
                      "made before root certificates)")
    return True, ("the signer's key is certified by its home's root (%s; all three signatures check); "
                  "root identity %s" % (algs, ", ".join(told)))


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
