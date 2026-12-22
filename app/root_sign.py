"""A home's root identity: three keys from the 24 words, used once
per device key, never stored.

The 24 words are a home's root. When a device key that signs with both
Ed25519 and ML-DSA-87 is made (app/pq_sign.py), the same 24 words also
give a ROOT of three signing keys:

    Ed25519               the SLIP-0010 key at m/HOME'/2147483647'/0'
    ML-DSA-87             FIPS 204; seed = HKDF-SHA512 over the key at
                          m/HOME'/2147483647'/4'
    SLH-DSA-SHA2-256s     FIPS 205, hash-based; its three seeds =
                          HKDF-SHA512 over the key at m/HOME'/2147483647'/6'

HOME is the number app/keys.py uses for every key of a home
(HOME_COIN_TYPE). 2147483647 is the root's own place in the key tree; no
device has that index. The SLIP-0010 steps are done here with the
standard library (HMAC-SHA512), the same steps app/keys.py takes for a
device key through bip-utils, so finding the root's keys needs nothing
outside the standard library.
HKDF-SHA512 is RFC 5869 with the salt b"HOM3" and the info strings
ML_DSA_INFO and SLH_DSA_INFO below; the SLH-DSA key takes 96 bytes of
it: SK.seed, SK.prf, PK.seed, 32 each.

While the words are in memory at the ceremony, the root signs one
statement, the DEVICE CERTIFICATE: "this root says device <index>, with
this Ed25519 key and this identity, is one of its devices". All three
keys sign it and all three signatures must check. Then the root's private
keys are dropped. They are not written anywhere; the same words make them
again.

Why three. Each stands on different mathematics: a curve, a lattice, a
hash function. To forge a certificate someone has to break all three.
SLH-DSA is the conservative one: it needs nothing but SHA-2, which the
logbook already rests on.

What it is for. A home has one root identity (a fingerprint of the three
public keys) for every device made from its 24 words. Published once, it
lets anyone check that a device key belongs to that home: the proof
package, the Helm bundle and a Studio kit carry the certificate, and
their checkers verify it and show the root identity. The device keeps
its certificate beside its key files (data/device-<i>-5-v1.cert: the
certificate as canonical JSON, a plain file, since it holds nothing
secret and is checked whenever it is read) and the logbook keeps it
beside the key's pq-key/v1 entry, which names the root and the
certificate's SHA-256.

What this is not, said plainly.
  * An older device key has no certificate, and neither has an
    Ed25519-only key (made where the cryptography package cannot do
    ML-DSA). The checkers say that such a key names no root.
  * The certificate says a device key belongs to a root. It does not sign
    the device's entries; the device's own two keys do that.
  * It does not say who holds the root. The holder publishes the root
    identity somewhere that is clearly theirs, and others match it.
  * The three root keys come from the same 24 words. Three algorithms
    guard against one of them being broken, not against the words
    getting out: whoever has the words has the root.
  * A new set of 24 words is a new root.
  * A certificate has no end date, and the root cannot take one back:
    there is no revocation. A key that is replaced is recorded as
    before, by the old key's own handoff entry in the logbook.
  * "ML-DSA-87" and "SLH-DSA-SHA2-256s" name the algorithms of FIPS 204
    and FIPS 205. HOM3 is not a validated module: no laboratory has
    tested it against those standards. The SLH-DSA code is HOM3's own
    (app/slhdsa_sign.py, app/slhdsa_verify.py), held against OpenSSL
    3.5's.

The certificate, to the byte.
  statement    {"v": 1, "what": "HOM3 device certificate",
                "root": {"ed25519": hex, "ml_dsa_87": base64,
                         "slh_dsa_sha2_256s": hex},
                "root_identity": hex,
                "device": {"index": n, "ed25519": hex, "identity": hex},
                "made_unix": n}
  signed       each key signs b"HOM3 device certificate v1\\n" + the
               statement as canonical JSON (app/canonical.py); ML-DSA-87
               and SLH-DSA with an empty context string
  certificate  {"statement": ..., "signatures": {"ed25519": hex,
                "ml_dsa_87": base64, "slh_dsa_sha2_256s": base64}}
  identity     lowercase hex of SHA-256(b"HOM3 root identity v1\\n" +
               Ed25519 public key + b"ML-DSA-87\\n" + ML-DSA-87 public key
               + b"SLH-DSA-SHA2-256s\\n" + SLH-DSA public key)
  its SHA-256  of the certificate as canonical JSON

ASCII-only.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import struct
import time
from typing import Any

from app import mldsa_verify, slhdsa_verify

ROOT_INDEX = 0x7FFFFFFF                       # the root's place: m/HOME'/2147483647'/<purpose>'
PURPOSE_ED25519, PURPOSE_ML_DSA, PURPOSE_SLH_DSA = 0, 4, 6
ALGS = ("Ed25519", "ML-DSA-87", "SLH-DSA-SHA2-256s")
TEXT = "Ed25519 + ML-DSA-87 + SLH-DSA-SHA2-256s"
WHAT = "HOM3 device certificate"
CERT_DOMAIN = b"HOM3 device certificate v1\n"
IDENTITY_DOMAIN = b"HOM3 root identity v1\n"
ML_DSA_INFO = b"HOM3 ML-DSA-87 root signing key v1"
SLH_DSA_INFO = b"HOM3 SLH-DSA-SHA2-256s root signing key v1"
SLOT_PURPOSE = 5                              # the name device/<i>/5/v1 (file device-<i>-5-v1.cert): the certificate
MAX_CERT_BYTES = 200000                       # a certificate is about 50,000


class RootError(RuntimeError):
    """A root certificate could not be made or used. The message says why."""


def _slip10(seed: bytes, indices: tuple) -> bytes:
    """SLIP-0010 for Ed25519 with the standard library: the 32-byte key
    at m/i0'/i1'/... (every step hardened, as Ed25519 requires)."""
    i = hmac.new(b"ed25519 seed", bytes(seed), hashlib.sha512).digest()
    key, chain = i[:32], i[32:]
    for index in indices:
        i = hmac.new(chain, b"\x00" + key + struct.pack(">I", int(index) | 0x80000000), hashlib.sha512).digest()
        key, chain = i[:32], i[32:]
    return key


def path_key(master_seed: bytes, purpose: int) -> bytes:
    """The 32-byte SLIP-0010 Ed25519 key at m/HOME'/2147483647'/<purpose>'."""
    from app.keys import HOME_COIN_TYPE
    return _slip10(master_seed, (HOME_COIN_TYPE, ROOT_INDEX, int(purpose)))


def path(purpose: int) -> str:
    from app.keys import derivation_path
    return derivation_path(ROOT_INDEX, int(purpose))


def _hkdf(ikm: bytes, info: bytes, length: int) -> bytes:
    """HKDF-SHA512 (RFC 5869) with the salt b"HOM3"."""
    prk = hmac.new(b"HOM3", ikm, hashlib.sha512).digest()
    out, block, count = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes((count,)), hashlib.sha512).digest()
        out += block
        count += 1
    return out[:length]


def _canon(obj: Any) -> bytes:
    from app.canonical import canonicalize
    return canonicalize(obj)


def _b64(data: bytes) -> str:
    return base64.b64encode(bytes(data)).decode("ascii")


def _unb64(text: Any, what: str) -> bytes:
    if not isinstance(text, str) or not text:
        raise ValueError("%s is missing" % what)
    return base64.b64decode(text.encode("ascii"), validate=True)


def identity(ed25519_pub: bytes, ml_dsa_pub: bytes, slh_dsa_pub: bytes) -> str:
    """The root identity: one fingerprint over the three public keys."""
    return hashlib.sha256(IDENTITY_DOMAIN + bytes(ed25519_pub) + b"ML-DSA-87\n" + bytes(ml_dsa_pub)
                          + b"SLH-DSA-SHA2-256s\n" + bytes(slh_dsa_pub)).hexdigest()


def slot_name(device_index: int) -> str:
    return "device/%d/%d/v1" % (int(device_index), SLOT_PURPOSE)


def _ml_dsa_verify(pub: bytes, message: bytes, signature: bytes) -> bool:
    """With the cryptography package where it knows ML-DSA, else in plain Python."""
    try:
        from cryptography.hazmat.primitives.asymmetric import mldsa
        key = mldsa.MLDSA87PublicKey.from_public_bytes(pub)
    except Exception:
        return bool(mldsa_verify.verify(pub, message, signature))
    try:
        key.verify(signature, message)
        return True
    except Exception:
        return False


def _ed25519_verify(pub: bytes, message: bytes, signature: bytes) -> bool:
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        Ed25519PublicKey.from_public_bytes(pub).verify(signature, message)
        return True
    except Exception:
        return False


def certify(master_seed: bytes, device_index: int, device_ed25519_pub: bytes,
            device_identity: str, now: int | None = None) -> dict:
    """Make the root's three keys from the master seed, sign the device
    certificate with each, check all three, and return the certificate.
    The root's private keys do not leave this function. Raises RootError
    (or SlhError) and returns nothing if anything is off."""
    from cryptography.hazmat.primitives.asymmetric import mldsa
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app import slhdsa_sign
    ed_key = Ed25519PrivateKey.from_private_bytes(path_key(master_seed, PURPOSE_ED25519))
    ed_pub = ed_key.public_key().public_bytes_raw()
    ml_key = mldsa.MLDSA87PrivateKey.from_seed_bytes(
        _hkdf(path_key(master_seed, PURPOSE_ML_DSA), ML_DSA_INFO, 32))
    ml_public = ml_key.public_key()
    raw = getattr(ml_public, "public_bytes_raw", None)
    if raw is not None:
        ml_pub = raw()
    else:
        from cryptography.hazmat.primitives import serialization as ser
        ml_pub = ml_public.public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
    seeds = _hkdf(path_key(master_seed, PURPOSE_SLH_DSA), SLH_DSA_INFO, 3 * slhdsa_sign.SEED_BYTES)
    n = slhdsa_sign.SEED_BYTES
    slh_sk, slh_pub = slhdsa_sign.keygen(seeds[:n], seeds[n:2 * n], seeds[2 * n:])
    statement = {
        "v": 1,
        "what": WHAT,
        "root": {"ed25519": ed_pub.hex(), "ml_dsa_87": _b64(ml_pub), "slh_dsa_sha2_256s": slh_pub.hex()},
        "root_identity": identity(ed_pub, ml_pub, slh_pub),
        "device": {"index": int(device_index), "ed25519": bytes(device_ed25519_pub).hex(),
                   "identity": str(device_identity)},
        "made_unix": int(time.time() if now is None else now),
    }
    message = CERT_DOMAIN + _canon(statement)
    cert = {"statement": statement,
            "signatures": {"ed25519": ed_key.sign(message).hex(),
                           "ml_dsa_87": _b64(ml_key.sign(message)),
                           "slh_dsa_sha2_256s": _b64(slhdsa_sign.sign(slh_sk, message))}}
    ok, why = verify_certificate(cert)
    if not ok:
        raise RootError("the root certificate just made does not check (%s); nothing was stored" % why)
    return cert


def certificate_bytes(cert: dict) -> bytes:
    return _canon(cert)


def certificate_sha256(cert: dict) -> str:
    return hashlib.sha256(certificate_bytes(cert)).hexdigest()


def verify_certificate(cert: Any) -> tuple[bool, str]:
    """(ok, why): the certificate is well formed, its root identity is the
    fingerprint of its three public keys, and all three signatures check."""
    try:
        if not isinstance(cert, dict) or sorted(cert) != ["signatures", "statement"]:
            return False, "it is not a certificate"
        st, sigs = cert["statement"], cert["signatures"]
        if not isinstance(st, dict) or not isinstance(sigs, dict):
            return False, "it is not a certificate"
        if st.get("v") != 1 or st.get("what") != WHAT:
            return False, "it is not a HOM3 device certificate, version 1"
        root, device = st.get("root"), st.get("device")
        if (not isinstance(root, dict) or sorted(root) != ["ed25519", "ml_dsa_87", "slh_dsa_sha2_256s"]
                or not isinstance(device, dict) or sorted(device) != ["ed25519", "identity", "index"]
                or sorted(sigs) != ["ed25519", "ml_dsa_87", "slh_dsa_sha2_256s"]):
            return False, "it does not name three root keys, a device and three signatures"
        ed_pub = bytes.fromhex(root["ed25519"])
        ml_pub = _unb64(root["ml_dsa_87"], "the root's ML-DSA-87 key")
        slh_pub = bytes.fromhex(root["slh_dsa_sha2_256s"])
        if (len(ed_pub) != 32 or len(ml_pub) != mldsa_verify.PUBLIC_KEY_BYTES
                or len(slh_pub) != slhdsa_verify.PUBLIC_KEY_BYTES):
            return False, "a root key has the wrong length"
        if st.get("root_identity") != identity(ed_pub, ml_pub, slh_pub):
            return False, "its root identity is not the fingerprint of its three keys"
        if (not isinstance(device["index"], int) or len(bytes.fromhex(device["ed25519"])) != 32
                or len(bytes.fromhex(device["identity"])) != 32):
            return False, "it does not name a device key and identity"
        message = CERT_DOMAIN + _canon(st)
        if not _ed25519_verify(ed_pub, message, bytes.fromhex(sigs["ed25519"])):
            return False, "the root's Ed25519 signature does not check"
        if not _ml_dsa_verify(ml_pub, message, _unb64(sigs["ml_dsa_87"], "the ML-DSA-87 signature")):
            return False, "the root's ML-DSA-87 signature does not check"
        if not slhdsa_verify.verify(slh_pub, message, _unb64(sigs["slh_dsa_sha2_256s"], "the SLH-DSA signature")):
            return False, "the root's SLH-DSA-SHA2-256s signature does not check"
        return True, ""
    except Exception as exc:
        return False, "it cannot be read (%s)" % type(exc).__name__


def check(cert: Any, device_ed25519_hex: str, device_identity: str,
          root_identity: str | None = None, sha256_hex: str | None = None) -> tuple[bool, str]:
    """(ok, why): a certificate that checks (verify_certificate) AND is for
    this device key and identity, and, where given, is the certificate
    with this SHA-256 from the root with this identity."""
    ok, why = verify_certificate(cert)
    if not ok:
        return False, why
    st = cert["statement"]
    if st["device"]["ed25519"] != str(device_ed25519_hex) or st["device"]["identity"] != str(device_identity):
        return False, "it is for another device key"
    if root_identity is not None and st["root_identity"] != root_identity:
        return False, "it is from another root"
    if sha256_hex is not None and certificate_sha256(cert) != sha256_hex:
        return False, "it is not the certificate the key entry names"
    return True, ""


def root_identity_of(cert: Any) -> str | None:
    try:
        return str(cert["statement"]["root_identity"])
    except Exception:
        return None


def from_bytes(blob: bytes) -> dict:
    """A certificate from its canonical JSON bytes (what the device keeps;
    certificate_bytes is the other way). Not checked here."""
    import json
    blob = bytes(blob)
    if len(blob) > MAX_CERT_BYTES:
        raise RootError("what is stored as this device's root certificate is not one")
    try:
        cert = json.loads(blob.decode("utf-8"))
    except Exception:
        raise RootError("what is stored as this device's root certificate cannot be read")
    if not isinstance(cert, dict):
        raise RootError("what is stored as this device's root certificate is not one")
    return cert
