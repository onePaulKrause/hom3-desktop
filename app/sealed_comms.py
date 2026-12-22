"""Sealed, twice-signed messages between HOM3 devices.

What a message between two HOM3 devices is, said in one
place. It rides the same roads as before (the gateway POST, a sneakernet
bundle, a Comms DM); what changes is what is on the road.

Between two devices that hold each other's contact card
(app/contact_card.py):
  * SEALED. The body is sealed to the receiver's message key
    (app/msg_seal.py: ML-KEM-1024 with ECDH P-384, HKDF-SHA-384,
    AES-256-GCM). On the wire there is the ciphertext and a statement:
    who sends, to which key, a message id and time, the SHA-256 of the
    ciphertext, and a commitment to the body (SHA-256 over a random
    32-byte salt and the body; the salt travels inside the seal, so the
    commitment tells an onlooker nothing about the body).
  * SIGNED TWICE. The sender signs the statement with both device keys:
    Ed25519 and ML-DSA-87. The receiver checks both against the sender's
    card before it opens anything, so this works while the receiver is
    locked.
  * BOUND. The seal's context names the sender, the receiver's key and
    the message, so a ciphertext cannot be re-signed by someone else or
    replayed to another device and still open.
  * OPENED when the receiver's key is open. A device that is locked
    keeps the sealed message as it came and opens it at the next unlock;
    until then the inbox shows a line that says so. Once opened, the body
    and its salt are kept sealed at rest to this device's own message key
    (app/at_rest.py), and logbook.comms_pq keeps the statement and
    both signatures: with the body and the salt, opened while the device
    is unlocked, anyone can check later what the sender signed.

Where a card is missing, the rule is: never less than before, and never
quietly less than could be.
  * To a peer whose card this device holds, a message is sealed or it is
    not sent. A device whose own key is Ed25519 only cannot sign a sealed
    message; it is told to replace its key, and nothing goes out in the
    clear to a peer that could have had it sealed.
  * To a peer without a card here (or to a URL), a device with both keys
    sends the message as before plus its ML-DSA-87 signature. It is NOT
    sealed, and the answer and the page say so.
  * From a peer whose card this device holds, anything under that peer's
    Ed25519 key must carry its ML-DSA-87 signature and check. Ed25519
    alone is refused and noted as a reject: it is what someone who had
    broken Ed25519 would send. Such a message that names another device
    as its receiver is refused too.
  * From a peer without a card here: as before (Ed25519), and shown as
    that.

What this is not, said plainly.
  * The receiver's message key does not change per message: whoever
    later gets it can open what they recorded (app/msg_seal.py says
    more). There is no ratchet.
  * It hides what a message says, not that one was sent, when, how long
    it is, or which two devices' keys are named on it.
  * The sender's outbox holds the envelope sealed to the receiver, which
    only the receiver's key opens. The sender also keeps its
    own copy of what it sent, sealed at rest to its own message key
    (app/at_rest.py): the Comms page shows it while the device is
    unlocked.
  * A Comms DM (the Members list) is sealed the same way, to a key the
    member publishes on its hom3sync feed. Who published that key rests
    on the feed's own signature, which is hom3sync's and still Ed25519.
    A group channel is signed and not sealed, as before.
  * Mesh presence lines sent by radio are not covered: an ML-DSA-87
    signature is 26 radio frames, more than the airtime budget carries.
    They stay Ed25519, are good for 120 seconds, and carry no content.

Formats, to the byte (for the other tracks).
  sealed envelope (the POST body, or a bundle's "envelope"):
      {"what": "HOM3 sealed message", "v": 1, "message_id": M,
       "statement": S, "signatures": {"ed25519": hex, "ml_dsa_87":
       base64}, "sealed": {"enc": base64 (1,665 bytes), "ct": base64}}
  statement S:
      {"what": "HOM3 sealed message", "v": 1, "message_id": M (32 hex),
       "kind": "message/v1", "ts": ISO 8601 UTC,
       "from": {"ed25519": hex, "identity": hex, "name": text},
       "to": {"ed25519": hex, "identity": hex, "key_id": hex},
       "seal": {"alg": "ML-KEM-1024 + ECDH P-384, HKDF-SHA-384,
       AES-256-GCM", "body_commit": hex, "sha256": hex}}
      header H = S without "seal".
  plaintext   salt (32 random bytes) || the body (UTF-8)
  seal        app/msg_seal.py's seal of the plaintext to the receiver's
              message key with context b"HOM3 sealed message v1
              header\\n" + canonical JSON of H
  body_commit SHA-256(b"HOM3 message body v1\\n" + salt + body)
  sha256      SHA-256(enc || ct)
  signatures  each over b"HOM3 sealed message v1\\n" + canonical JSON of
              S (app/canonical.py); ML-DSA-87 with an empty context.
  plain envelope with both signatures: the envelope app/comms.py has
      always written, plus "pq": {"alg": "ML-DSA-87", "identity": hex,
      "signature": base64}. The ML-DSA-87 signature is over b"HOM3
      message pq v1\\n" + the envelope's signing bytes (app/comms.py:
      sorted keys, no spaces) taken without "signature" and without
      pq's "signature"; then the Ed25519 signature is made as always,
      over everything but "signature". A reader that knows nothing of
      "pq" checks it as before.
  DM          a comms/dm event body {"v": 2, "to", "ts", "enc": base64,
              "ct": base64}: msg_seal's seal of the UTF-8 text to the
              member's key, context b"HOM3 comms dm v2\\n" + canonical
              JSON of {"from", "to", "ts"}. The member's key: msg_seal's
              derivation from the 32-byte member secret with the labels
              b"HOM3 ML-KEM-1024 comms member key v1" and b"HOM3 P-384
              comms member key v1", published as a comms/key event body
              {"kem": "ML-KEM-1024+P-384", "mlkem1024": base64, "p384":
              hex, "ts"}.
  kept        logbook.comms_pq (message_id, direction, peer, how, state,
              statement, sig_ed25519, sig_ml_dsa_87, salt, envelope,
              at_unix, note; one row per message and direction, so a
              message a device sends to itself has both; salt only on a
              device that cannot seal at rest: else it is kept with the
              body, sealed, in logbook.at_rest) and
              logbook.comms_my_key (this device's
              Ed25519 key, identity and message key id as last opened,
              so a locked device can tell a message is for another key).

ASCII-only.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

from app import at_rest, contact_card, mldsa_verify, msg_seal, pq_sign

WHAT = "HOM3 sealed message"
DOMAIN = b"HOM3 sealed message v1\n"
HEADER_DOMAIN = b"HOM3 sealed message v1 header\n"
BODY_DOMAIN = b"HOM3 message body v1\n"
PLAIN_DOMAIN = b"HOM3 message pq v1\n"
DM_DOMAIN = b"HOM3 comms dm v2\n"
DM_KEM = "ML-KEM-1024+P-384"
KIND = "message/v1"
DEVICE_INDEX = 0
SALT_BYTES = 32
MAX_BODY_BYTES = 1_048_576                    # as app/comms.py: 1 MB of body
# A sealed envelope as JSON: the body in base64 (four thirds of it) and its
# keys and signatures (about 9.5 KB). 1 MB of body is 1.41 MB here. The
# front door (app/security.py: SEALED_DOOR_BYTES) lets that much in on the
# two paths a sealed message arrives by, the gateway and the bundle import;
# tests/test_sealed_comms.py holds the two numbers together.
SEALED_MAX_BYTES = 1_500_000
HELD_TEXT = "[sealed message: it opens when this device is unlocked]"
FAILED_TEXT = "[sealed message that could not be opened: %s]"

HOW_SEALED, HOW_TWICE, HOW_ED = "sealed", "signed-twice", "ed25519"
HOW_TEXT = {
    HOW_SEALED: "sealed (ML-KEM-1024 + P-384), signed with Ed25519 + ML-DSA-87",
    HOW_TWICE: "signed with Ed25519 + ML-DSA-87; NOT sealed",
    HOW_ED: "signed with Ed25519 only; NOT sealed",
}

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS logbook.comms_pq ("
    " message_id TEXT NOT NULL, direction TEXT NOT NULL, peer TEXT NOT NULL, how TEXT NOT NULL,"
    " state TEXT NOT NULL, statement TEXT, sig_ed25519 TEXT, sig_ml_dsa_87 TEXT, salt TEXT, envelope TEXT,"
    " at_unix INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '',"
    " PRIMARY KEY (message_id, direction))",
    "CREATE INDEX IF NOT EXISTS logbook.idx_comms_pq_state ON comms_pq(state)",
    "CREATE TABLE IF NOT EXISTS logbook.comms_my_key ("
    " id INTEGER PRIMARY KEY CHECK (id = 1), ed25519 TEXT NOT NULL, identity TEXT NOT NULL,"
    " key_id TEXT NOT NULL, at_unix INTEGER NOT NULL)",
)

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX128 = re.compile(r"^[0-9a-f]{128}$")
_TOP = ("message_id", "sealed", "signatures", "statement", "v", "what")
_STATEMENT = ("from", "kind", "message_id", "seal", "to", "ts", "v", "what")


class Refused(Exception):
    """A message is not sent or not taken. status is the HTTP status the
    gateway answers with, reason the short word kept with a reject,
    detail the sentence for the other side or the operator."""

    def __init__(self, status: int, reason: str, detail: str):
        super().__init__(detail)
        self.status, self.reason, self.detail = int(status), str(reason), str(detail)


# ---------------------------------------------------------------- small things
def _canon(obj: Any) -> bytes:
    from app.canonical import canonicalize
    return canonicalize(obj)


def _b64(data: bytes) -> str:
    return base64.b64encode(bytes(data)).decode("ascii")


def _unb64(text: Any, what: str, size: int | None = None) -> bytes:
    if not isinstance(text, str):
        raise Refused(400, "malformed", "%s is not text" % what)
    try:
        raw = base64.b64decode(text.encode("ascii"), validate=True)
    except Exception:
        raise Refused(400, "malformed", "%s is not base64" % what)
    if (size is not None and len(raw) != size) or _b64(raw) != text:
        raise Refused(400, "malformed", "%s is not %s of plain base64"
                      % (what, ("%d bytes" % size) if size is not None else "bytes"))
    return raw


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ensure(conn: Any) -> None:
    for stmt in SCHEMA:
        conn.execute(stmt)
    contact_card.ensure(conn)


def _connect():
    from app import db
    return db.connect()


def _signer() -> Any:
    from app import ops_chain
    return ops_chain._get_session_signer()


def _ed25519_ok(pub_hex: str, message: bytes, sig_hex: str) -> bool:
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex)).verify(bytes.fromhex(sig_hex), message)
        return True
    except Exception:
        return False


def body_commit(salt: bytes, body: bytes) -> str:
    return hashlib.sha256(BODY_DOMAIN + bytes(salt) + bytes(body)).hexdigest()


# ---------------------------------------------------------------- this device
def me() -> dict | None:
    """What this device can do with messages right now, or None while it
    is locked: {"signer", "identity" (None for an Ed25519-only key),
    "message_key" (None when it has none open), "problem"}."""
    s = _signer()
    if s is None:
        return None
    pq = getattr(s, "pq", None)
    return {"signer": s,
            "identity": pq_sign.fingerprint(s.pubkey_hex, pq.public_bytes) if pq is not None else None,
            "message_key": pq_sign.message_key_for(s.pubkey_hex) if pq is not None else None,
            "problem": pq_sign.message_problem_for(s.pubkey_hex) if pq is not None else ""}


def _has_message_key_file() -> bool | None:
    """Whether this device has a message key at all, from the keystore
    (no PIN needed to ask). None when that cannot be told."""
    try:
        from app import keystore
        return bool(keystore.get_keystore(backend="file").exists(msg_seal.slot_name(DEVICE_INDEX)))
    except Exception:
        return None


def _my_ed25519(conn: Any) -> str | None:
    """This device's Ed25519 public key: from the open signer, else as
    last noted at an unlock, else None (it cannot be told)."""
    s = _signer()
    if s is not None:
        return s.pubkey_hex
    try:
        r = conn.execute("SELECT ed25519 FROM logbook.comms_my_key WHERE id = 1").fetchone()
    except sqlite3.Error:
        return None
    return None if r is None else str(r[0])


def remember_my_key(conn: Any) -> None:
    """Note this device's keys as now open, for messages that arrive
    while it is locked (public values only)."""
    m = me()
    if m is None or m["identity"] is None or m["message_key"] is None:
        return
    note_device_key(conn, m["signer"].pubkey_hex, m["identity"], m["message_key"].key_id)


def note_device_key(conn: Any, ed25519_hex: str, identity: str, key_id: str) -> None:
    """Note this device's keys (public values only): at unlock, and at a
    key change, so a locked device knows the key a message is for."""
    ensure(conn)
    conn.execute(
        "INSERT INTO logbook.comms_my_key (id, ed25519, identity, key_id, at_unix) VALUES (1, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET ed25519 = excluded.ed25519, identity = excluded.identity, "
        "key_id = excluded.key_id, at_unix = excluded.at_unix",
        (str(ed25519_hex), str(identity), str(key_id), int(time.time())))


def _my_key_ids(conn: Any) -> dict | None:
    """{"ed25519", "identity", "key_id"} of this device's key: from the
    open keys, else as last noted, else None."""
    m = me()
    if m is not None and m["identity"] is not None and m["message_key"] is not None:
        return {"ed25519": m["signer"].pubkey_hex, "identity": m["identity"], "key_id": m["message_key"].key_id}
    if m is not None:
        return None                                 # open, and it has no usable message key: nothing noted counts
    try:
        r = conn.execute("SELECT ed25519, identity, key_id FROM logbook.comms_my_key WHERE id = 1").fetchone()
    except sqlite3.Error:
        return None
    return None if r is None else {"ed25519": r[0], "identity": r[1], "key_id": r[2]}


def my_card(name: Any, gateway_url: Any = "") -> dict:
    """This device's contact card, made now. Raises contact_card.CardError
    with the reason when it cannot make one."""
    m = me()
    if m is None:
        raise contact_card.CardError("unlock this device first: its keys sign the card")
    if m["identity"] is not None and m["message_key"] is None and m["problem"]:
        raise contact_card.CardError("this device's message key cannot be used: %s" % m["problem"])
    return contact_card.make(m["signer"], m["message_key"], name, gateway_url)


# ---------------------------------------------------------------- sending
def plain_signing_bytes(envelope: dict) -> bytes:
    """What the ML-DSA-87 signature of a plain envelope is over."""
    from app import comms
    body = {k: v for k, v in envelope.items() if k != "signature"}
    if isinstance(body.get("pq"), dict):
        body["pq"] = {k: v for k, v in body["pq"].items() if k != "signature"}
    return PLAIN_DOMAIN + comms._canonical_signing_bytes(body)


def statement_bytes(statement: dict) -> bytes:
    return DOMAIN + _canon(statement)


def header_bytes(statement: dict) -> bytes:
    return HEADER_DOMAIN + _canon({k: v for k, v in statement.items() if k != "seal"})


ONE_KEY_WHY = ("this peer's contact card is here, so messages to it are sealed and signed with two keys, and "
               "this device's signing key is Ed25519 only. Replace this device's signing key, then send.")
NO_CARD_WHY = "this device holds no contact card for this peer"
NO_PEER_WHY = "this message names no peer, so there is no contact card to seal it to"


def how_to(has_card: bool, two_keys: bool, named: bool = True) -> dict:
    """How a message would go from this device: to a peer whose card is
    here (has_card) or not, from a key that signs with both (two_keys) or
    not. {"how", "text", "can_send", "why"}. Nothing is sent or changed."""
    if has_card:
        if not two_keys:
            return {"how": HOW_SEALED, "text": HOW_TEXT[HOW_SEALED], "can_send": False, "why": ONE_KEY_WHY}
        ok, why = msg_seal.library()
        return {"how": HOW_SEALED, "text": HOW_TEXT[HOW_SEALED], "can_send": bool(ok), "why": "" if ok else why}
    if two_keys:
        return {"how": HOW_TWICE, "text": HOW_TEXT[HOW_TWICE], "can_send": True,
                "why": NO_CARD_WHY if named else NO_PEER_WHY}
    return {"how": HOW_ED, "text": HOW_TEXT[HOW_ED], "can_send": True,
            "why": "this device's signing key is Ed25519 only"}


def build(conn: Any, signer: Any, recipient_pubkey_hex: Any, body: str, sender_name: Any = None,
          kind: str = KIND) -> tuple[dict, dict]:
    """(envelope, how) for a message from this device: sealed and signed
    twice when the peer's card is here; else as the device's key signs,
    not sealed. how = {"how", "text", "why", "copy"}: "copy" is the body
    (and the salt of a sealed one) for note_sent to keep as the sender's
    own copy, sealed at rest; it is never put in an answer. Raises
    Refused: nothing is made that is less than it could be."""
    from app import comms
    if not isinstance(body, str):
        raise Refused(400, "malformed", "the body must be text")
    raw = body.encode("utf-8")
    if len(raw) > MAX_BODY_BYTES:
        raise Refused(413, "too_large", "body exceeds 1MB cap")
    recipient = recipient_pubkey_hex.strip().lower() if isinstance(recipient_pubkey_hex, str) and \
        recipient_pubkey_hex.strip() else None
    name = str(sender_name if sender_name is not None else getattr(signer, "name", ""))[:128]
    pq = getattr(signer, "pq", None)
    try:
        card = contact_card.get(conn, recipient) if recipient else None
    except contact_card.CardError as exc:
        raise Refused(409, "bad_card", "%s. Add the peer's card again." % exc)
    if card is not None:
        if pq is None:
            raise Refused(409, "one_key", ONE_KEY_WHY[0].upper() + ONE_KEY_WHY[1:] + " Nothing was sent.")
        facts = card["facts"]
        mid = secrets.token_hex(16)
        header = {"what": WHAT, "v": 1, "message_id": mid, "kind": str(kind), "ts": _now_iso(),
                  "from": {"ed25519": signer.pubkey_hex,
                           "identity": pq_sign.fingerprint(signer.pubkey_hex, pq.public_bytes), "name": name},
                  "to": {"ed25519": facts["ed25519"], "identity": facts["identity"], "key_id": facts["key_id"]}}
        salt = os.urandom(SALT_BYTES)
        try:
            enc, ct = msg_seal.seal(facts["public"], salt + raw, HEADER_DOMAIN + _canon(header))
        except msg_seal.SealError as exc:
            raise Refused(409, "cannot_seal", "the message could not be sealed (%s). Nothing was sent." % exc)
        statement = dict(header, seal={"alg": msg_seal.SUITE, "body_commit": body_commit(salt, raw),
                                       "sha256": hashlib.sha256(enc + ct).hexdigest()})
        message = statement_bytes(statement)
        envelope = {"what": WHAT, "v": 1, "message_id": mid, "statement": statement,
                    "signatures": {"ed25519": signer.private_key.sign(message).hex(),
                                   "ml_dsa_87": _b64(pq.sign(message))},
                    "sealed": {"enc": _b64(enc), "ct": _b64(ct)}}
        _parse_sealed(envelope)                     # never send what this code would not take
        return envelope, {"how": HOW_SEALED, "text": HOW_TEXT[HOW_SEALED], "why": "",
                          "copy": {"body": body, "salt": salt}}
    envelope = {"sender_pubkey": signer.pubkey_hex, "sender_name": name, "recipient_pubkey": recipient,
                "ts": comms._now_iso(), "message_id": secrets.token_hex(16), "body": body, "kind": str(kind)}
    why = NO_CARD_WHY if recipient else NO_PEER_WHY
    if pq is not None:
        envelope["pq"] = {"alg": pq_sign.ALG, "identity": pq_sign.fingerprint(signer.pubkey_hex, pq.public_bytes)}
        envelope["pq"]["signature"] = _b64(pq.sign(plain_signing_bytes(envelope)))
        how = {"how": HOW_TWICE, "text": HOW_TEXT[HOW_TWICE], "why": why}
    else:
        how = {"how": HOW_ED, "text": HOW_TEXT[HOW_ED], "why": "this device's signing key is Ed25519 only"}
    envelope["signature"] = signer.private_key.sign(comms._canonical_signing_bytes(envelope)).hex()
    comms.verify_envelope(envelope)
    how["copy"] = {"body": body, "salt": b""}
    return envelope, how


def note_sent(conn: Any, envelope: dict, how: dict, recipient_pubkey_hex: Any) -> None:
    """Keep how a message went out (for the page): no keys. With it, the
    sender's own copy of what it sent: sealed at rest to this
    device's message key, or kept readable on a device that cannot seal
    yet (app/at_rest.py)."""
    ensure(conn)
    copy = how.pop("copy", None)
    if isinstance(copy, dict) and isinstance(copy.get("body"), str):
        at_rest.keep_copy(conn, envelope["message_id"], copy["body"], copy.get("salt") or b"")
    sealed = how.get("how") == HOW_SEALED
    conn.execute(
        "INSERT OR REPLACE INTO logbook.comms_pq (message_id, direction, peer, how, state, statement, "
        "sig_ed25519, sig_ml_dsa_87, at_unix, note) VALUES (?, 'out', ?, ?, 'made', ?, ?, ?, ?, ?)",
        (envelope["message_id"], str(recipient_pubkey_hex or ""), how.get("how", HOW_ED),
         _canon(envelope["statement"]).decode("utf-8") if sealed else None,
         envelope["signatures"]["ed25519"] if sealed else envelope.get("signature"),
         envelope["signatures"]["ml_dsa_87"] if sealed else (envelope.get("pq") or {}).get("signature"),
         int(time.time()), how.get("why", "")))


# ---------------------------------------------------------------- reading a sealed envelope
def is_sealed_shape(payload: Any) -> bool:
    return isinstance(payload, dict) and (payload.get("what") == WHAT or "sealed" in payload
                                          or "statement" in payload)


def _parse_sealed(env: Any) -> dict:
    """A sealed envelope, strictly: {"statement", "sig_ed", "sig_ml",
    "enc", "ct"}. Raises Refused(400, "malformed", ...)."""
    def bad(why: str) -> Refused:
        return Refused(400, "malformed", "malformed: " + why)
    if not isinstance(env, dict) or tuple(sorted(env)) != _TOP:
        raise bad("not a version 1 sealed message")
    if env["what"] != WHAT or env["v"] != 1 or isinstance(env["v"], bool):
        raise bad("not a version 1 sealed message")
    st = env["statement"]
    if not isinstance(st, dict) or tuple(sorted(st)) != _STATEMENT:
        raise bad("the statement does not have the fields of a version 1 sealed message")
    if st["what"] != WHAT or st["v"] != 1 or isinstance(st["v"], bool):
        raise bad("the statement is not a version 1 sealed message")
    if not isinstance(st["message_id"], str) or not _HEX32.match(st["message_id"]) \
            or env["message_id"] != st["message_id"]:
        raise bad("the message id is not 32 hex digits, the same inside the statement and outside")
    if st["kind"] != KIND:
        raise bad("the kind is not %s" % KIND)
    if not isinstance(st["ts"], str) or len(st["ts"]) > 40:
        raise bad("the time is not text")
    try:
        datetime.fromisoformat(st["ts"])
    except ValueError:
        raise bad("the time is not an ISO 8601 time")
    frm, to, seal = st["from"], st["to"], st["seal"]
    if not isinstance(frm, dict) or tuple(sorted(frm)) != ("ed25519", "identity", "name"):
        raise bad("the sender part")
    if not isinstance(to, dict) or tuple(sorted(to)) != ("ed25519", "identity", "key_id"):
        raise bad("the receiver part")
    if not isinstance(seal, dict) or tuple(sorted(seal)) != ("alg", "body_commit", "sha256"):
        raise bad("the seal part")
    for part, keys in ((frm, ("ed25519", "identity")), (to, ("ed25519", "identity", "key_id")),
                       (seal, ("body_commit", "sha256"))):
        for k in keys:
            if not isinstance(part[k], str) or not _HEX64.match(part[k]):
                raise bad("%s is not 64 lowercase hex digits" % k)
    if not isinstance(frm["name"], str) or len(frm["name"]) > 128:
        raise bad("the sender's name")
    if seal["alg"] != msg_seal.SUITE:
        raise bad("the seal names %r, not %s" % (seal["alg"], msg_seal.SUITE))
    sigs, sealed = env["signatures"], env["sealed"]
    if not isinstance(sigs, dict) or tuple(sorted(sigs)) != ("ed25519", "ml_dsa_87"):
        raise bad("a sealed message carries two signatures: Ed25519 and ML-DSA-87")
    if not isinstance(sigs["ed25519"], str) or not _HEX128.match(sigs["ed25519"]):
        raise bad("the Ed25519 signature is not 128 lowercase hex digits")
    sig_ml = _unb64(sigs["ml_dsa_87"], "the ML-DSA-87 signature", mldsa_verify.SIGNATURE_BYTES)
    if not isinstance(sealed, dict) or tuple(sorted(sealed)) != ("ct", "enc"):
        raise bad("the sealed part")
    enc = _unb64(sealed["enc"], "the sealed key", msg_seal.ENC_BYTES)
    if not isinstance(sealed["ct"], str) or len(sealed["ct"]) > SEALED_MAX_BYTES:
        raise bad("the ciphertext")
    ct = _unb64(sealed["ct"], "the ciphertext")
    if not SALT_BYTES + msg_seal.TAG_BYTES <= len(ct) <= SALT_BYTES + msg_seal.TAG_BYTES + MAX_BODY_BYTES:
        raise bad("the ciphertext is %d bytes; a sealed body is at most 1 MB" % len(ct))
    return {"statement": st, "sig_ed": sigs["ed25519"], "sig_ml": sig_ml, "enc": enc, "ct": ct}


def _check_sender(conn: Any, parsed: dict) -> dict:
    """The sender of a sealed envelope against the trust ring and its
    card, and both signatures. Returns the card's facts. Raises Refused.

    The cheap checks come first: the trust ring, then the Ed25519
    signature under the key the statement names. Only a message that
    passes them has the sender's card read and checked again (its own
    signatures and its root's, some milliseconds of work), so a caller
    who merely names a peer of this device costs it next to nothing."""
    from app import peers
    st = parsed["statement"]
    sender = st["from"]["ed25519"]
    peer = peers.get_peer(conn, sender)
    if peer is None:
        raise Refused(403, "unknown_signer", "sender pubkey not in trust ring")
    if peer.get("trust_level") == "revoked":
        raise Refused(403, "revoked", "sender is revoked")
    message = statement_bytes(st)
    if not _ed25519_ok(sender, message, parsed["sig_ed"]):
        raise Refused(403, "bad_sig", "bad signature (Ed25519)")
    try:
        card = contact_card.get(conn, sender)
    except contact_card.CardError as exc:
        raise Refused(403, "bad_card", str(exc))
    if card is None:
        raise Refused(403, "no_card", "this device holds no contact card for the sender, and a sealed message is "
                                      "checked against one: give this device's operator your contact card")
    facts = card["facts"]
    if st["from"]["identity"] != facts["identity"]:
        raise Refused(403, "bad_sig", "the sender's identity is not the one on its contact card here")
    if not pq_sign.verify_blob(facts["ml_dsa_87"], message, parsed["sig_ml"]):
        raise Refused(403, "bad_sig", "bad signature (ML-DSA-87)")
    if hashlib.sha256(parsed["enc"] + parsed["ct"]).hexdigest() != st["seal"]["sha256"]:
        raise Refused(400, "malformed", "malformed: the ciphertext is not the one the statement names")
    return facts


def _check_for_me(conn: Any, st: dict) -> None:
    """A sealed message must be for this device's key. Raises Refused
    when this device can tell it is not; a locked device that has not
    noted its key yet lets it wait."""
    mine = _my_key_ids(conn)
    if mine is None:
        m = me()
        if _has_message_key_file() is False or m is not None:
            why = (m or {}).get("problem") or ""
            raise Refused(409, "no_message_key",
                          "this device has no message key it can use, so nothing sealed can be opened here"
                          + ((": " + why) if why else ". Its operator must replace its signing key, then "
                                                      "give you its new contact card."))
        return
    if st["to"]["ed25519"] != mine["ed25519"] or st["to"]["key_id"] != mine["key_id"]:
        raise Refused(409, "not_for_this_key",
                      "this message is sealed to another key than this device's (its key id is %s...). If this "
                      "device's signing key was replaced, ask its operator for the new contact card."
                      % mine["key_id"][:16])


def _open(parsed: dict, key: Any) -> tuple[str, bytes]:
    """(body, salt) of a checked sealed envelope. Raises Refused(400, "bad_seal", ...)."""
    st = parsed["statement"]
    try:
        plain = key.open(parsed["enc"], parsed["ct"], header_bytes(st))
    except msg_seal.SealError as exc:
        raise Refused(400, "bad_seal", "the sealed message does not open: %s" % exc)
    salt, raw = plain[:SALT_BYTES], plain[SALT_BYTES:]
    if len(plain) < SALT_BYTES or body_commit(salt, raw) != st["seal"]["body_commit"]:
        raise Refused(400, "bad_seal", "the sealed message's content is not what its sender signed")
    try:
        return raw.decode("utf-8"), salt
    except UnicodeDecodeError:
        raise Refused(400, "bad_seal", "the sealed message's body is not text")


# ---------------------------------------------------------------- receiving
def _inbox_has(conn: Any, message_id: str, sender: str) -> int | None:
    """The inbox row of a message this sender delivered before, or None.
    The inbox keeps one message per message id. An id another sender's
    message already has here is refused, not taken for a second delivery:
    a peer that saw a message on its way could otherwise send its own
    under that id first and have the real one dropped without a word."""
    r = conn.execute("SELECT id, sender_pubkey FROM logbook.comms_inbox WHERE message_id = ?",
                     (message_id,)).fetchone()
    if r is None:
        return None
    if str(r[1]).lower() != sender:
        raise Refused(409, "id_in_use", "another sender's message already has this message id on this device; "
                                        "this one was not taken")
    return int(r[0])


def _inbox_insert(conn: Any, *, message_id: str, sender: str, sender_name: str, recipient: Any, kind: str,
                  body: str, sender_ts: str, signature: str, salt: bytes = b"", sealed: bool = True) -> tuple:
    """(inbox row id, whether the body is sealed at rest). The body (and
    the salt of a sealed message) is sealed at rest to this device's own
    message key when it can be (app/at_rest.py): the inbox row holds
    a line that says so, never the text. sealed=False for a line that is
    not a body (a held message's)."""
    record = at_rest.make(conn, "inbox", message_id, body, salt) if sealed else None
    cur = conn.execute(
        "INSERT INTO logbook.comms_inbox (message_id, sender_pubkey, sender_name, recipient_pubkey, kind, body, "
        "sender_ts, received_ts, signature, is_read) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
        (message_id, sender, sender_name, recipient, kind, at_rest.TEXT if record else body, sender_ts, _now_iso(),
         signature))
    if record is not None:
        at_rest.put(conn, "inbox", message_id, record)
    return int(cur.lastrowid), record is not None


def _emit_received(conn: Any, sender: str, message_id: str, kind: str, how: str, statement: Any = None,
                   signer: Any = None) -> None:
    """The message/v1 entry, on the caller's connection: signed by the open
    session, or by `signer` (a key change, where the session is locked)."""
    from app import ops_chain
    payload = {"direction": "received", "sender_pubkey": sender, "message_id": message_id, "kind": kind, "how": how}
    if statement is not None:
        payload["statement_sha256"] = hashlib.sha256(_canon(statement)).hexdigest()
    if signer is None:
        ops_chain.emit_on(conn, "message/v1", payload)
        return
    from app import logbook
    try:
        conn.execute("SAVEPOINT hom3_received")
        try:
            logbook.emit(conn, "message/v1", payload, signer)
        except BaseException:
            conn.execute("ROLLBACK TO SAVEPOINT hom3_received")
            conn.execute("RELEASE SAVEPOINT hom3_received")
            raise
        conn.execute("RELEASE SAVEPOINT hom3_received")
    except Exception:
        pass


def _reject(conn: Any, no: Refused, sender: Any, sender_ip: str, preview: str = "") -> None:
    """Keep a refusal with the gateway's rejects (app/comms.py), in the
    caller's transaction."""
    from app import comms
    try:
        comms.record_reject(conn, sender_pubkey=sender if isinstance(sender, str) else None, reason=no.reason,
                            body_preview=preview or no.detail[:200], sender_ip=sender_ip or "")
    except Exception:
        pass


def receive_sealed(conn: Any, payload: dict, sender_ip: str = "", via: str = "gateway") -> dict:
    """Take a sealed envelope: check the sender against its card (both
    signatures), check it is for this device's key, then open it, or
    keep it sealed while this device is locked. Raises Refused; a
    refusal is kept with the gateway's rejects. In the caller's
    transaction."""
    from app import comms, peers
    ensure(conn)
    sender = None
    try:
        if len(json.dumps(payload, separators=(",", ":"))) > SEALED_MAX_BYTES:
            raise Refused(413, "too_large", "message exceeds 1MB cap")
        parsed = _parse_sealed(payload)
        st = parsed["statement"]
        sender, mid = st["from"]["ed25519"], st["message_id"]
        facts = _check_sender(conn, parsed)
        _check_for_me(conn, st)
        have = _inbox_has(conn, mid, sender)
        if have is not None:                        # delivered before: the same answer, nothing done twice
            return {"ok": True, "message_id": mid, "inbox_id": have, "duplicate": True, "how": HOW_SEALED}
        allowed, count = comms.check_rate_limit(conn, sender)
        if not allowed:
            raise Refused(429, "rate_limit", "rate limit exceeded (%d msgs in last hour)" % count)
        m = me()
        key = m["message_key"] if m is not None else None
        if m is not None and key is None:
            raise Refused(409, "no_message_key", "this device's message key cannot be used"
                          + ((": " + m["problem"]) if m["problem"] else ""))
        name = st["from"]["name"] or facts["name"]
        if key is not None:
            body, salt = _open(parsed, key)
            inbox_id, at_rest_sealed = _inbox_insert(conn, message_id=mid, sender=sender, sender_name=name,
                                                     recipient=st["to"]["ed25519"], kind=st["kind"], body=body,
                                                     sender_ts=st["ts"], signature=parsed["sig_ed"], salt=salt)
            _keep(conn, mid, sender, "opened", parsed, salt=None if at_rest_sealed else salt.hex())
            _emit_received(conn, sender, mid, st["kind"], HOW_SEALED, st)
            out = {"ok": True, "message_id": mid, "inbox_id": inbox_id, "how": HOW_SEALED}
        else:
            inbox_id, _ = _inbox_insert(conn, message_id=mid, sender=sender, sender_name=name,
                                        recipient=st["to"]["ed25519"], kind=st["kind"], body=HELD_TEXT,
                                        sender_ts=st["ts"], signature=parsed["sig_ed"], sealed=False)
            _keep(conn, mid, sender, "held", parsed,
                  envelope=json.dumps(payload, sort_keys=True, separators=(",", ":")))
            out = {"ok": True, "message_id": mid, "inbox_id": inbox_id, "how": HOW_SEALED, "held": True}
        peers.update_last_seen(conn, sender, via)
        return out
    except Refused as no:
        _reject(conn, no, sender if sender else _claimed_sender(payload), sender_ip)
        raise


def _claimed_sender(payload: Any) -> str | None:
    try:
        s = payload["statement"]["from"]["ed25519"]
        return s if isinstance(s, str) and _HEX64.match(s) else None
    except Exception:
        return None


def _keep(conn: Any, message_id: str, sender: str, state: str, parsed: dict, salt: str | None = None,
          envelope: str | None = None, note: str = "") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO logbook.comms_pq (message_id, direction, peer, how, state, statement, sig_ed25519, "
        "sig_ml_dsa_87, salt, envelope, at_unix, note) VALUES (?, 'in', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (message_id, sender, HOW_SEALED, state, _canon(parsed["statement"]).decode("utf-8"), parsed["sig_ed"],
         _b64(parsed["sig_ml"]), salt, envelope, int(time.time()), note))


def receive_plain(conn: Any, payload: dict, sender_ip: str = "", via: str = "gateway") -> dict:
    """Take a plain envelope from a peer whose contact card this device
    holds: the Ed25519 signature as always, and the peer's ML-DSA-87
    signature, which must be there and check. Raises Refused; kept with
    the gateway's rejects. In the caller's transaction."""
    from app import comms, peers
    ensure(conn)
    sender = payload.get("sender_pubkey") if isinstance(payload.get("sender_pubkey"), str) else None
    try:
        if len(json.dumps(payload).encode("utf-8")) > comms.MAX_MESSAGE_BYTES:
            raise Refused(413, "too_large", "message exceeds 1MB cap")
        try:
            comms.verify_envelope(payload)
        except comms.EnvelopeMalformed as exc:
            raise Refused(400, "malformed", "malformed: %s" % exc)
        except comms.EnvelopeBadSignature:
            raise Refused(403, "bad_sig", "bad signature")
        sender = payload["sender_pubkey"].strip().lower()
        peer = peers.get_peer(conn, sender)
        if peer is None:
            raise Refused(403, "unknown_signer", "sender pubkey not in trust ring")
        if peer.get("trust_level") == "revoked":
            raise Refused(403, "revoked", "sender is revoked")
        try:
            card = contact_card.get(conn, sender)
        except contact_card.CardError as exc:
            raise Refused(403, "bad_card", str(exc))
        if card is None:
            raise Refused(403, "no_card", "no contact card for the sender")
        sig = second_signature(payload, card["facts"])
        # a message that names its receiver is for that device alone: one
        # addressed to another device is not taken here (it could be a
        # copy someone on the path sent on). A locked device that has
        # never noted its own key cannot tell, and takes it as before.
        to, mine = payload.get("recipient_pubkey"), _my_ed25519(conn)
        if isinstance(to, str) and to.strip() and mine and to.strip().lower() != mine:
            raise Refused(409, "not_for_this_device", "this message names another device as its receiver")
        mid = payload["message_id"]
        have = _inbox_has(conn, mid, sender)
        if have is not None:
            return {"ok": True, "message_id": mid, "inbox_id": have, "duplicate": True, "how": HOW_TWICE}
        allowed, count = comms.check_rate_limit(conn, sender)
        if not allowed:
            raise Refused(429, "rate_limit", "rate limit exceeded (%d msgs in last hour)" % count)
        inbox_id, _ = _inbox_insert(conn, message_id=mid, sender=sender, sender_name=payload.get("sender_name", ""),
                                    recipient=payload.get("recipient_pubkey"), kind=payload.get("kind", KIND),
                                    body=payload["body"], sender_ts=payload["ts"], signature=payload["signature"])
        conn.execute(
            "INSERT OR REPLACE INTO logbook.comms_pq (message_id, direction, peer, how, state, sig_ed25519, "
            "sig_ml_dsa_87, at_unix, note) VALUES (?, 'in', ?, ?, 'checked', ?, ?, ?, '')",
            (mid, sender, HOW_TWICE, payload["signature"], sig, int(time.time())))
        _emit_received(conn, sender, mid, payload.get("kind", KIND), HOW_TWICE)
        peers.update_last_seen(conn, sender, via)
        return {"ok": True, "message_id": mid, "inbox_id": inbox_id, "how": HOW_TWICE}
    except Refused as no:
        _reject(conn, no, sender, sender_ip, str(payload.get("body", ""))[:200] if no.reason != "malformed" else "")
        raise


def second_signature(payload: dict, facts: dict) -> str:
    """The ML-DSA-87 signature of a plain envelope from a peer whose card
    is here (base64), checked. Raises Refused(403, "second_signature", ...)."""
    def no(why: str) -> Refused:
        return Refused(403, "second_signature",
                       "this sender signs with two keys (its contact card is here), and %s. A message under its "
                       "Ed25519 key alone is refused." % why)
    pq = payload.get("pq")
    if not isinstance(pq, dict) or tuple(sorted(pq)) != ("alg", "identity", "signature"):
        raise no("this message carries no second signature")
    if pq["alg"] != pq_sign.ALG or pq["identity"] != facts["identity"]:
        raise no("the second signature names another key than the one on its card")
    try:
        sig = _unb64(pq["signature"], "the ML-DSA-87 signature", mldsa_verify.SIGNATURE_BYTES)
    except Refused:
        raise no("its second signature is not in the form HOM3 writes")
    if not pq_sign.verify_blob(facts["ml_dsa_87"], plain_signing_bytes(payload), sig):
        raise no("its second signature (ML-DSA-87) does not check")
    return pq["signature"]


def gateway_receive(payload: Any, sender_ip: str = "") -> dict | None:
    """For the gateway route (app/main.py), before anything else: a
    sealed envelope, or a plain one from a peer whose card this device
    holds, is handled here and the answer returned. None means a plain
    envelope from a sender without a card: the route goes on as before.
    Raises Refused (already kept with the rejects)."""
    if not isinstance(payload, dict):
        return None
    with _connect() as conn:
        try:
            ensure(conn)
        except sqlite3.Error as exc:
            # the logbook cannot be written (a read-only demo, a full disk):
            # nothing sealed can be taken; anything else is left to the
            # route as before, which says what it cannot do
            if is_sealed_shape(payload):
                raise Refused(503, "unavailable", "this device cannot take a sealed message now: its logbook "
                                                  "cannot be written (%s)" % type(exc).__name__)
            return None
        try:
            if is_sealed_shape(payload):
                out = receive_sealed(conn, payload, sender_ip)
            else:
                sender = payload.get("sender_pubkey")
                if not isinstance(sender, str) or not contact_card.has_card(conn, sender.strip().lower()):
                    return None
                out = receive_plain(conn, payload, sender_ip)
        except Refused:
            conn.commit()                           # the reject row and its entry stay
            raise
        conn.commit()
        return out


# ---------------------------------------------------------------- held messages
def open_held(conn: Any, key: Any = None, public: Any = None, signer: Any = None) -> dict:
    """Open what arrived sealed while this device was locked. Needs the
    keys open; does nothing otherwise. In the caller's transaction. At a
    key change: key = the old message key, which opens what was
    sealed to it alone; public = the new public message key the bodies are
    sealed to at rest; signer = the new key, which signs the entries."""
    out = {"opened": 0, "failed": 0, "waiting": 0}
    m = me()
    try:
        rows = conn.execute("SELECT message_id, peer, envelope FROM logbook.comms_pq "
                            "WHERE direction = 'in' AND state = 'held' ORDER BY at_unix, message_id").fetchall()
    except sqlite3.Error:
        return out
    if key is None and (m is None or m["message_key"] is None):
        out["waiting"] = len(rows)
        return out
    open_with = key if key is not None else m["message_key"]
    for mid, sender, text in rows:
        try:
            parsed = _parse_sealed(json.loads(text))
            st = parsed["statement"]
            if key is not None and st["to"]["key_id"] != key.key_id:
                out["waiting"] += 1                 # sealed to another key: not this one's to open
                continue
            _check_sender(conn, parsed)             # the card may have changed since: checked again
            if key is None:
                _check_for_me(conn, st)
            body, salt = _open(parsed, open_with)
        except Exception as exc:
            why = (exc.detail if isinstance(exc, Refused) else type(exc).__name__)[:300]
            conn.execute("UPDATE logbook.comms_inbox SET body = ? WHERE message_id = ?", (FAILED_TEXT % why, mid))
            conn.execute("UPDATE logbook.comms_pq SET state = 'failed', note = ? WHERE message_id = ? "
                         "AND direction = 'in'", (why, mid))
            out["failed"] += 1
            continue
        record = at_rest.make(conn, "inbox", mid, body, salt, public) if (key is None or public is not None) else None
        if record is not None:
            at_rest.put(conn, "inbox", mid, record)
        conn.execute("UPDATE logbook.comms_inbox SET body = ? WHERE message_id = ?",
                     (at_rest.TEXT if record is not None else body, mid))
        conn.execute("UPDATE logbook.comms_pq SET state = 'opened', salt = ?, envelope = NULL WHERE message_id = ? "
                     "AND direction = 'in'", (None if record is not None else salt.hex(), mid))
        _emit_received(conn, sender, mid, st["kind"], HOW_SEALED, st, signer=signer)
        out["opened"] += 1
    return out


def after_unlock() -> dict:
    """ops_chain calls this once the session signer is set: note this
    device's keys (the public message key too, so what arrives while it
    is locked is sealed at rest), open what waited sealed, then seal at
    rest every message body still readable on disk (app/at_rest.py),
    here and in data/comms.db. Never raises."""
    out = {"opened": 0, "failed": 0, "waiting": 0}
    try:
        with _connect() as conn:
            ensure(conn)
            remember_my_key(conn)
            at_rest.note_key(conn)
            out = open_held(conn)
            conn.commit()
            out["at_rest"] = at_rest.seal_backlog(conn)
            conn.commit()
            at_rest.empty_log(conn)
    except Exception:
        pass
    try:
        from app import comms_net
        out["local"] = comms_net.seal_local_backlog()
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- sneakernet
def sneakernet_bundle(envelope: dict) -> str:
    """A bundle (text) for an envelope build() made; the same wrapper
    app/comms.py has always written."""
    from app import comms
    if not is_sealed_shape(envelope):
        return comms.sneakernet_export(envelope)
    _parse_sealed(envelope)
    return json.dumps({"magic": comms.SNEAKERNET_MAGIC, "exported_at": _now_iso(), "envelope": envelope},
                      indent=2, sort_keys=True)


def sneakernet_open(conn: Any, bundle_text: Any) -> dict:
    """Read a bundle carried in by hand: {"message_id", "sender_name",
    "body", "verified": True, "how", "how_text", "sender_pubkey", "peer"}.
    A sealed envelope, or a plain one from a peer whose card is here, is
    checked against the card (both signatures); any other is checked as
    before: its signature under the key it names, which may be a key
    this device does not know ("peer" is None then, and the name is only
    what the bundle says). A revoked peer's bundle is refused. Nothing
    is stored. Raises Refused."""
    from app import comms
    try:
        bundle = json.loads(bundle_text) if isinstance(bundle_text, str) else None
    except ValueError:
        bundle = None
    if not isinstance(bundle, dict) or bundle.get("magic") != comms.SNEAKERNET_MAGIC \
            or not isinstance(bundle.get("envelope"), dict):
        raise Refused(422, "malformed", "verify failed: not a HOM3 sneakernet bundle")
    env = bundle["envelope"]
    ensure(conn)
    if is_sealed_shape(env):
        if len(json.dumps(env, separators=(",", ":"))) > SEALED_MAX_BYTES:
            raise Refused(413, "too_large", "bundle exceeds 1MB cap")
        parsed = _parse_sealed(env)
        facts = _check_sender(conn, parsed)
        m = me()
        if m is None:
            raise Refused(423, "locked", "unlock this device to open a sealed bundle (its message key opens it)")
        _check_for_me(conn, parsed["statement"])
        if m["message_key"] is None:
            raise Refused(409, "no_message_key", "this device's message key cannot be used"
                          + ((": " + m["problem"]) if m["problem"] else ""))
        body, _salt = _open(parsed, m["message_key"])
        st = parsed["statement"]
        return {"message_id": st["message_id"], "sender_name": st["from"]["name"] or facts["name"], "body": body,
                "verified": True, "how": HOW_SEALED, "how_text": HOW_TEXT[HOW_SEALED],
                "sender_pubkey": st["from"]["ed25519"], "peer": _ring(conn, st["from"]["ed25519"])}
    try:
        comms.verify_envelope(env)
    except comms.EnvelopeError as exc:
        raise Refused(422, "bad_sig", "verify failed: %s" % exc)
    sender = env["sender_pubkey"].strip().lower()
    ring = _ring(conn, sender)
    if ring is not None and ring["trust_level"] == "revoked":
        raise Refused(403, "revoked", "verify failed: the sender is revoked in your trust ring")
    try:
        card = contact_card.get(conn, sender)
    except contact_card.CardError as exc:
        raise Refused(403, "bad_card", str(exc))
    how = HOW_ED
    if card is not None:
        second_signature(env, card["facts"])
        how = HOW_TWICE
    return {"message_id": env["message_id"], "sender_name": env.get("sender_name"), "body": env.get("body"),
            "verified": True, "how": how, "how_text": HOW_TEXT[how], "sender_pubkey": sender, "peer": ring}


def _ring(conn: Any, pubkey_hex: str) -> dict | None:
    """{"name", "trust_level"} of a key in the trust ring, or None."""
    from app import peers
    try:
        p = peers.get_peer(conn, pubkey_hex)
    except sqlite3.Error:
        p = None
    return None if p is None else {"name": p.get("name"), "trust_level": p.get("trust_level")}


# ---------------------------------------------------------------- Comms DMs (hom3sync feeds)
def dm_key(member_secret: bytes) -> Any:
    """A member's message key (app/msg_seal.py), from its member secret."""
    return msg_seal.member_key(member_secret)


def dm_key_fields(key: Any) -> dict:
    """The body fields of the comms/key event that publishes a member's
    message key (text only, as feed events are)."""
    return {"kem": DM_KEM, "mlkem1024": _b64(key.public.ek), "p384": key.public.point.hex()}


def dm_public(fields: Any) -> Any:
    """A member's public message key from its comms/key event body, or
    None when the event publishes none (an older HOM3's event names an
    X25519 key only). Raises msg_seal.SealError for one that is not valid."""
    if not isinstance(fields, dict) or fields.get("kem") != DM_KEM:
        return None
    try:
        ek = base64.b64decode(str(fields.get("mlkem1024") or "").encode("ascii"), validate=True)
        point = bytes.fromhex(str(fields.get("p384") or ""))
    except Exception:
        raise msg_seal.SealError("the member's published message key is not in the form HOM3 writes")
    return msg_seal.PublicKey(ek, point)


def _dm_context(sender: Any, to: Any, ts: Any) -> bytes:
    return DM_DOMAIN + _canon({"from": str(sender), "to": str(to), "ts": int(ts)})


def dm_seal(public: Any, text: str, sender: Any, to: Any, ts: int) -> dict:
    """The sealed fields of a comms/dm event body: {"v": 2, "enc", "ct"}."""
    enc, ct = msg_seal.seal(public, str(text).encode("utf-8"), _dm_context(sender, to, ts))
    return {"v": 2, "enc": _b64(enc), "ct": _b64(ct)}


def dm_is_sealed_v2(body: Any) -> bool:
    return isinstance(body, dict) and body.get("v") == 2 and "enc" in body


def dm_open(key: Any, body: dict, sender: Any, to: Any) -> str:
    """The text of a v2 DM sealed to `key` by `sender`. Raises on any
    failure (the caller shows that it cannot be opened)."""
    enc = base64.b64decode(str(body["enc"]).encode("ascii"), validate=True)
    ct = base64.b64decode(str(body["ct"]).encode("ascii"), validate=True)
    return key.open(enc, ct, _dm_context(sender, to, body.get("ts", 0))).decode("utf-8")


# ---------------------------------------------------------------- for the pages
def peer_url(notes: Any) -> str:
    """Where a peer takes messages: the gateway_url line of its notes in
    the trust ring (the line the send route reads), or ""."""
    for line in str(notes or "").split("\n"):
        if line.strip().startswith("gateway_url:"):
            return line.split(":", 1)[1].strip()
    return ""


def marks(conn: Any, limit: int = 400) -> dict:
    """{"in": {message_id: mark}, "out": {message_id: mark}} for the newest
    messages of each direction that were sealed, signed twice, or sent by
    this code; mark = {"how", "state", "text", "note"}. A received message
    with no row here came under Ed25519 alone from a peer without a card."""
    out: dict = {"in": {}, "out": {}}
    for direction in ("in", "out"):
        try:
            rows = conn.execute("SELECT message_id, how, state, note FROM logbook.comms_pq WHERE direction = ? "
                                "ORDER BY at_unix DESC LIMIT ?", (direction, int(limit))).fetchall()
        except sqlite3.Error:
            return out
        for mid, how, state, note in rows:
            text = HOW_TEXT.get(how, how)
            if state == "held":
                text = "sealed; it opens when this device is unlocked"
            elif state == "failed":
                text = "sealed; it could not be opened"
            out[direction][mid] = {"how": how, "state": state, "text": text, "note": note or ""}
    return out


def status() -> dict:
    """What the Comms page shows about sealed messages: this device, and
    each peer in the trust ring with how a message to it would go."""
    from app import peers
    m = me()
    lib_ok, lib_why = msg_seal.library()
    dev: dict = {"unlocked": m is not None, "two_keys": False, "message_key": False, "identity": None,
                 "root": None, "key_id": None, "can_make_card": False, "text": "", "library": lib_ok}
    try:
        st = pq_sign.device_status(DEVICE_INDEX)
    except Exception:
        st = {}
    dev["two_keys"], dev["message_key"] = bool(st.get("post_quantum")), bool(st.get("message_key"))
    dev["identity"], dev["root"], dev["key_id"] = st.get("fingerprint"), st.get("root"), st.get("message_key_id")
    if m is not None:                               # unlocked: the open keys say it, whatever the files say
        dev["two_keys"] = m["identity"] is not None
        dev["message_key"] = dev["two_keys"] and (m["message_key"] is not None or bool(m["problem"])
                                                  or dev["message_key"])
        dev["identity"] = m["identity"]
        if m["message_key"] is not None:
            dev["key_id"] = m["message_key"].key_id
        if dev["root"] is None and dev["two_keys"]:
            dev["root"] = pq_sign.root_of(m["signer"])
    if not dev["two_keys"]:
        dev["text"] = ("This device's signing key is Ed25519 only: its messages carry one signature and are not "
                       "sealed, and it has no contact card. Replace the signing key (Settings) to change that.")
    elif not dev["message_key"] and not lib_ok:
        dev["text"] = ("This device signs with Ed25519 + ML-DSA-87, and its key has no message key: nothing can be "
                       "sealed to it and it has no contact card. One cannot be made here: " + lib_why + ".")
    elif not dev["message_key"]:
        dev["text"] = ("This device signs with Ed25519 + ML-DSA-87, and its key has no message key (it was made "
                       "before sealed messages): nothing can be sealed to it and it has no contact card. Replace "
                       "the signing key (Settings) to get one.")
    elif not lib_ok:
        dev["text"] = "This device has a message key and cannot use it here: " + lib_why + "."
    elif m is None:
        dev["text"] = ("This device has a message key (" + msg_seal.ALG + "). It is locked: sealed messages that "
                       "arrive wait, and open when you unlock.")
    elif m["message_key"] is None:
        dev["text"] = "This device's message key cannot be used: " + (m["problem"] or "it did not open") + "."
    else:
        dev["can_make_card"] = True
        dev["text"] = ("Messages to this device are sealed with " + msg_seal.ALG + " when the sender has its "
                       "contact card; what it sends is signed with Ed25519 + ML-DSA-87.")
    out: dict = {"ok": True, "device": dev, "peers": [], "held": 0, "failed": 0, "suite": msg_seal.SUITE}
    try:
        with _connect() as conn:
            ensure(conn)
            cards = {c["pubkey_hex"]: c for c in contact_card.list_cards(conn)}
            for p in peers.list_peers(conn):
                c = cards.get(p["pubkey_hex"])
                h = how_to(c is not None, dev["two_keys"]) if p["trust_level"] != "revoked" else None
                out["peers"].append({
                    "pubkey_hex": p["pubkey_hex"], "name": p["name"], "trust_level": p["trust_level"],
                    "card": c is not None, "identity": c["identity"] if c else None, "root": c["root"] if c else None,
                    "card_added": c["added_ts"] if c else None, "gateway_url": peer_url(p.get("notes")),
                    "how": h["how"] if h else None, "text": h["text"] if h else "revoked",
                    "can_send": bool(h and h["can_send"]), "why": h["why"] if h else ""})
            for state in ("held", "failed"):
                out[state] = int(conn.execute("SELECT COUNT(*) FROM logbook.comms_pq WHERE direction = 'in' "
                                              "AND state = ?", (state,)).fetchone()[0])
            out["marks"] = marks(conn)
            out["at_rest"] = at_rest.status(conn)
    except Exception as exc:
        out["error"] = str(exc)[:160] or type(exc).__name__
    return out
