"""Sealed messages: ML-KEM-1024 with ECDH P-384, so that what one
HOM3 sends another can be read only by the device it is sent to, now and
after large quantum computers exist.

Why. A message that is only signed travels in the clear, and one sealed
with X25519 or any other elliptic-curve exchange can be recorded today
and opened later by a large enough quantum computer. ML-KEM (FIPS 203) is
NIST's post-quantum key-encapsulation standard; ML-KEM-1024 is its
largest parameter set, the one NSA's CNSA 2.0 names. HOM3 uses it
together with ECDH on P-384: both shared secrets go into the message's
key, so someone who breaks one of the two has not opened the message.

What is made, and when.
  * The message key. Wherever app/keys.py makes a device's signing keys
    from the 24 words (the terminal ceremony, the in-app ceremony,
    recovery, a replacement), app/pq_sign.py also has this module derive
    the device's message key at m/HOME'/<device>'/1' (the number
    app/keys.py has always kept for the device's encryption key): an
    ML-KEM-1024 key and a P-384 key, each from its own HKDF label. They
    are stored beside the signing keys under the same PIN, with the
    Ed25519 public key they belong to. The same words give the same key.
  * A seal. For each message: a fresh ML-KEM-1024 encapsulation to the
    receiver's key and a fresh P-384 key pair. HKDF-SHA-384 over the two
    shared secrets, bound to both ciphertexts, both of the receiver's
    public keys and the caller's context, gives a key that is used once,
    with AES-256-GCM. What the caller passes as context (who sends, who
    receives, which message) must be the same to open it, so a seal
    cannot be lifted into another message.

Who signs a sealed message, and how a receiver comes to trust a sender's
keys, is not here: app/contact_card.py and app/sealed_comms.py.

What this is not, said plainly.
  * An older device key has no message key. Nothing can be
    sealed to it; device_status() in app/pq_sign.py says which this
    device has.
  * The message key does not change from message to message. Whoever
    later gets a device's message key (its key file with the PIN, or the
    24 words) can open every message that was sealed to it and that they
    kept. The sender's side of each seal is thrown away, so a sender's
    keys open nothing.
  * A seal hides what a message says. It does not hide that a message
    was sent, when, how long it is, or between which devices.
  * It needs `cryptography` 48 or newer (ML-KEM through OpenSSL 3.5+).
    Where the package cannot do ML-KEM, a device key made there has no
    message key, and a device that has one cannot open or seal until the
    package can. Sealing and opening are never done in plain Python.
  * The package also offers a one-call HPKE suite for these two
    algorithms. HOM3 does not use it: that suite follows Internet-Drafts
    that are still changing (draft-ietf-hpke-pq), so an update of the
    package could change its bytes, and a message sealed before could
    not be opened after. The seal here is made of the finished
    standards' parts only, and every byte is written out below.
  * HOM3 is not a validated module: no laboratory has tested it against
    those standards.

Formats, to the byte (for the other tracks).
  key         from the 32-byte SLIP-0010 private key k at
              m/HOME'/<i>'/1':
              ML-KEM-1024 seed (d || z, 64 bytes) = HKDF-SHA512(salt
              b"HOM3", info b"HOM3 ML-KEM-1024 device message key v1",
              64 bytes) over k; the key is FIPS 203's key generation
              from that seed.
              P-384 private key = (t mod (n - 1)) + 1, where t is the
              big-endian number HKDF-SHA512(salt b"HOM3", info b"HOM3
              P-384 device message key v1", 72 bytes) over k, and n is
              the order of P-384.
  public key  the ML-KEM-1024 encapsulation key (1,568 bytes) and the
              P-384 point, uncompressed (97 bytes: 0x04, X, Y).
  key id      lowercase hex of SHA-256(b"HOM3 message key v1\\n" + the
              encapsulation key + the point).
  key slot    keystore name device/<i>/1/v1, under the device PIN:
              b"ML-KEM-1024+P-384\\x00" + the Ed25519 public key (32
              bytes) + the ML-KEM-1024 seed (64) + the P-384 private key
              (48, big-endian).
  seal        input: the receiver's public key (ek, Q), the plaintext,
              and context bytes A.
              (K1, c) = ML-KEM-1024.Encaps(ek)       c is 1,568 bytes
              e = a new P-384 key, E = its point (97 bytes, uncompressed)
              K2 = the X coordinate of e * Q         48 bytes
              T  = SHA-384(c || E || ek || Q)
              okm = HKDF-SHA-384(salt b"HOM3 sealed message v1",
                    input K1 || K2, info b"HOM3 sealed message v1 key"
                    || T || SHA-384(A), 44 bytes)
              key = okm[0:32], nonce = okm[32:44]
              ct = AES-256-GCM(key, nonce, plaintext, associated data A)
                   (the ciphertext with its 16-byte tag)
              output: enc = c || E (1,665 bytes), and ct.

ASCII-only.
"""
from __future__ import annotations

import hashlib
import threading
from typing import Any

ALG = "ML-KEM-1024 + P-384"
SUITE = "ML-KEM-1024 + ECDH P-384, HKDF-SHA-384, AES-256-GCM"
PURPOSE = 1                                   # m/HOME'/<device>'/1'
NEEDS = "48"
MLKEM_INFO = b"HOM3 ML-KEM-1024 device message key v1"
P384_INFO = b"HOM3 P-384 device message key v1"
MEMBER_MLKEM_INFO = b"HOM3 ML-KEM-1024 comms member key v1"
MEMBER_P384_INFO = b"HOM3 P-384 comms member key v1"
SLOT_LABEL = b"ML-KEM-1024+P-384\x00"         # then the Ed25519 public key (32), the ML-KEM seed (64), the P-384 key (48)
KEY_ID_DOMAIN = b"HOM3 message key v1\n"
SEAL_SALT = b"HOM3 sealed message v1"
SEAL_INFO = b"HOM3 sealed message v1 key"

EK_BYTES = 1568                               # ML-KEM-1024 encapsulation key
KEM_CT_BYTES = 1568                           # ML-KEM-1024 ciphertext
POINT_BYTES = 97                              # P-384 point, uncompressed
ENC_BYTES = KEM_CT_BYTES + POINT_BYTES        # 1,665
TAG_BYTES = 16
SEED_BYTES = 64
SCALAR_BYTES = 48
P384_ORDER = int("ffffffffffffffffffffffffffffffffffffffffffffffffc7634d81f4372ddf"
                 "581a0db248b0a77aecec196accc52973", 16)
_Q = 3329                                     # ML-KEM's modulus


class SealError(RuntimeError):
    """A message could not be sealed or opened, or a message key cannot
    be used. The reason is the text."""


# ---------------------------------------------------------------- the library
_LIB: Any = None
_LOCK = threading.Lock()


def _package_version() -> str:
    try:
        import cryptography
        return str(cryptography.__version__)
    except Exception:
        return "not installed"


def library() -> tuple[bool, str]:
    """(True, "") when this `cryptography` makes ML-KEM-1024 keys from a
    seed, seals and opens; else (False, why). Tried once."""
    global _LIB
    with _LOCK:
        if _LIB is None:
            try:
                key = MessageKey(bytes(range(SEED_BYTES)), (7).to_bytes(SCALAR_BYTES, "big"), _probe=True)
                enc, ct = _seal(key.public, b"HOM3 probe", b"probe")
                if len(enc) != ENC_BYTES or len(ct) != len(b"HOM3 probe") + TAG_BYTES:
                    raise ValueError("unexpected sizes")
                if key._open(enc, ct, b"probe") != b"HOM3 probe":
                    raise ValueError("a sealed message did not open")
                try:
                    key._open(enc, ct, b"probf")
                except SealError:
                    pass
                else:
                    raise ValueError("a seal opened under another context")
                _LIB = (True, "")
            except Exception as exc:
                _LIB = (False, "the cryptography package here (%s) cannot do ML-KEM; it needs %s or newer, "
                               "with OpenSSL 3.5 or newer (%s)" % (_package_version(), NEEDS, type(exc).__name__))
        return _LIB


def _need_library() -> None:
    ok, why = library()
    if not ok:
        raise SealError(why)


# ---------------------------------------------------------------- keys
def _hkdf512(ikm: bytes, info: bytes, length: int) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(algorithm=hashes.SHA512(), length=length, salt=b"HOM3", info=info).derive(bytes(ikm))


def seeds_from_secret(secret32: bytes, mlkem_info: bytes = MLKEM_INFO, p384_info: bytes = P384_INFO) -> tuple:
    """(the ML-KEM-1024 seed, the P-384 private key as 48 bytes) from a
    32-byte secret: for a device, the SLIP-0010 key at m/HOME'/<i>'/1'."""
    if len(secret32) != 32:
        raise SealError("a message key is made from a 32-byte secret")
    seed = _hkdf512(secret32, mlkem_info, SEED_BYTES)
    t = int.from_bytes(_hkdf512(secret32, p384_info, 72), "big")
    scalar = (t % (P384_ORDER - 1)) + 1
    return seed, scalar.to_bytes(SCALAR_BYTES, "big")


def _ek_in_range(ek: bytes) -> bool:
    """FIPS 203's check of an encapsulation key: every 12-bit number in
    it is below the modulus (the last 32 bytes are a seed, any value)."""
    body = ek[:EK_BYTES - 32]
    for i in range(0, len(body), 3):
        b0, b1, b2 = body[i], body[i + 1], body[i + 2]
        if (b0 | ((b1 & 0x0F) << 8)) >= _Q or ((b1 >> 4) | (b2 << 4)) >= _Q:
            return False
    return True


class PublicKey:
    """A device's (or a member's) public message key: what a sender needs
    to seal to it. Checked when made: the right sizes, an encapsulation
    key FIPS 203 accepts, a point on P-384 in uncompressed form."""

    def __init__(self, ek: bytes, point: bytes):
        ek, point = bytes(ek), bytes(point)
        if len(ek) != EK_BYTES:
            raise SealError("an ML-KEM-1024 public key is %d bytes" % EK_BYTES)
        if len(point) != POINT_BYTES or point[0] != 4:
            raise SealError("a P-384 public key is %d bytes, uncompressed" % POINT_BYTES)
        if not _ek_in_range(ek):
            raise SealError("the ML-KEM-1024 public key is not a valid one")
        self.ek, self.point = ek, point
        self._kem = self._ec = None

    @property
    def key_id(self) -> str:
        return hashlib.sha256(KEY_ID_DOMAIN + self.ek + self.point).hexdigest()

    def _objects(self) -> tuple:
        if self._kem is None:
            try:
                from cryptography.hazmat.primitives.asymmetric import ec, mlkem
                kem = mlkem.MLKEM1024PublicKey.from_public_bytes(self.ek)
                pt = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP384R1(), self.point)
            except Exception:
                raise SealError("the public message key is not a valid one")
            self._kem, self._ec = kem, pt
        return self._kem, self._ec

    def __eq__(self, other: Any) -> bool:
        return isinstance(other, PublicKey) and other.ek == self.ek and other.point == self.point

    def __hash__(self) -> int:
        return hash((self.ek, self.point))


class MessageKey:
    """A private message key (made by the package; never plain Python)."""

    alg = ALG

    def __init__(self, mlkem_seed: bytes, p384_scalar: bytes, _probe: bool = False):
        if not _probe:
            _need_library()
        if len(mlkem_seed) != SEED_BYTES or len(p384_scalar) != SCALAR_BYTES:
            raise SealError("a message key is a %d-byte ML-KEM seed and a %d-byte P-384 key"
                            % (SEED_BYTES, SCALAR_BYTES))
        d = int.from_bytes(p384_scalar, "big")
        if not 1 <= d < P384_ORDER:
            raise SealError("the P-384 key is out of range")
        from cryptography.hazmat.primitives import serialization as ser
        from cryptography.hazmat.primitives.asymmetric import ec, mlkem
        self._kem = mlkem.MLKEM1024PrivateKey.from_seed_bytes(bytes(mlkem_seed))
        self._ec = ec.derive_private_key(d, ec.SECP384R1())
        self.public = PublicKey(
            self._kem.public_key().public_bytes_raw(),
            self._ec.public_key().public_bytes(ser.Encoding.X962, ser.PublicFormat.UncompressedPoint))
        self.key_id = self.public.key_id

    def _open(self, enc: bytes, ct: bytes, aad: bytes) -> bytes:
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        enc, ct, aad = bytes(enc), bytes(ct), bytes(aad)
        if len(enc) != ENC_BYTES or len(ct) < TAG_BYTES:
            raise SealError("the sealed message is not in the form HOM3 writes")
        c, point = enc[:KEM_CT_BYTES], enc[KEM_CT_BYTES:]
        try:
            if point[0] != 4:
                raise ValueError("the point is not uncompressed")
            eph = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP384R1(), point)
            k1 = self._kem.decapsulate(c)
            k2 = self._ec.exchange(ec.ECDH(), eph)
            key, nonce = _key_and_nonce(k1, k2, c, point, self.public, aad)
            return AESGCM(key).decrypt(nonce, ct, aad)
        except Exception:
            raise SealError("the message does not open with this key (it was sealed to another key, for another "
                            "context, or it was changed)")

    def open(self, enc: bytes, ct: bytes, aad: bytes) -> bytes:
        """The plaintext of a seal made to this key with the same context
        bytes. Raises SealError; never returns part of a message."""
        _need_library()
        return self._open(enc, ct, aad)


def _key_and_nonce(k1: bytes, k2: bytes, c: bytes, point: bytes, public: PublicKey, aad: bytes) -> tuple:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    if len(k1) != 32 or len(k2) != 48:
        raise SealError("unexpected shared secret sizes")
    transcript = hashlib.sha384(c + point + public.ek + public.point).digest()
    okm = HKDF(algorithm=hashes.SHA384(), length=44, salt=SEAL_SALT,
               info=SEAL_INFO + transcript + hashlib.sha384(aad).digest()).derive(k1 + k2)
    return okm[:32], okm[32:]


def _seal(public: PublicKey, plaintext: bytes, aad: bytes) -> tuple[bytes, bytes]:
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    kem, pt = public._objects()
    k1, c = kem.encapsulate()
    eph = ec.generate_private_key(ec.SECP384R1())
    point = eph.public_key().public_bytes(ser.Encoding.X962, ser.PublicFormat.UncompressedPoint)
    k2 = eph.exchange(ec.ECDH(), pt)
    key, nonce = _key_and_nonce(k1, k2, c, point, public, bytes(aad))
    return c + point, AESGCM(key).encrypt(nonce, bytes(plaintext), bytes(aad))


def seal(public: PublicKey, plaintext: bytes, aad: bytes) -> tuple[bytes, bytes]:
    """(enc, ct) for one message to one public message key. The context
    bytes `aad` are not sent by this function; the receiver must hold the
    same bytes to open it."""
    _need_library()
    if not isinstance(public, PublicKey):
        raise SealError("seal() takes a PublicKey")
    try:
        return _seal(public, plaintext, aad)
    except SealError:
        raise
    except Exception as exc:
        raise SealError("the message could not be sealed (%s)" % type(exc).__name__)


def member_key(member_secret: bytes) -> MessageKey:
    """The message key of a Comms member (a hom3sync identity), from its
    32-byte member secret, under labels of its own."""
    seed, scalar = seeds_from_secret(bytes(member_secret), MEMBER_MLKEM_INFO, MEMBER_P384_INFO)
    return MessageKey(seed, scalar)


# ---------------------------------------------------------------- the device's key
def slot_name(device_index: int) -> str:
    return "device/%d/%d/v1" % (int(device_index), PURPOSE)


def slot_blob(ed25519_pub: bytes, mlkem_seed: bytes, p384_scalar: bytes) -> bytes:
    if len(ed25519_pub) != 32 or len(mlkem_seed) != SEED_BYTES or len(p384_scalar) != SCALAR_BYTES:
        raise SealError("a message key slot holds 32 + %d + %d bytes" % (SEED_BYTES, SCALAR_BYTES))
    return SLOT_LABEL + bytes(ed25519_pub) + bytes(mlkem_seed) + bytes(p384_scalar)


def prepare(master_seed: bytes, device_index: int, ed25519_pub: bytes, derive: Any) -> dict:
    """For app/pq_sign.py, before a device key is stored: derive the
    message key from the same master. Nothing is written here. Where the
    package cannot do ML-KEM the result says so and the device key will
    have no message key."""
    ok, why = library()
    if not ok:
        return {"message_key": False, "why": why, "blob": None}
    key32, _pub, path = derive(master_seed, device_index, PURPOSE)
    seed, scalar = seeds_from_secret(bytes(key32))
    key = MessageKey(seed, scalar)
    return {"message_key": True, "alg": ALG, "path": path, "key_id": key.key_id,
            "blob": slot_blob(bytes(ed25519_pub), seed, scalar)}


def open_slot(ks: Any, pin: str, device_index: int, ed25519_pub_hex: str) -> MessageKey | None:
    """The device's message key for the signing key `ed25519_pub_hex`:
    None when the device has none (an older key), SealError when
    it has one that cannot be used."""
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
        raise SealError("this device's message key did not open (%s)" % (str(exc)[:120] or type(exc).__name__))
    want = len(SLOT_LABEL) + 32 + SEED_BYTES + SCALAR_BYTES
    if len(blob) != want or not blob.startswith(SLOT_LABEL):
        raise SealError("this device's message key file is not in the form HOM3 writes")
    at = len(SLOT_LABEL)
    if blob[at:at + 32].hex() != ed25519_pub_hex:
        raise SealError("the message key on this device belongs to another signing key (a key change that did not "
                        "finish?). Run key recovery with your 24 words to make the keys again.")
    ok, why = library()
    if not ok:
        raise SealError("this device has a message key, and " + why)
    return MessageKey(blob[at + 32:at + 32 + SEED_BYTES], blob[at + 32 + SEED_BYTES:])
