"""Post-quantum signatures for the logbook: ML-DSA-87 beside Ed25519.
A key made here is also certified by its home's root identity
(app/root_sign.py); see "The root" below. It also has a message
key (app/msg_seal.py); see "The message key" below.

Why. An Ed25519 signature can be forged by a large enough quantum
computer: the public key gives away the private one. ML-DSA (FIPS 204) is
NIST's post-quantum signature standard; ML-DSA-87 is its largest
parameter set, the one NSA's CNSA 2.0 names. A device key
is two keys from the same 24 words, and every logbook entry it signs
carries two signatures. Both must check: someone who breaks one of the
two has not forged an entry.

What is made, and when.
  * The key. Wherever app/keys.py derives the device's Ed25519 key from
    the master (the terminal ceremony, the in-app ceremony, recovery, a
    replacement), it also derives an ML-DSA-87 key at m/HOME'/<device>'/4'
    (SLIP-0010, then HKDF-SHA512 with its own label, so the same bytes
    are never used for two algorithms). The 32-byte seed is stored beside
    the Ed25519 key, wrapped under the same PIN, together with the
    Ed25519 public key it belongs to. The same words give the same keys.
  * The key entry. The first thing such a key signs is a pq-key/v1 entry
    that carries its ML-DSA-87 public key. On a new install that is the
    signer's first entry.
  * Every entry. In the transaction that writes an entry, the ML-DSA-87
    signature over b"HOM3 logbook entry pq v1\\n" plus the entry's stored
    bytes (the canonical envelope with its Ed25519 signature: the bytes
    whose SHA-256 the next entry links to) goes into
    logbook.logbook_pq_sigs. No post-quantum signature, no entry. The
    entry itself is unchanged, so everything that reads entries today
    still reads them.

What is checked. From a signer's key entry on, every one of its entries
must carry an ML-DSA-87 signature that checks under the key in that
entry, or the chain fails (logbook.verify_chain, verify_event). A signer
with a key entry cannot sign without its post-quantum key: emit refuses,
and so does the door where other agents hand in Ed25519-only entries
(which takes no key entry either: only the signer's own device writes
one, with the signature it promises). Entries a signer made before its
key entry stay Ed25519 only and are counted as that.

A signer's identity is both keys: fingerprint() is SHA-256 over the two
public keys. Someone who can forge Ed25519 can make a chain under the same
Ed25519 key with a post-quantum key of their own; it has another
fingerprint. Compare fingerprints, as with any key.

What this is not, said plainly.
  * An older device key is Ed25519 only, and its entries stay
    so. device_status() says which this device has.
  * It needs `cryptography` 48 or newer (ML-DSA through OpenSSL 3.5+).
    Where the package cannot do ML-DSA, a device key made there is
    Ed25519 only and is shown as that; a device that already signs with
    ML-DSA-87 does not unlock there (it could not sign its entries).
  * Not covered yet: licenses, the presence lines a mesh radio sends,
    and what hom3sync signs on its feeds are still Ed25519 only. (The
    messages one HOM3 sends another carry both signatures and
    are sealed, and the outside witness's lines are sealed with
    ML-DSA-87: app/sealed_comms.py, app/head_witness.py.)
  * Checking falls back to app/mldsa_verify.py (plain Python) where the
    package cannot; signing never does.

The root. When a device key that signs with both is made, the 24
words that are in memory for it also give the home's root: three keys
(Ed25519, ML-DSA-87, SLH-DSA-SHA2-256s), which sign one statement, the
device certificate, and are dropped (app/root_sign.py). The device keeps
the certificate beside its key files (device-<i>-5-v1.cert, a plain file:
it holds public keys and signatures, and is checked whenever it is read,
so no PIN wraps it and unlocking costs no more than before). Its
pq-key/v1 entry then also names the root's identity and the certificate's
SHA-256, and the certificate goes into logbook.logbook_root_certs in the
same transaction. From then on the logbook check fails at that key entry
if the certificate is missing, is not the one named, is for another key,
or any of its three signatures does not check. A proof package, a Helm
bundle and a Studio kit carry it, and their checkers verify it and show
the root identity. A key entry without those two fields (an
older key) has no certificate, and the checkers say so.

The message key. A device key that signs with both also gets a
message key from the same 24 words, at m/HOME'/<device>'/1': ML-KEM-1024
with P-384, so other devices can seal messages to this one
(app/msg_seal.py). It is derived, stored and removed with the signing
keys (all of them or none), opened with the same PIN when the device
unlocks, and dropped when it locks. A message key that cannot be opened
does not stop the device signing: sealed messages wait, and the page
says why. An older key has none, and device_status() says so.

Formats, to the byte (for the other tracks).
  key slot    keystore name device/<i>/4/v1, under the device PIN:
              b"ML-DSA-87\\x00" + the Ed25519 public key (32 bytes) +
              the seed (32 bytes). seed = HKDF-SHA512(salt b"HOM3",
              info b"HOM3 ML-DSA-87 device signing key v1", 32 bytes)
              over the 32-byte SLIP-0010 private key at
              m/HOME'/<i>'/4'. The key is FIPS 204's key generation
              from that seed.
  key entry   kind pq-key/v1, payload {"alg": "ML-DSA-87", "pub":
              base64 of the 2,592-byte public key, "with": "Ed25519",
              "v": 1, "fingerprint": the identity} and, for a key with a
              root certificate, "root": the root identity and
              "root_cert_sha256": the certificate's SHA-256 (both hex).
  root        logbook.logbook_root_certs (signer, event_id, cert_sha256,
              cert): the device certificate as canonical JSON text, by
              the signer's Ed25519 public key. The certificate itself is
              written out in app/root_sign.py.
  signature   logbook.logbook_pq_sigs (event_id, alg "ML-DSA-87", sig:
              4,627 bytes): ML-DSA-87, empty context string, over
              b"HOM3 logbook entry pq v1\\n" + the entry's stored bytes
              (its canonical JSON envelope with the Ed25519 signature
              filled in).
  identity    lowercase hex of SHA-256(b"HOM3 signer identity v1\\n" +
              Ed25519 public key + b"ML-DSA-87\\n" + ML-DSA-87 public
              key).
  exports     proof package: pq_signatures.jsonl, one JSON line per
              entry {"alg", "entry_sha256", "sig" (base64)}, and
              mldsa87_verify.py (app/mldsa_verify.py as it is). Helm
              bundle: pq/signatures.jsonl (the same lines),
              pq/keys.jsonl (per signer {"entry": its key entry,
              "signature": base64}), manifest.sig.pq (base64, over
              b"HOM3 manifest pq v1\\n" + manifest.json) and the
              manifest's "post_quantum": {"alg", "signed_events"}.
              Studio release.json: "post_quantum": {"alg", "signature",
              "key_entry", "key_entry_number", "key_entry_signature",
              "fingerprint"} (signatures in base64).
              With a root certificate: the proof package also has
              root_certificates.jsonl (one certificate per line) and
              slhdsa_verify.py (app/slhdsa_verify.py as it is); the Helm
              bundle pq/roots.jsonl (the same lines); release.json's
              "post_quantum" also "root_certificate".

ASCII-only.
"""
from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import threading
from typing import Any

from app import mldsa_verify, msg_seal, root_sign

ALG = "ML-DSA-87"
KIND = "pq-key/v1"
PURPOSE = 4                                   # m/HOME'/<device>'/4'
ENTRY_DOMAIN = b"HOM3 logbook entry pq v1\n"
MANIFEST_DOMAIN = b"HOM3 manifest pq v1\n"
IDENTITY_DOMAIN = b"HOM3 signer identity v1\n"
SEED_INFO = b"HOM3 ML-DSA-87 device signing key v1"
SLOT_LABEL = b"ML-DSA-87\x00"                 # then the Ed25519 public key (32), then the seed (32)
NEEDS = "48"
TEXT_BOTH = "Ed25519 + ML-DSA-87 (post-quantum)"
TEXT_CLASSICAL = "Ed25519 only"

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS logbook.logbook_pq_sigs ("
    " event_id INTEGER PRIMARY KEY, alg TEXT NOT NULL, sig BLOB NOT NULL)",
    # A signer's device certificate from its home's root (app/root_sign.py)
    "CREATE TABLE IF NOT EXISTS logbook.logbook_root_certs ("
    " signer TEXT PRIMARY KEY, event_id INTEGER NOT NULL, cert_sha256 TEXT NOT NULL, cert TEXT NOT NULL)",
)


class PQError(RuntimeError):
    """A post-quantum signature could not be made, or a signer that needs
    one has no key for it. Signing stops; the reason is said."""


# ---------------------------------------------------------------- the library
_LIB: Any = None
_LOCK = threading.Lock()
_PUBS: dict = {}                              # public key bytes -> library key object


def _package_version() -> str:
    try:
        import cryptography
        return str(cryptography.__version__)
    except Exception:
        return "not installed"


def library() -> tuple[bool, str]:
    """(True, "") when this `cryptography` makes and checks ML-DSA-87 and
    agrees with the plain-Python check; else (False, why). Tried once."""
    global _LIB
    with _LOCK:
        if _LIB is None:
            try:
                from cryptography.hazmat.primitives.asymmetric import mldsa
                key = mldsa.MLDSA87PrivateKey.from_seed_bytes(bytes(range(32)))
                raw = _raw(key.public_key())
                sig = key.sign(b"HOM3 probe")
                mldsa.MLDSA87PublicKey.from_public_bytes(raw).verify(sig, b"HOM3 probe")
                if len(raw) != mldsa_verify.PUBLIC_KEY_BYTES or len(sig) != mldsa_verify.SIGNATURE_BYTES:
                    raise ValueError("unexpected ML-DSA-87 sizes")
                if not mldsa_verify.verify(raw, b"HOM3 probe", sig) or mldsa_verify.verify(raw, b"HOM3 probf", sig):
                    raise ValueError("the package and the plain-Python check disagree")
                _LIB = (True, "")
            except Exception as exc:
                _LIB = (False, "the cryptography package here (%s) cannot do ML-DSA; it needs %s or newer, "
                               "with OpenSSL 3.5 or newer (%s)" % (_package_version(), NEEDS, type(exc).__name__))
        return _LIB


def _raw(public_key: Any) -> bytes:
    raw = getattr(public_key, "public_bytes_raw", None)
    if raw is not None:
        return raw()
    from cryptography.hazmat.primitives import serialization as ser
    return public_key.public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)


def verify_blob(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """One ML-DSA-87 check: with the package where it can, else in plain
    Python (the same answer, slower)."""
    public_key, signature = bytes(public_key), bytes(signature)
    if len(public_key) != mldsa_verify.PUBLIC_KEY_BYTES or len(signature) != mldsa_verify.SIGNATURE_BYTES:
        return False
    if library()[0]:
        try:
            pub = _PUBS.get(public_key)
            if pub is None:
                from cryptography.hazmat.primitives.asymmetric import mldsa
                pub = mldsa.MLDSA87PublicKey.from_public_bytes(public_key)
                if len(_PUBS) >= 16:
                    _PUBS.clear()
                _PUBS[public_key] = pub
            pub.verify(signature, bytes(message))
            return True
        except Exception:
            return False
    return mldsa_verify.verify(public_key, bytes(message), signature)


def fingerprint(ed25519_pub_hex: str, pq_public: bytes) -> str:
    """A signer's identity: SHA-256 over both public keys."""
    return hashlib.sha256(IDENTITY_DOMAIN + bytes.fromhex(ed25519_pub_hex) + ALG.encode("ascii") + b"\n"
                          + bytes(pq_public)).hexdigest()


# ---------------------------------------------------------------- the key
class PQSigner:
    """An ML-DSA-87 signing key (made by the package; never plain Python)."""

    alg = ALG
    root_cert = None                          # The device certificate from the home's root, when it has one
    root_problem = ""                         # Why the certificate stored here cannot be used, when it cannot

    def __init__(self, seed: bytes):
        ok, why = library()
        if not ok:
            raise PQError(why)
        if len(seed) != 32:
            raise PQError("an ML-DSA-87 seed is 32 bytes")
        from cryptography.hazmat.primitives.asymmetric import mldsa
        self._key = mldsa.MLDSA87PrivateKey.from_seed_bytes(bytes(seed))
        self.public_bytes = _raw(self._key.public_key())
        self.public_b64 = base64.b64encode(self.public_bytes).decode("ascii")

    def sign(self, message: bytes) -> bytes:
        return self._key.sign(bytes(message))


def slot_name(device_index: int) -> str:
    return "device/%d/%d/v1" % (int(device_index), PURPOSE)


def _cert_path(ks: Any, device_index: int) -> Any:
    """The plain file that holds the device's root certificate, for a
    keystore that keeps files (beside the key files and named like them:
    device-<i>-5-v1.cert), else None. A certificate is public keys and
    signatures, and it is checked whenever it is read, so no PIN wraps
    it. A keystore without files keeps it like a key (device/<i>/5/v1)."""
    enc = getattr(ks, "_enc_path", None)
    if enc is None:
        return None
    from pathlib import Path
    return Path(enc(root_sign.slot_name(device_index))).with_suffix(".cert")


def _cert_has(ks: Any, device_index: int) -> bool:
    path = _cert_path(ks, device_index)
    try:
        return bool(path.exists()) if path is not None else bool(ks.exists(root_sign.slot_name(device_index)))
    except Exception:
        return False


def _cert_get(ks: Any, device_index: int, pin: str) -> bytes | None:
    path = _cert_path(ks, device_index)
    if path is None:
        name = root_sign.slot_name(device_index)
        return bytes(ks.retrieve(name, pin)) if ks.exists(name) else None
    if not path.exists():
        return None
    if path.stat().st_size > root_sign.MAX_CERT_BYTES:
        raise PQError("the file is too large to be a certificate")
    return path.read_bytes()


def _cert_put(ks: Any, device_index: int, blob: bytes, pin: str) -> None:
    path = _cert_path(ks, device_index)
    if path is None:
        ks.store(root_sign.slot_name(device_index), bytes(blob), pin)
        return
    import os
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(bytes(blob))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()                      # nothing half-written is left behind
        except OSError:
            pass
        raise


def _cert_drop(ks: Any, device_index: int) -> None:
    path = _cert_path(ks, device_index)
    try:
        if path is None:
            ks.delete(root_sign.slot_name(device_index))
        elif path.exists():
            path.unlink()
    except Exception:
        pass


def key_files(ks: Any, device_index: int) -> list:
    """The files, beside the Ed25519 key's own, that belong to a device
    key in a keystore that keeps files: the ML-DSA-87 key's two,
    the root certificate and the message key's two. For a key
    change: they are archived, replaced and put back together."""
    from pathlib import Path
    name, msg = slot_name(device_index), msg_seal.slot_name(device_index)
    return [Path(ks._enc_path(name)), Path(ks._salt_path(name)), _cert_path(ks, device_index),
            Path(ks._enc_path(msg)), Path(ks._salt_path(msg))]


def seed_from_path_key(key32: bytes) -> bytes:
    """The ML-DSA-87 seed from the SLIP-0010 key at m/HOME'/<device>'/4'."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(algorithm=hashes.SHA512(), length=32, salt=b"HOM3", info=SEED_INFO).derive(bytes(key32))


def prepare_device_key(master_seed: bytes, device_index: int, ed25519_pub: bytes, derive: Any) -> dict:
    """Called by app/keys.py before it stores the device's Ed25519 key:
    derive the ML-DSA-87 key from the same master. Nothing is written
    here, so a failure leaves the device as it was. Where the package
    cannot do ML-DSA the result says so and the device key will be
    Ed25519 only."""
    ok, why = library()
    if not ok:
        return {"post_quantum": False, "text": TEXT_CLASSICAL, "why": why, "blob": None, "message_key": False}
    key32, _pub, path = derive(master_seed, device_index, PURPOSE)
    seed = seed_from_path_key(bytes(key32))
    signer = PQSigner(seed)
    ident = fingerprint(bytes(ed25519_pub).hex(), signer.public_bytes)
    # While the master is in memory, its root signs this device key's
    # certificate (three signatures, all checked; a failure raises here,
    # before anything is written)
    cert = root_sign.certify(master_seed, device_index, bytes(ed25519_pub), ident)
    # And the device's message key, from the same master (nothing is
    # written here either; where the package cannot do ML-KEM there is none)
    msg = msg_seal.prepare(master_seed, device_index, bytes(ed25519_pub), derive)
    return {"post_quantum": True, "text": TEXT_BOTH, "alg": ALG, "path": path,
            "fingerprint": ident, "root": root_sign.root_identity_of(cert), "root_text": root_sign.TEXT,
            "blob": SLOT_LABEL + bytes(ed25519_pub) + seed, "root_blob": root_sign.certificate_bytes(cert),
            "message_key": bool(msg["message_key"]), "message_text": msg_seal.ALG,
            "message_key_id": msg.get("key_id"), "message_why": msg.get("why", ""), "message_blob": msg["blob"]}


def commit_device_key(ks: Any, prepared: dict, device_index: int, home_pin: str) -> dict:
    """Called right after the Ed25519 key is stored: store the ML-DSA-87
    seed (with the Ed25519 public key it belongs to) under the same PIN,
    and keep the device certificate from the root. With no
    post-quantum key to store, what an earlier device key left is
    removed: it belongs to that key.

    All or nothing. If the second key, the certificate or the
    message key cannot be stored (a full disk, a file that cannot be
    written), what was stored of this device key is removed again, the
    Ed25519 key just stored included, and the error is raised. A device
    never keeps part of a key that would then sign with less than it
    should; the same words make all of it again.

    The message key is stored last, under the same PIN. A device key
    without one (Ed25519 only, or made where the package cannot do
    ML-KEM) keeps none: one an earlier device key left is removed."""
    name, msg_name = slot_name(device_index), msg_seal.slot_name(device_index)
    blob, cert_blob, msg_blob = prepared.get("blob"), prepared.get("root_blob"), prepared.get("message_blob")
    if blob is None:
        for part in (name, msg_name):
            try:
                ks.delete(part)
            except Exception:
                pass
        _cert_drop(ks, device_index)
        _COMMITTED.pop(int(device_index), None)
    else:
        try:
            ks.store(name, blob, home_pin)
            if cert_blob is None:
                _cert_drop(ks, device_index)
            else:
                _cert_put(ks, device_index, cert_blob, home_pin)
            if msg_blob is None:
                _drop_slot(ks, msg_name)
            else:
                ks.store(msg_name, msg_blob, home_pin)
        except Exception:
            from app import keys
            for part in (name, msg_name, keys.ks_name_for_device(device_index, keys.PURPOSE_SIGNING)):
                try:
                    ks.delete(part)
                except Exception:
                    pass
            _cert_drop(ks, device_index)
            _COMMITTED.pop(int(device_index), None)
            raise
        _COMMITTED[int(device_index)] = {"fingerprint": prepared.get("fingerprint"),
                                         "root": prepared.get("root") if cert_blob is not None else None,
                                         "message_key_id": prepared.get("message_key_id") if msg_blob is not None
                                         else None}
    return {k: v for k, v in prepared.items() if k not in ("blob", "root_blob", "message_blob")}


def _drop_slot(ks: Any, name: str) -> None:
    try:
        if ks.exists(name):
            ks.delete(name)
    except Exception:
        pass


def open_slot(ks: Any, pin: str, device_index: int, ed25519_pub_hex: str) -> PQSigner | None:
    """The device's ML-DSA-87 key for the Ed25519 key `ed25519_pub_hex`:
    None when the device has none (an older key), PQError when it
    has one that cannot be used."""
    name = slot_name(device_index)
    try:
        present = bool(ks.exists(name))
    except Exception:
        present = False
    if not present:
        return None
    try:
        blob = bytes(ks.retrieve(name, pin))
    except Exception as exc:
        raise PQError("this device signs with ML-DSA-87 as well as Ed25519, and its post-quantum key did not open "
                      "(%s). Nothing can be signed until it does." % (str(exc)[:120] or type(exc).__name__))
    want = len(SLOT_LABEL) + 64
    if len(blob) != want or not blob.startswith(SLOT_LABEL):
        raise PQError("this device's post-quantum key file is not in the form HOM3 writes; nothing can be signed")
    if blob[len(SLOT_LABEL):len(SLOT_LABEL) + 32].hex() != ed25519_pub_hex:
        raise PQError("the post-quantum key on this device belongs to another signing key (a key change that did "
                      "not finish?). Run key recovery with your 24 words to make the pair again.")
    ok, why = library()
    if not ok:
        raise PQError("this device signs every entry with ML-DSA-87 as well as Ed25519, and " + why
                      + ". Nothing can be signed here until the package is updated.")
    signer = PQSigner(blob[len(SLOT_LABEL) + 32:])
    signer.root_cert, signer.root_problem = _open_certificate(ks, pin, device_index, ed25519_pub_hex, signer)
    return signer


def _open_certificate(ks: Any, pin: str, device_index: int, ed25519_pub_hex: str, signer: Any) -> tuple:
    """(Certificate, problem) for the device's certificate from its
    home's root: (None, "") when the device has none (an older
    key); (None, why) when it has one that is not this key's or does not
    check. A key whose logbook entry is written already does not need the
    device's copy (the logbook has it); a key that has yet to write its
    key entry is refused while there is a problem (_check_key)."""
    try:
        blob = _cert_get(ks, device_index, pin)
        if blob is None:
            return None, ""
        cert = root_sign.from_bytes(blob)
        ok, why = root_sign.check(cert, ed25519_pub_hex, fingerprint(ed25519_pub_hex, signer.public_bytes))
    except Exception as exc:
        ok, why = False, str(exc)[:120] or type(exc).__name__
    if not ok:
        return None, why
    return cert, ""


_LOADED: dict = {}                            # Ed25519 public key hex -> PQSigner
_BY_DEVICE: dict = {}                         # device index -> the Ed25519 public key hex of its open key
_COMMITTED: dict = {}                         # device index -> identity (and root) of the key last stored here (public)
_ROOT_SAID: dict = {}                         # Ed25519 public key hex -> the root its logbook key entry names
                                              # ("" = the entry names none), as last read; for the status line
_MSG: dict = {}                               # Ed25519 public key hex -> the device's open message key
_MSG_PROBLEM: dict = {}                       # Ed25519 public key hex -> why its message key cannot be used


def _ed_pub_hex(ed25519_private: bytes) -> str:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    return _raw(Ed25519PrivateKey.from_private_bytes(bytes(ed25519_private)).public_key()).hex()


def remember_device(ks: Any, home_pin: str, device_index: int, ed25519_private: bytes) -> None:
    """Called by keys.load_device_private_key once the Ed25519 key is
    open: open the device's ML-DSA-87 key with the same PIN and keep it
    for logbook.Signer.from_private_bytes, so every signer made from the
    device key carries both. Raises PQError when the device has a
    post-quantum key that cannot be used: the caller gets no key at all."""
    pub_hex = _ed_pub_hex(ed25519_private)
    signer = open_slot(ks, home_pin, device_index, pub_hex)
    # The device's message key, with the same PIN. One that cannot be
    # used does not stop the device signing (the logbook goes on): sealed
    # messages wait, and message_problem_for() says why.
    msg_key, msg_problem = None, ""
    if signer is not None:
        try:
            msg_key = msg_seal.open_slot(ks, home_pin, device_index, pub_hex)
        except Exception as exc:
            msg_problem = str(exc)[:240] or type(exc).__name__
    with _LOCK:
        was = _BY_DEVICE.pop(int(device_index), None)   # a device has one key at a time:
        if was is not None:                             # the one it had before is not kept
            _LOADED.pop(was, None)
            _MSG.pop(was, None)
            _MSG_PROBLEM.pop(was, None)
        _LOADED.pop(pub_hex, None)
        _MSG.pop(pub_hex, None)
        _MSG_PROBLEM.pop(pub_hex, None)
        if signer is not None:
            _LOADED[pub_hex] = signer
            _BY_DEVICE[int(device_index)] = pub_hex
            if msg_key is not None:
                _MSG[pub_hex] = msg_key
            if msg_problem:
                _MSG_PROBLEM[pub_hex] = msg_problem


def loaded_for(ed25519_pub_hex: str) -> PQSigner | None:
    return _LOADED.get(ed25519_pub_hex)


def message_key_for(ed25519_pub_hex: str) -> Any:
    """The open message key of the device key `ed25519_pub_hex`
    (app/msg_seal.py), or None: locked, an older key, or not usable."""
    return _MSG.get(ed25519_pub_hex)


def message_problem_for(ed25519_pub_hex: str) -> str:
    """Why that device key's message key cannot be used, or ""."""
    return _MSG_PROBLEM.get(ed25519_pub_hex, "")


def forget() -> None:
    """The session locked: drop the post-quantum keys with the signer."""
    with _LOCK:
        _LOADED.clear()
        _BY_DEVICE.clear()
        _ROOT_SAID.clear()
        _MSG.clear()
        _MSG_PROBLEM.clear()


# ---------------------------------------------------------------- the logbook
def ensure(conn: Any) -> None:
    for stmt in SCHEMA:
        conn.execute(stmt)


def _row(row: Any, names: tuple) -> dict:
    if row is None:
        return {}
    if hasattr(row, "keys"):
        return {k: row[k] for k in names}
    return dict(zip(names, row))


def _sha256_hex(text: Any) -> bool:
    """64 lowercase hex digits, as HOM3 writes a SHA-256."""
    return isinstance(text, str) and len(text) == 64 and all(c in "0123456789abcdef" for c in text)


def declaration(conn: Any, signer_hex: str) -> dict | None:
    """The signer's key entry: {"id", "pub", "problem", "root",
    "root_cert_sha256"} (pub None with a problem when the entry cannot be
    read; root None when the entry names no root), or None when it has
    none. The first one counts."""
    try:
        r = _row(conn.execute(
            "SELECT id, payload_json FROM logbook.logbook_events WHERE signer = ? AND kind = ? "
            "ORDER BY id ASC LIMIT 1", (signer_hex, KIND)).fetchone(), ("id", "payload_json"))
    except sqlite3.Error:
        return None
    if not r:
        return None
    out = {"id": int(r["id"]), "pub": None, "problem": "", "root": None, "root_cert_sha256": None}
    try:
        p = json.loads(r["payload_json"])
        if p.get("alg") != ALG:
            raise ValueError("it names %r, not %s" % (p.get("alg"), ALG))
        pub = base64.b64decode(str(p.get("pub") or "").encode("ascii"), validate=True)
        if len(pub) != mldsa_verify.PUBLIC_KEY_BYTES:
            raise ValueError("its key is not %d bytes" % mldsa_verify.PUBLIC_KEY_BYTES)
        if "root" in p or "root_cert_sha256" in p:              # Certified by a root
            root, sha = p.get("root"), p.get("root_cert_sha256")
            if not (_sha256_hex(root) and _sha256_hex(sha)):
                raise ValueError("what it says of its root is not two SHA-256 values")
            out["root"], out["root_cert_sha256"] = root, sha
        out["pub"] = pub
    except Exception as exc:
        out["problem"] = "the post-quantum key entry (event %d) cannot be read: %s" % (out["id"], str(exc)[:80])
    return out


def declared(conn: Any, signer_hex: str) -> bool:
    return declaration(conn, signer_hex) is not None


def root_of(signer: Any) -> str | None:
    """The identity of the root whose certificate this signer holds, or None."""
    cert = getattr(getattr(signer, "pq", None), "root_cert", None)
    return root_sign.root_identity_of(cert) if cert is not None else None


def key_payload(signer: Any) -> dict:
    out = {"alg": ALG, "pub": signer.pq.public_b64, "with": "Ed25519", "v": 1,
           "fingerprint": fingerprint(signer.pubkey_hex, signer.pq.public_bytes)}
    cert = getattr(signer.pq, "root_cert", None)
    if cert is not None:
        out["root"] = root_sign.root_identity_of(cert)
        out["root_cert_sha256"] = root_sign.certificate_sha256(cert)
    return out


def _check_key(decl: dict | None, pq: Any) -> None:
    if pq is None:
        if decl is not None:
            raise PQError("this signer's entries carry ML-DSA-87 signatures (from event %d) and no post-quantum "
                          "key is loaded for it, so nothing is signed with it. If that key's file is gone from "
                          "this device, recovering the device key from its 24 words makes both keys again."
                          % decl["id"])
        return
    if decl is not None and decl["pub"] != pq.public_bytes:
        raise PQError(decl["problem"] or ("the logbook's post-quantum key entry for this signer (event %d) names "
                                          "another key than the one on this device; nothing was signed"
                                          % decl["id"]))
    if decl is None and getattr(pq, "root_problem", ""):
        # The key entry is still to be written and would have to name
        # the root; with a certificate that cannot be used, it is not written
        raise PQError("this device's root certificate cannot be used (%s), so its key entry cannot be written "
                      "and nothing is signed. Recovering the device key from its 24 words makes the keys and "
                      "the certificate again." % pq.root_problem)


def before_emit(conn: Any, signer: Any, kind: str, payload: Any = None) -> None:
    """logbook.emit calls this before it builds an entry. A signer with a
    key entry and no post-quantum key is refused; a signer with a
    post-quantum key and no key entry signs that entry first. The key
    entry itself is written from here and nowhere else: once, by the
    signer that holds the key it names."""
    pq = getattr(signer, "pq", None)
    decl = declaration(conn, signer.pubkey_hex)
    _check_key(decl, pq)
    if decl is not None:
        _ROOT_SAID[signer.pubkey_hex] = decl["root"] or ""      # For the status line
    if kind == KIND:
        if pq is None or decl is not None or payload != key_payload(signer):
            raise PQError("a %s entry is written once, by the signer that holds the %s key it names; "
                          "nothing was signed" % (KIND, ALG))
        return
    if pq is not None and decl is None:
        from app import logbook
        key_event = logbook.emit(conn, KIND, key_payload(signer), signer)
        cert = getattr(pq, "root_cert", None)
        if cert is not None:                                    # The certificate the entry names, kept with it
            ensure(conn)
            conn.execute(
                "INSERT OR REPLACE INTO logbook.logbook_root_certs (signer, event_id, cert_sha256, cert) "
                "VALUES (?, ?, ?, ?)",
                (signer.pubkey_hex, int(key_event), root_sign.certificate_sha256(cert),
                 root_sign.certificate_bytes(cert).decode("utf-8")))


def after_emit(conn: Any, event_id: int, storage_bytes: bytes, signer: Any) -> None:
    """logbook.emit calls this in the entry's own transaction: sign the
    entry's stored bytes with ML-DSA-87 and keep the signature with it."""
    pq = getattr(signer, "pq", None)
    if pq is None:
        return
    sig = pq.sign(ENTRY_DOMAIN + bytes(storage_bytes))
    ensure(conn)
    conn.execute("INSERT INTO logbook.logbook_pq_sigs (event_id, alg, sig) VALUES (?, ?, ?)",
                 (int(event_id), ALG, sig))


def after_unlock(signer: Any) -> None:
    """ops_chain calls this before a signer becomes the session signer:
    the key on this device and the logbook's key entry must be the same
    key. Raises PQError; a logbook that cannot be read is left to emit."""
    try:
        from app import db
        with db.connect() as conn:
            decl = declaration(conn, signer.pubkey_hex)
    except Exception:
        return
    _check_key(decl, getattr(signer, "pq", None))
    if decl is not None:
        _ROOT_SAID[signer.pubkey_hex] = decl["root"] or ""      # The key entry says whether a root certified it


def signature_for(conn: Any, event_id: int) -> bytes | None:
    try:
        r = conn.execute("SELECT alg, sig FROM logbook.logbook_pq_sigs WHERE event_id = ?",
                         (int(event_id),)).fetchone()
    except sqlite3.Error:
        return None
    if r is None:
        return None
    r = _row(r, ("alg", "sig"))
    return bytes(r["sig"]) if r["alg"] == ALG and r["sig"] is not None else None


def _storage_bytes(envelope_with_sig: dict) -> bytes:
    from app.canonical import canonicalize
    return canonicalize(envelope_with_sig)


class ChainCheck:
    """One signer's post-quantum check, for logbook.verify_chain: from
    the signer's key entry on, every entry needs a signature that checks."""

    def __init__(self, conn: Any, signer_hex: str):
        self.conn, self.signer = conn, signer_hex
        self.decl = declaration(conn, signer_hex)
        self.checked = 0
        self.before = 0

    def entry(self, row: dict, envelope_with_sig: dict) -> tuple[bool, str]:
        d = self.decl
        if d is None:
            return True, ""
        eid = int(row["id"])
        if eid < d["id"]:
            self.before += 1
            return True, ""
        if d["pub"] is None:
            return False, d["problem"]
        sig = signature_for(self.conn, eid)
        if sig is None:
            return False, ("post-quantum signature missing at event %d (this signer signs with %s from event %d)"
                           % (eid, ALG, d["id"]))
        if not verify_blob(d["pub"], ENTRY_DOMAIN + _storage_bytes(envelope_with_sig), sig):
            return False, "post-quantum signature (%s) does not check at event %d" % (ALG, eid)
        if eid == d["id"] and d["root"]:                        # The key entry names a root
            ok, why = root_check(self.conn, self.signer, d)
            if not ok:
                return False, "root certificate at event %d: %s" % (eid, why)
        self.checked += 1
        return True, ""


def check_event(conn: Any, event_id: int, envelope_with_sig: dict) -> tuple[bool, str]:
    """For logbook.verify_event: the one entry's post-quantum signature,
    when its signer has a key entry at or before it."""
    c = ChainCheck(conn, envelope_with_sig["signer_pubkey"])
    return c.entry({"id": event_id}, envelope_with_sig)


def root_certificate(conn: Any, signer_hex: str) -> dict | None:
    """The device certificate the logbook keeps for a signer, as it
    is stored (not checked here), or None."""
    try:
        r = conn.execute("SELECT cert FROM logbook.logbook_root_certs WHERE signer = ?", (signer_hex,)).fetchone()
    except sqlite3.Error:
        return None
    if r is None:
        return None
    try:
        return json.loads(_row(r, ("cert",))["cert"])
    except Exception:
        return None


def root_check(conn: Any, signer_hex: str, decl: dict) -> tuple[bool, str]:
    """(Ok, why) for a key entry that names a root: the logbook has
    the certificate, it is the one the entry names, it is for this key,
    and the root's three signatures check."""
    cert = root_certificate(conn, signer_hex)
    if cert is None:
        return False, "the certificate the key entry names is not in the logbook"
    return root_sign.check(cert, signer_hex, fingerprint(signer_hex, decl["pub"]),
                           decl["root"], decl["root_cert_sha256"])


def counts(conn: Any, signer_hex: str) -> dict:
    """For status lines: how the signer's entries are signed."""
    d = declaration(conn, signer_hex)
    out = {"post_quantum": d is not None, "since_event": d["id"] if d else None, "both": 0, "ed25519_only": 0,
           "root": d["root"] if d else None}
    try:
        total = conn.execute("SELECT COUNT(*) FROM logbook.logbook_events WHERE signer = ?",
                             (signer_hex,)).fetchone()[0]
        if d is None:
            out["ed25519_only"] = int(total)
        else:
            before = conn.execute("SELECT COUNT(*) FROM logbook.logbook_events WHERE signer = ? AND id < ?",
                                  (signer_hex, d["id"])).fetchone()[0]
            out["ed25519_only"], out["both"] = int(before), int(total) - int(before)
    except sqlite3.Error:
        pass
    return out


# ---------------------------------------------------------------- for exports
def key_entry(conn: Any, signer_hex: str) -> dict | None:
    """The signer's key entry as a kit or bundle carries it: the entry's
    envelope and its ML-DSA-87 signature (base64), or None."""
    d = declaration(conn, signer_hex)
    if d is None:
        return None
    from app import logbook
    r = conn.execute(
        "SELECT id, ts, kind, payload_json, signer, prev_hash, signature, client_event_id, "
        "timestamp_unix_seconds FROM logbook.logbook_events WHERE id = ?", (d["id"],)).fetchone()
    names = ("id", "ts", "kind", "payload_json", "signer", "prev_hash", "signature", "client_event_id",
             "timestamp_unix_seconds")
    env = logbook._reconstruct_envelope_from_row(_row(r, names))
    sig = signature_for(conn, d["id"])
    return {"entry": env, "signature": base64.b64encode(sig).decode("ascii") if sig else None,
            "entry_number": d["id"]}


def export_block(conn: Any, event_id: int, signer_hex: str) -> dict | None:
    """What a single exported entry carries beside it (a Studio kit's
    release.json): its ML-DSA-87 signature and the signer's key entry.
    None when the signer has no key entry at or before the entry."""
    d = declaration(conn, signer_hex)
    if d is None or int(event_id) < d["id"]:
        return None
    sig = signature_for(conn, event_id)
    ke = key_entry(conn, signer_hex)
    out = {"alg": ALG, "signature": base64.b64encode(sig).decode("ascii") if sig else None,
           "key_entry": ke["entry"] if ke else None,
           "key_entry_number": d["id"],
           "key_entry_signature": ke["signature"] if ke else None,
           "fingerprint": fingerprint(signer_hex, d["pub"]) if d["pub"] else None}
    if d["root"]:                                               # With the root's certificate
        out["root_certificate"] = root_certificate(conn, signer_hex)
    return out


def signature_lines(conn: Any, rows: list) -> list:
    """For a package of entries: one canonical JSON line per entry that
    has a post-quantum signature: {"alg", "entry_sha256", "sig"}. rows are
    logbook rows (with id) in the order they are exported."""
    from app import logbook
    from app.canonical import canonicalize
    out = []
    for row in rows:
        sig = signature_for(conn, row["id"])
        if sig is None:
            continue
        env = logbook._reconstruct_envelope_from_row(row)
        out.append(canonicalize({"alg": ALG, "entry_sha256": hashlib.sha256(canonicalize(env)).hexdigest(),
                                 "sig": base64.b64encode(sig).decode("ascii")}).decode("utf-8"))
    return out


def bundle_files(conn: Any, rows: list) -> tuple[dict, int]:
    """For a bundle of entries (a Helm voyage): ({"pq/signatures.jsonl",
    "pq/keys.jsonl"}, how many entries carry a signature), or ({}, 0) when
    none does. keys.jsonl holds each signer's key entry and its ML-DSA-87
    signature, one canonical JSON line per signer."""
    from app.canonical import canonicalize
    lines = signature_lines(conn, rows)
    if not lines:
        return {}, 0
    keys, seen = [], set()
    for row in rows:
        if row["signer"] in seen:
            continue
        seen.add(row["signer"])
        ke = key_entry(conn, row["signer"])
        if ke is not None and ke["signature"]:
            keys.append(canonicalize({"entry": ke["entry"], "signature": ke["signature"]}).decode("utf-8"))
    files = {"pq/signatures.jsonl": "\n".join(lines) + "\n", "pq/keys.jsonl": "\n".join(keys) + "\n"}
    roots = root_lines(conn, rows)
    if roots:
        files["pq/roots.jsonl"] = "\n".join(roots) + "\n"
    return files, len(lines)


def root_lines(conn: Any, rows: list) -> list:
    """For a package of entries: the device certificate of each
    signer among them whose key entry names a root, one canonical JSON
    line each."""
    out, seen = [], set()
    for row in rows:
        signer = row["signer"]
        if signer in seen:
            continue
        seen.add(signer)
        d = declaration(conn, signer)
        if d is None or not d["root"]:
            continue
        cert = root_certificate(conn, signer)
        if cert is not None:
            out.append(root_sign.certificate_bytes(cert).decode("utf-8"))
    return out


def plain_verifier_source() -> str:
    """app/mldsa_verify.py as text, for a package that carries its own
    checker (the proof package's mldsa87_verify.py)."""
    from pathlib import Path
    return Path(mldsa_verify.__file__).read_text(encoding="ascii")


def slh_verifier_source() -> str:
    """app/slhdsa_verify.py as text (the proof package's
    slhdsa_verify.py, for the root's SLH-DSA signature)."""
    from pathlib import Path
    from app import slhdsa_verify
    return Path(slhdsa_verify.__file__).read_text(encoding="ascii")


def b64(data: bytes) -> str:
    return base64.b64encode(bytes(data)).decode("ascii")


def sign_manifest(signer: Any, manifest_bytes: bytes) -> bytes | None:
    """An ML-DSA-87 signature over a bundle's manifest, or None for a
    signer without a post-quantum key."""
    pq = getattr(signer, "pq", None)
    if pq is None:
        return None
    return pq.sign(MANIFEST_DOMAIN + bytes(manifest_bytes))


# ---------------------------------------------------------------- what this device has
def device_status(device_index: int = 0, ks: Any = None, just_made: bool = False) -> dict:
    """How this device's key signs, in words a page can show. The identity
    (both public keys, hashed) is given while the key is open, or with
    just_made right after this process stored the key. "certified"
    says whether the key has a certificate from its home's root (while
    the key is locked: only that the device holds one; while it is open:
    what the logbook's key entry says, where it has been read), and
    "root" is that root's identity (given when the identity is).
    "message_key" says whether the device has a message key
    (app/msg_seal.py), "messages" says it in words, and "message_key_id"
    is that key's id (given when the identity is)."""
    lib_ok, lib_why = library()
    msg_ok, msg_why = msg_seal.library()
    out: dict = {"post_quantum": False, "alg": None, "text": TEXT_CLASSICAL, "library": lib_ok, "note": "",
                 "certified": False, "root_text": root_sign.TEXT,
                 "message_key": False, "message_text": msg_seal.ALG, "messages": ""}
    try:
        if ks is None:
            from app import keystore
            ks = keystore.get_keystore(backend="file")
        from app import keys
        has_key = bool(ks.exists(keys.ks_name_for_device(device_index, keys.PURPOSE_SIGNING)))
        has_pq = bool(ks.exists(slot_name(device_index)))
        has_cert = _cert_has(ks, device_index)
        has_msg = bool(ks.exists(msg_seal.slot_name(device_index)))
    except Exception:
        return out
    if has_key and has_pq:
        out.update(post_quantum=True, alg=ALG, text=TEXT_BOTH, certified=has_cert, message_key=has_msg)
        if not has_msg and not msg_ok:
            out["messages"] = ("This key has no message key, so nothing can be sealed to this device, and one "
                               "cannot be made here: " + msg_why + ".")
        elif not has_msg:
            out["messages"] = ("This key has no message key (it was made before sealed messages), so nothing can be "
                               "sealed to this device. Replace the signing key to get one.")
        elif not msg_ok:
            out["messages"] = "This device has a message key and cannot use it here: " + msg_why + "."
        else:
            out["messages"] = "Other devices can seal messages to this one (" + msg_seal.ALG + ")."
            open_hex = _BY_DEVICE.get(int(device_index))
            if open_hex and open_hex in _MSG:
                out["message_key_id"] = _MSG[open_hex].key_id
            elif open_hex and _MSG_PROBLEM.get(open_hex):
                out["messages"] = ("This device's message key cannot be used: %s Sealed messages wait until it can."
                                   % _MSG_PROBLEM[open_hex])
            elif just_made and (_COMMITTED.get(int(device_index)) or {}).get("message_key_id"):
                out["message_key_id"] = _COMMITTED[int(device_index)]["message_key_id"]
        if not lib_ok:
            out["note"] = "Nothing can be signed here: " + lib_why + "."
        else:
            pub_hex = _BY_DEVICE.get(int(device_index))      # known while the key is open
            signer = _LOADED.get(pub_hex) if pub_hex else None
            made = _COMMITTED.get(int(device_index)) if just_made else None
            if signer is not None:
                out["fingerprint"] = fingerprint(pub_hex, signer.public_bytes)
                said = _ROOT_SAID.get(pub_hex)                  # what the logbook's key entry names, when read
                if said:
                    out.update(certified=True, root=said)
                elif said is None and signer.root_cert is not None:
                    out["root"] = root_sign.root_identity_of(signer.root_cert)
                elif said == "":
                    out["certified"] = False
                    if has_cert:
                        out["note"] = ("The logbook's entry for this key was made before root certificates and "
                                       "names no root, so what this device exports carries no certificate.")
                elif signer.root_problem:
                    out["certified"] = False
                    out["note"] = ("This device's root certificate cannot be used: %s. Recovering the device key "
                                   "from its 24 words makes it again." % signer.root_problem)
            elif made:
                out["fingerprint"] = made["fingerprint"]
                if made.get("root"):
                    out["root"] = made["root"]
            if not out["certified"] and not out["note"]:
                out["note"] = "This key has no certificate from its home's root: it was made before root certificates."
    elif has_key:
        out["note"] = ("This device's signing key was made before post-quantum signing. A key made now also signs "
                       "with ML-DSA-87, and your 24 words' root certifies it: replace the signing key to get one."
                       if lib_ok else
                       "A signing key made here now would also be Ed25519 only: " + lib_why + ".")
        out["messages"] = "Messages to and from this device are signed with Ed25519 and are not sealed."
    else:
        out["text"] = TEXT_BOTH if lib_ok else TEXT_CLASSICAL
        out["note"] = ("The signing key you create will sign every entry twice: Ed25519 and ML-DSA-87. Your 24 "
                       "words also certify it as yours, with three signatures." if lib_ok
                       else "The signing key you create here will be Ed25519 only: " + lib_why + ".")
        if lib_ok:
            out["messages"] = ("It will also have a message key (" + msg_seal.ALG + "), so other devices can seal "
                               "messages to it." if msg_ok else "It will have no message key: " + msg_why + ".")
    return out
