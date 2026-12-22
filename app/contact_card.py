"""Contact cards: what one HOM3 hands another so that device can
check its two signatures and seal messages to it.

Why. A line in the trust ring is a 32-byte Ed25519 public key. That is
not enough to check an ML-DSA-87 signature (its
public key is 2,592 bytes) or to seal a message (the message key is
1,665 bytes), and it says nothing about which home a device belongs to.
A contact card carries all of it in one signed file.

What a card is. A statement and two signatures:
  * the statement names the device's two signing keys (Ed25519 and
    ML-DSA-87), its identity (app/pq_sign.py: SHA-256 over both), its
    message key (app/msg_seal.py: ML-KEM-1024 with P-384), the identity
    of its home's root (or nothing), the name the operator gave it,
    where it takes messages (a gateway URL, or nothing), and when the
    card was made;
  * the device signs the statement with both of its signing keys;
  * when the device key has a certificate from its home's root
    (app/root_sign.py), the card carries it, so the reader also sees
    which home the device belongs to. The two must agree: the device
    names the root in what it signs, and the root's certificate names
    the device. A card that names a root and carries no certificate from
    it, or carries a certificate from a root it does not name, is
    refused: anyone can make a root and certify someone else's device
    with it, and no one can make that device name it.
A card holds public keys and signatures only. It can travel by any
channel (a stick, an e-mail, a chat).

How a card is trusted. HOM3 checks everything a card says of itself:
both signatures, that the identity is the hash of the two keys in it,
that the message key is well formed, and the root's three signatures
when there is a certificate. None of that says who made the card:
anyone can make a card with a name on it. So a card enters the trust
ring only by the operator's hand: HOM3 shows the identity (and the home
root), the operator compares them with what the other side reads out
from their own screen, and only then adds it. HOM3 never adds a card
because a message or a network answer carried one.

What changes once a peer's card is here (app/sealed_comms.py):
  * messages to that peer are sealed to its message key and signed with
    both of this device's keys;
  * whatever arrives under that peer's Ed25519 key must carry its
    ML-DSA-87 signature too. A message with the Ed25519 signature alone
    is refused: that is what someone who had broken Ed25519 would send.

What this is not, said plainly.
  * A card does not expire and cannot be taken back by the device that
    made it. To stop trusting a peer, revoke it in the trust ring.
  * A device that replaces its signing key has new keys, a new identity
    and a new card. Its home root stays the same only if the same 24
    words made the new key; HOM3 shows when a new card's root is one it
    already knows.
  * The name and the gateway URL on a card are what its maker typed.
    The signatures show the maker's keys signed them, not that they are
    true.
  * An older device key has no message key and makes no card.

Formats, to the byte (for the other tracks).
  card        JSON: {"statement": S, "signatures": {"ed25519": hex (64
              bytes), "ml_dsa_87": base64 (4,627 bytes)}} and, when the
              device key has one, "root_certificate": the device
              certificate as app/root_sign.py writes it.
  statement   {"v": 1, "what": "HOM3 contact card", "name": text (1 to
              64 characters), "device": {"ed25519": hex, "ml_dsa_87":
              base64 (2,592 bytes), "identity": hex}, "message_key":
              {"alg": "ML-KEM-1024 + P-384", "ml_kem_1024": base64
              (1,568 bytes), "p384": hex (97 bytes), "id": hex},
              "root": the home root's identity (hex), or "" for a device
              key without a certificate, "gateway_url": text (may be
              empty), "made_unix": seconds}
  signed      each signature is over b"HOM3 contact card v1\\n" + the
              statement's canonical JSON (app/canonical.py); ML-DSA-87
              with an empty context string.
  file        the card's canonical JSON; HOM3 names it
              hom3-contact-card-<first 12 of the identity>.json.
  kept        logbook.peer_cards (pubkey_hex: the peer's Ed25519 public
              key, identity, root, key_id, card: canonical JSON,
              card_sha256, added_ts, made_unix), and a peer/v1 logbook
              entry with action "card" that names the identity, the root
              and the card's SHA-256.

ASCII-only.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

from app import mldsa_verify, msg_seal, pq_sign, root_sign

WHAT = "HOM3 contact card"
DOMAIN = b"HOM3 contact card v1\n"
MAX_CARD_BYTES = 400000
NAME_MAX = 64
URL_MAX = 300

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS logbook.peer_cards ("
    " pubkey_hex TEXT PRIMARY KEY, identity TEXT NOT NULL, root TEXT, key_id TEXT NOT NULL,"
    " card TEXT NOT NULL, card_sha256 TEXT NOT NULL, added_ts TEXT NOT NULL, made_unix INTEGER NOT NULL)",
)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX128 = re.compile(r"^[0-9a-f]{128}$")
_STATEMENT_KEYS = ("device", "gateway_url", "made_unix", "message_key", "name", "root", "v", "what")


class CardError(ValueError):
    """A contact card cannot be made, read or added. The reason is the text."""


def _canon(obj: Any) -> bytes:
    from app.canonical import canonicalize
    return canonicalize(obj)


def _b64(data: bytes) -> str:
    return base64.b64encode(bytes(data)).decode("ascii")


def _unb64(text: Any, size: int, what: str) -> bytes:
    if not isinstance(text, str):
        raise CardError("%s is not text" % what)
    try:
        raw = base64.b64decode(text.encode("ascii"), validate=True)
    except Exception:
        raise CardError("%s is not base64" % what)
    if len(raw) != size or _b64(raw) != text:
        raise CardError("%s is not %d bytes of plain base64" % (what, size))
    return raw


def clean_name(name: Any) -> str:
    """A card's name: printable ASCII, 1 to 64 characters."""
    text = " ".join(str(name or "").split())
    text = "".join(c for c in text if 32 <= ord(c) < 127)[:NAME_MAX].strip()
    if not text:
        raise CardError("give the card a name (letters, digits, spaces; up to %d characters)" % NAME_MAX)
    return text


def clean_url(url: Any) -> str:
    """Where a device takes messages: empty, or an http(s) URL."""
    text = str(url or "").strip()
    if not text:
        return ""
    if len(text) > URL_MAX or not re.match(r"^https?://[A-Za-z0-9.\-\[\]:]+(/[\x21-\x7e]*)?$", text):
        raise CardError("the gateway URL must start with http:// or https:// and have no spaces "
                        "(up to %d characters), or be left empty" % URL_MAX)
    return text


def statement_bytes(statement: dict) -> bytes:
    return DOMAIN + _canon(statement)


def card_bytes(card: dict) -> bytes:
    return _canon(card)


def card_sha256(card: dict) -> str:
    return hashlib.sha256(card_bytes(card)).hexdigest()


def file_name(card: dict) -> str:
    return "hom3-contact-card-%s.json" % card["statement"]["device"]["identity"][:12]


# ---------------------------------------------------------------- making
def make(signer: Any, message_key: Any, name: Any, gateway_url: Any = "", now: int | None = None) -> dict:
    """This device's card: `signer` is the open device signer (with its
    ML-DSA-87 key), `message_key` its open message key. Raises CardError
    when the device cannot make one; the reason says what is missing."""
    pq = getattr(signer, "pq", None)
    if pq is None:
        raise CardError("this device's signing key is Ed25519 only, so it has no contact card: a card carries two "
                        "signatures. Replace the signing key to get the second key and a message key.")
    if message_key is None:
        raise CardError("this device's key has no message key (it was made before sealed messages, or where "
                        "the cryptography package could not make one), so it has no contact card. Replace the "
                        "signing key to get one.")
    ident = pq_sign.fingerprint(signer.pubkey_hex, pq.public_bytes)
    pub = message_key.public
    cert = getattr(pq, "root_cert", None)
    statement = {
        "v": 1, "what": WHAT, "name": clean_name(name),
        "device": {"ed25519": signer.pubkey_hex, "ml_dsa_87": _b64(pq.public_bytes), "identity": ident},
        "message_key": {"alg": msg_seal.ALG, "ml_kem_1024": _b64(pub.ek), "p384": pub.point.hex(),
                        "id": pub.key_id},
        "root": (root_sign.root_identity_of(cert) or "") if cert is not None else "",
        "gateway_url": clean_url(gateway_url),
        "made_unix": int(time.time() if now is None else now),
    }
    message = statement_bytes(statement)
    card = {"statement": statement,
            "signatures": {"ed25519": signer.private_key.sign(message).hex(), "ml_dsa_87": _b64(pq.sign(message))}}
    if cert is not None:
        card["root_certificate"] = cert
    ok, why, _facts = check(card)
    if not ok:                                      # never hand out a card this code would not take
        raise CardError("the card just made does not check (%s); nothing was handed out" % why)
    return card


# ---------------------------------------------------------------- checking
def from_text(text: Any) -> dict:
    """A card from the text of a card file (or pasted text). Raises
    CardError when it is not one JSON object of a sane size."""
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("utf-8")
        except UnicodeDecodeError:
            raise CardError("this is not a contact card: it is not text")
    if not isinstance(text, str) or not text.strip():
        raise CardError("paste a contact card, or pick its file")
    if len(text) > MAX_CARD_BYTES:
        raise CardError("this is too large to be a contact card")
    try:
        card = json.loads(text)
    except ValueError:
        raise CardError("this is not a contact card: it is not JSON")
    if not isinstance(card, dict):
        raise CardError("this is not a contact card")
    return card


def _ed25519_ok(pub: bytes, message: bytes, signature: bytes) -> bool:
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        Ed25519PublicKey.from_public_bytes(pub).verify(signature, message)
        return True
    except Exception:
        return False


def check(card: Any) -> tuple[bool, str, dict]:
    """(ok, why, facts) for a card: everything it says of itself is
    checked. facts (given when ok) are what a page shows and what the
    trust ring keeps: name, ed25519, identity, root (None without a
    certificate), key_id, gateway_url, made_unix, sha256."""
    try:
        return True, "", _check(card)
    except CardError as exc:
        return False, str(exc), {}
    except Exception as exc:                        # a card is outside data: never a traceback
        return False, "the card cannot be read (%s)" % type(exc).__name__, {}


def _check(card: Any) -> dict:
    if not isinstance(card, dict) or not {"statement", "signatures"} <= set(card) \
            or not set(card) <= {"statement", "signatures", "root_certificate"}:
        raise CardError("this is not a contact card (it needs a statement and signatures, and nothing else but a "
                        "root certificate)")
    st, sigs = card["statement"], card["signatures"]
    if not isinstance(st, dict) or tuple(sorted(st)) != _STATEMENT_KEYS:
        raise CardError("the card's statement does not have the fields of a version 1 card")
    if st["v"] != 1 or isinstance(st["v"], bool) or st["what"] != WHAT:
        raise CardError("this is not a version 1 HOM3 contact card")
    if not isinstance(st["name"], str) or st["name"] != _safe(clean_name, st["name"]):
        raise CardError("the card's name is not plain text of 1 to %d characters" % NAME_MAX)
    if not isinstance(st["gateway_url"], str) or st["gateway_url"] != _safe(clean_url, st["gateway_url"]):
        raise CardError("the card's gateway URL is not an http(s) URL")
    if not isinstance(st["made_unix"], int) or isinstance(st["made_unix"], bool) or not 0 <= st["made_unix"] < 2 ** 40:
        raise CardError("the card's date is not a whole number of seconds")
    dev, mk = st["device"], st["message_key"]
    if not isinstance(dev, dict) or tuple(sorted(dev)) != ("ed25519", "identity", "ml_dsa_87"):
        raise CardError("the card's device part does not have the fields of a version 1 card")
    if not isinstance(mk, dict) or tuple(sorted(mk)) != ("alg", "id", "ml_kem_1024", "p384"):
        raise CardError("the card's message key does not have the fields of a version 1 card")
    if not (isinstance(dev["ed25519"], str) and _HEX64.match(dev["ed25519"])
            and isinstance(dev["identity"], str) and _HEX64.match(dev["identity"])):
        raise CardError("the card's Ed25519 key and identity must be 64 lowercase hex digits each")
    ed = bytes.fromhex(dev["ed25519"])
    ml = _unb64(dev["ml_dsa_87"], mldsa_verify.PUBLIC_KEY_BYTES, "the card's ML-DSA-87 key")
    if pq_sign.fingerprint(dev["ed25519"], ml) != dev["identity"]:
        raise CardError("the identity on the card is not the hash of the two keys on it")
    if mk["alg"] != msg_seal.ALG:
        raise CardError("the card's message key names %r, not %s" % (mk["alg"], msg_seal.ALG))
    ek = _unb64(mk["ml_kem_1024"], msg_seal.EK_BYTES, "the card's ML-KEM-1024 key")
    if not isinstance(mk["p384"], str) or not re.match(r"^[0-9a-f]{%d}$" % (2 * msg_seal.POINT_BYTES), mk["p384"]):
        raise CardError("the card's P-384 key must be %d lowercase hex digits" % (2 * msg_seal.POINT_BYTES))
    try:
        public = msg_seal.PublicKey(ek, bytes.fromhex(mk["p384"]))
        if msg_seal.library()[0]:
            public._objects()                       # the package's own checks of both keys, where it can
    except msg_seal.SealError as exc:
        raise CardError("the card's message key is not usable: %s" % exc)
    if mk["id"] != public.key_id:
        raise CardError("the message key id on the card is not the hash of the message key on it")
    if not isinstance(sigs, dict) or tuple(sorted(sigs)) != ("ed25519", "ml_dsa_87"):
        raise CardError("the card must carry two signatures: Ed25519 and ML-DSA-87")
    if not isinstance(sigs["ed25519"], str) or not _HEX128.match(sigs["ed25519"]):
        raise CardError("the card's Ed25519 signature must be 128 lowercase hex digits")
    sig_ml = _unb64(sigs["ml_dsa_87"], mldsa_verify.SIGNATURE_BYTES, "the card's ML-DSA-87 signature")
    message = statement_bytes(st)
    if not _ed25519_ok(ed, message, bytes.fromhex(sigs["ed25519"])):
        raise CardError("the card's Ed25519 signature does not check")
    if not pq_sign.verify_blob(ml, message, sig_ml):
        raise CardError("the card's ML-DSA-87 signature does not check")
    # the home root: named by the device in what it signed, and vouched for
    # by that root's certificate for this device. One without the other is
    # refused (a certificate alone can be made by anyone for any device).
    named = st["root"]
    if not isinstance(named, str) or (named != "" and not _HEX64.match(named)):
        raise CardError("the card's home root must be 64 lowercase hex digits, or empty")
    if "root_certificate" in card and card["root_certificate"] is None:
        raise CardError("the card's root certificate is empty")
    if named == "" and "root_certificate" in card:
        raise CardError("the card carries a root certificate, and the device that signed the card names no home "
                        "root: the certificate is not the device's own")
    if named != "" and "root_certificate" not in card:
        raise CardError("the card names a home root and carries no certificate from it")
    root = None
    if named != "":
        ok, why = root_sign.check(card["root_certificate"], dev["ed25519"], dev["identity"], named)
        if not ok:
            raise CardError("the card's root certificate does not check: %s" % why)
        root = named
    return {"name": st["name"], "ed25519": dev["ed25519"], "identity": dev["identity"], "root": root,
            "key_id": public.key_id, "gateway_url": st["gateway_url"], "made_unix": st["made_unix"],
            "sha256": card_sha256(card), "ml_dsa_87": ml, "public": public}


def _safe(fn: Any, value: Any) -> Any:
    try:
        return fn(value)
    except CardError:
        return None


def shown(facts: dict) -> dict:
    """The facts of a checked card without the key objects: what goes to a page."""
    return {k: v for k, v in facts.items() if k not in ("ml_dsa_87", "public")}


# ---------------------------------------------------------------- the peers' cards
def ensure(conn: Any) -> None:
    """The cards' table, and the trust ring's own (app/peers.py) where it
    is not there yet. One statement at a time: nothing here ends the
    caller's transaction."""
    from app import peers
    for stmt in SCHEMA:
        conn.execute(stmt)
    for stmt in peers.SCHEMA.split(";"):
        if stmt.strip():
            conn.execute(stmt)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row(conn: Any, pubkey_hex: str) -> Any:
    try:
        return conn.execute(
            "SELECT pubkey_hex, identity, root, key_id, card, card_sha256, added_ts, made_unix "
            "FROM logbook.peer_cards WHERE pubkey_hex = ?", (str(pubkey_hex).lower(),)).fetchone()
    except sqlite3.Error:
        return None


_COLS = ("pubkey_hex", "identity", "root", "key_id", "card", "card_sha256", "added_ts", "made_unix")


def _as_dict(row: Any) -> dict:
    return {k: row[i] for i, k in enumerate(_COLS)}


def has_card(conn: Any, pubkey_hex: Any) -> bool:
    return isinstance(pubkey_hex, str) and _row(conn, pubkey_hex) is not None


def get(conn: Any, pubkey_hex: Any) -> dict | None:
    """The card this device holds for the peer with that Ed25519 key,
    checked again as it is read: {"card", "facts", "added_ts"}, or None
    when there is none. Raises CardError when the stored card no longer
    checks (it was changed in the database): it is not used."""
    if not isinstance(pubkey_hex, str):
        return None
    row = _row(conn, pubkey_hex)
    if row is None:
        return None
    d = _as_dict(row)
    try:
        card = json.loads(d["card"])
    except ValueError:
        raise CardError("the contact card kept for this peer cannot be read")
    ok, why, facts = check(card)
    if not ok or facts["ed25519"] != d["pubkey_hex"] or facts["sha256"] != d["card_sha256"] \
            or facts["identity"] != d["identity"]:
        raise CardError("the contact card kept for this peer does not check any more (%s); it is not used"
                        % (why or "it is not the card that was added"))
    return {"card": card, "facts": facts, "added_ts": d["added_ts"]}


def list_cards(conn: Any) -> list:
    """What the trust ring shows of each card: no keys, nothing checked."""
    try:
        rows = conn.execute("SELECT pubkey_hex, identity, root, key_id, card, card_sha256, added_ts, made_unix "
                            "FROM logbook.peer_cards ORDER BY added_ts DESC").fetchall()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        d = _as_dict(r)
        d.pop("card")
        out.append(d)
    return out


def same_root(conn: Any, root: Any, but: str = "") -> list:
    """Names of peers whose card names this home root (other than `but`)."""
    if not root:
        return []
    try:
        rows = conn.execute(
            "SELECT t.name FROM logbook.peer_cards c JOIN logbook.trusted_nodes t ON t.pubkey_hex = c.pubkey_hex "
            "WHERE c.root = ? AND c.pubkey_hex != ? ORDER BY t.name", (root, but)).fetchall()
    except sqlite3.Error:
        return []
    return [r[0] for r in rows]


def add(conn: Any, card: Any, name: Any = "", trust_level: str = "known") -> dict:
    """Add a checked card to the trust ring, in the caller's transaction:
    the peer's row (app/peers.py), the card, and a peer/v1 logbook entry
    that names the identity, the root and the card's SHA-256. Returns
    {"action": "added" | "updated" | "same", "facts"}. Raises CardError.

    A card for an Ed25519 key that already has one replaces it only when
    it is the same device (the same identity: both keys) and not older.
    Another identity under the same Ed25519 key is refused: that is the
    card someone who had broken Ed25519 would bring."""
    from app import ops_chain, peers
    ok, why, facts = check(card)
    if not ok:
        raise CardError(why)
    if trust_level not in ("family", "trusted", "known"):
        raise CardError("trust must be family, trusted or known")
    label = clean_name(name or facts["name"])
    ensure(conn)
    pk = facts["ed25519"]
    row = _row(conn, pk)
    action = "added"
    if row is not None:
        old = _as_dict(row)
        if old["identity"] != facts["identity"]:
            raise CardError("this device already holds a card for that Ed25519 key with another identity "
                            "(%s...). The same Ed25519 key with another second key is not the same device; "
                            "nothing was changed." % old["identity"][:16])
        if old["card_sha256"] == facts["sha256"]:
            action = "same"
        elif int(old["made_unix"]) > int(facts["made_unix"]):
            raise CardError("this device already holds a newer card from that device; nothing was changed")
        else:
            action = "updated"
    peer = peers.get_peer(conn, pk)
    if peer is not None and peer.get("trust_level") == "revoked":
        raise CardError("that peer is revoked in the trust ring; nothing was changed")
    notes = _notes_with_url((peer or {}).get("notes") or "", facts["gateway_url"])
    peers.add_peer(conn, pubkey_hex=pk, name=label, trust_level=trust_level, notes=notes)
    conn.execute("UPDATE logbook.trusted_nodes SET notes = ? WHERE pubkey_hex = ?", (notes, pk))
    if action != "same":
        conn.execute(
            "INSERT INTO logbook.peer_cards (pubkey_hex, identity, root, key_id, card, card_sha256, added_ts, "
            "made_unix) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(pubkey_hex) DO UPDATE SET identity = "
            "excluded.identity, root = excluded.root, key_id = excluded.key_id, card = excluded.card, "
            "card_sha256 = excluded.card_sha256, added_ts = excluded.added_ts, made_unix = excluded.made_unix",
            (pk, facts["identity"], facts["root"], facts["key_id"], card_bytes(card).decode("utf-8"),
             facts["sha256"], _now_iso(), int(facts["made_unix"])))
        ops_chain.emit_on(conn, "peer/v1", {
            "action": "card", "pubkey": pk, "name": label, "trust_level": trust_level,
            "identity": facts["identity"], "root": facts["root"] or "", "message_key_id": facts["key_id"],
            "card_sha256": facts["sha256"]})
    return {"action": action, "facts": facts, "name": label}


def _notes_with_url(notes: str, url: str) -> str:
    """The peer's notes with its gateway_url line set to the card's (the
    line app/main.py reads to find where to send), when the card has one."""
    if not url:
        return notes
    lines = [ln for ln in str(notes).split("\n") if not ln.strip().startswith("gateway_url:")]
    lines.append("gateway_url: " + url)
    return "\n".join(ln for ln in lines if ln.strip())
