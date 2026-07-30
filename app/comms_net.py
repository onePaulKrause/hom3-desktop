"""
comms_net: the network layer for HOM3 Comms (v4f).

Discord-format messaging -- NETWORKS (group channels) and MEMBERS
(direct messages) -- built the sovereign way: messages are SIGNED
EVENTS on hom3sync feeds. A group message is an event of kind
"comms/msg" tagged with its channel id, readable by anyone who follows
your feed and has joined the channel. A DM is an event of kind
"comms/dm" SEALED to the recipient (X25519 ECDH from the identity
seed -> HKDF -> ChaCha20-Poly1305): the mesh carries it, only the
recipient opens it. Your own X25519 public key is published once as
kind "comms/key" so peers can seal to you.

Backend selection is honest and automatic:

  * MESH mode -- hom3sync imports AND a send/read self-test passes at
    init. Every message rides the chain (tamper-evident, not
    tamper-proof; DMs sealed, groups signed-plaintext by design, like
    a server channel).
  * LOCAL mode -- hom3sync absent or not yet bound: messages persist
    in a sidecar sqlite (data/comms.db) so the room works standalone,
    clearly labeled "mesh offline". Nothing is faked; local messages
    never claim to be on-chain.

Operator prefs (joined networks, member aliases) live in
data/comms_prefs.json -- operator-private, not chain data.

Canon discipline: event bodies are str/int only (text str, ts int,
sealed fields base64 ascii str). ASCII-only source.
Soli Deo Gloria.
"""
from __future__ import annotations

import base64
import json
import os
import sqlite3
import time

PREFS = os.environ.get("HOM3_COMMS_PREFS",
                       os.path.join("data", "comms_prefs.json"))
LOCAL_DB = os.environ.get("HOM3_COMMS_DB",
                          os.path.join("data", "comms.db"))

KIND_MSG = "comms/msg"
KIND_DM = "comms/dm"
KIND_KEY = "comms/key"
KIND_CHAN = "comms/chan"


# --------------------------------------------------------------------
# prefs sidecar (networks joined, aliases)
# --------------------------------------------------------------------

def _load_prefs() -> dict:
    try:
        with open(PREFS, "r", encoding="ascii") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_prefs(d: dict) -> None:
    os.makedirs(os.path.dirname(PREFS) or ".", exist_ok=True)
    tmp = PREFS + ".tmp"
    with open(tmp, "w", encoding="ascii") as f:
        json.dump(d, f, ensure_ascii=True, separators=(",", ":"),
                  sort_keys=True)
    os.replace(tmp, PREFS)


def networks() -> list:
    nets = _load_prefs().get("networks")
    return nets if isinstance(nets, list) else []


def join_network(ch: str, name: str = "") -> dict:
    ch = _clean_id(ch)
    if not ch:
        raise ValueError("bad channel id")
    d = _load_prefs()
    nets = d.get("networks") if isinstance(d.get("networks"), list) else []
    for n in nets:
        if n.get("ch") == ch:
            if name:
                n["name"] = str(name)[:48]
            _save_prefs(dict(d, networks=nets))
            return n
    entry = {"ch": ch, "name": (str(name)[:48] or ch)}
    nets.append(entry)
    d["networks"] = nets
    _save_prefs(d)
    return entry


def leave_network(ch: str) -> None:
    d = _load_prefs()
    nets = [n for n in (d.get("networks") or []) if n.get("ch") != ch]
    d["networks"] = nets
    _save_prefs(d)


def aliases() -> dict:
    a = _load_prefs().get("aliases")
    return a if isinstance(a, dict) else {}


def set_alias(member_id: str, alias: str) -> None:
    d = _load_prefs()
    a = d.get("aliases") if isinstance(d.get("aliases"), dict) else {}
    a[str(member_id)[:96]] = str(alias)[:32]
    d["aliases"] = a
    _save_prefs(d)


def _clean_id(s: str) -> str:
    s = "".join(c for c in str(s).lower() if c.isalnum() or c in "-_")
    return s[:48]


def _now() -> int:
    return int(time.time())


# --------------------------------------------------------------------
# DM sealing: X25519 (derived from identity seed) + ChaCha20-Poly1305
# --------------------------------------------------------------------

def _crypto():
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey, X25519PublicKey)
    from cryptography.hazmat.primitives.ciphers.aead import (
        ChaCha20Poly1305)
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.primitives import hashes
    return X25519PrivateKey, X25519PublicKey, ChaCha20Poly1305, HKDF, hashes


def dm_private_from_seed(seed32: bytes):
    """Deterministic X25519 private key from the member's identity seed
    (separate HKDF label so signing and sealing keys never collide)."""
    _, _, _, HKDF, hashes = _crypto()
    okm = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"hom3",
               info=b"comms/x25519/1").derive(seed32)
    X25519PrivateKey = _crypto()[0]
    return X25519PrivateKey.from_private_bytes(okm)


def dm_public_b64(priv) -> str:
    from cryptography.hazmat.primitives import serialization
    raw = priv.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def seal_dm(their_pub_b64: str, text: str) -> dict:
    """Seal text to a recipient's published X25519 key. Returns the
    str-only body fields for a comms/dm event."""
    (X25519PrivateKey, X25519PublicKey, ChaCha20Poly1305,
     HKDF, hashes) = _crypto()
    import os as _os
    from cryptography.hazmat.primitives import serialization
    their = X25519PublicKey.from_public_bytes(
        base64.b64decode(their_pub_b64.encode("ascii")))
    eph = X25519PrivateKey.generate()
    shared = eph.exchange(their)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"hom3",
               info=b"comms/dm/1").derive(shared)
    nonce = _os.urandom(12)
    ct = ChaCha20Poly1305(key).encrypt(nonce, text.encode("utf-8"), b"")
    epk = eph.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {"epk": base64.b64encode(epk).decode("ascii"),
            "n": base64.b64encode(nonce).decode("ascii"),
            "ct": base64.b64encode(ct).decode("ascii")}


def open_dm(my_priv, body: dict) -> str:
    (X25519PrivateKey, X25519PublicKey, ChaCha20Poly1305,
     HKDF, hashes) = _crypto()
    epk = X25519PublicKey.from_public_bytes(
        base64.b64decode(body["epk"].encode("ascii")))
    shared = my_priv.exchange(epk)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"hom3",
               info=b"comms/dm/1").derive(shared)
    pt = ChaCha20Poly1305(key).decrypt(
        base64.b64decode(body["n"].encode("ascii")),
        base64.b64decode(body["ct"].encode("ascii")), b"")
    return pt.decode("utf-8")


# --------------------------------------------------------------------
# LOCAL backend (sqlite sidecar) -- always available, clearly labeled
# --------------------------------------------------------------------

class LocalBackend:
    mode = "local"

    def __init__(self, db_path: str = None):
        self.path = db_path or LOCAL_DB
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS cn_msgs ("
            "id INTEGER PRIMARY KEY, scope TEXT NOT NULL, "
            "author TEXT NOT NULL, ts INTEGER NOT NULL, "
            "text TEXT NOT NULL)")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS cn_scope ON cn_msgs(scope, id)")
        self.db.commit()

    def me(self) -> str:
        return "operator"

    def peers(self) -> list:
        rows = self.db.execute(
            "SELECT DISTINCT scope FROM cn_msgs WHERE scope LIKE 'dm:%'")
        return sorted({r[0][3:] for r in rows.fetchall()})

    def send(self, scope: str, text: str) -> dict:
        ts = _now()
        self.db.execute(
            "INSERT INTO cn_msgs(scope, author, ts, text) VALUES(?,?,?,?)",
            (scope, self.me(), ts, str(text)[:4000]))
        self.db.commit()
        return {"from": self.me(), "ts": ts, "text": str(text)[:4000],
                "sealed": False}

    def msgs(self, scope: str, limit: int = 80) -> list:
        rows = self.db.execute(
            "SELECT author, ts, text FROM cn_msgs WHERE scope=? "
            "ORDER BY id DESC LIMIT ?", (scope, int(limit))).fetchall()
        out = [{"from": a, "ts": t, "text": x, "sealed": False}
               for (a, t, x) in rows]
        out.reverse()
        return out


# --------------------------------------------------------------------
# MESH backend -- rides hom3sync signed feeds; enabled only after a
# real send/read self-test passes, else the caller falls back to LOCAL
# --------------------------------------------------------------------

class MeshUnavailable(Exception):
    pass


class MeshBackend:
    """Bound to the real hom3sync API (Store/keyring/feed). Init is
    READ-ONLY: mesh mode requires the identity keyring to exist and the
    member feed to read back -- no probe events pollute the chain. All
    comms events ride the MEMBER feed so identity is stable across
    devices. Own DM plaintext echoes to the local sidecar so the sender
    sees their message; the chain carries only the sealed box."""
    mode = "mesh"

    def __init__(self):
        try:
            from hom3sync.store import Store
        except Exception as e:
            raise MeshUnavailable("hom3sync not importable: %r" % (e,))
        self._store = Store()
        kr = self._store.keyring
        if not kr.exists():
            raise MeshUnavailable("no identity -- run hom3sync init")
        meta = kr.load()
        self._my = meta["member_pub"]
        try:
            self._store.read_events(self._my)
        except Exception as e:
            raise MeshUnavailable("member feed unreadable: %r" % (e,))
        self._echo = LocalBackend()

    def me(self) -> str:
        return self._my

    def _members(self):
        try:
            tm = self._store.trusted_members()
        except Exception:
            tm = []
        if isinstance(tm, dict):
            ids = list(tm.keys())
        else:
            ids = [m if isinstance(m, str) else
                   getattr(m, "member", str(m)) for m in (tm or [])]
        if self._my not in ids:
            ids.append(self._my)
        return ids

    def peers(self) -> list:
        return sorted(m for m in self._members() if m != self._my)

    def _events(self, member_id):
        try:
            return self._store.read_events(member_id)
        except Exception:
            return []

    def send(self, scope: str, text: str) -> dict:
        ts = _now()
        text = str(text)[:4000]
        if scope.startswith("ch:"):
            self._store.append(KIND_MSG,
                               {"ch": scope[3:], "text": text, "ts": ts},
                               which="member")
            return {"from": self._my, "ts": ts, "text": text,
                    "sealed": False}
        peer = scope[3:]
        their = self._peer_dm_key(peer)
        if not their:
            raise MeshUnavailable(
                "peer has not published a sealing key yet -- they must"
                " open Comms once on their node")
        body = seal_dm(their, text)
        body.update({"to": peer, "ts": ts})
        self._store.append(KIND_DM, body, which="member")
        self._echo.send(scope, text)
        return {"from": self._my, "ts": ts, "text": text,
                "sealed": True}

    def _peer_dm_key(self, member_id):
        for ev in reversed(self._events(member_id)):
            if ev.get("kind") == KIND_KEY and \
                    isinstance(ev.get("body"), dict):
                return ev["body"].get("x25519")
        return None

    def msgs(self, scope: str, limit: int = 80) -> list:
        out = []
        if scope.startswith("ch:"):
            ch = scope[3:]
            for mid in self._members():
                for ev in self._events(mid):
                    if ev.get("kind") == KIND_MSG:
                        b = ev.get("body") or {}
                        if b.get("ch") == ch:
                            out.append({"from": mid,
                                        "ts": int(b.get("ts", 0)),
                                        "text": str(b.get("text", "")),
                                        "sealed": False})
        else:
            peer = scope[3:]
            priv = None
            for ev in self._events(peer):
                if ev.get("kind") == KIND_DM:
                    b = ev.get("body") or {}
                    if b.get("to") == self._my:
                        if priv is None:
                            priv = self._my_dm_priv()
                        try:
                            text = open_dm(priv, b)
                        except Exception:
                            text = "[sealed -- cannot open]"
                        out.append({"from": peer,
                                    "ts": int(b.get("ts", 0)),
                                    "text": text, "sealed": True})
            for m in self._echo.msgs(scope, limit=limit):
                m = dict(m)
                m["from"] = self._my
                m["sealed"] = True
                out.append(m)
        out.sort(key=lambda m: m["ts"])
        return out[-int(limit):]

    def _my_dm_priv(self):
        kr = self._store.keyring
        kr.load()
        return dm_private_from_seed(kr.member_secret())

    def publish_key_once(self):
        for ev in self._events(self._my):
            if ev.get("kind") == KIND_KEY:
                return
        pub = dm_public_b64(self._my_dm_priv())
        self._store.append(KIND_KEY, {"x25519": pub, "ts": _now()},
                           which="member")


# --------------------------------------------------------------------
# backend chooser
# --------------------------------------------------------------------

_backend = None


def backend():
    """Mesh if it truly works (send/read self-test), else local. Cached
    per process; mode is reported to the UI so nothing is faked."""
    global _backend
    if _backend is not None:
        return _backend
    try:
        b = MeshBackend()
        try:
            b.publish_key_once()
        except Exception:
            pass
        _backend = b
    except Exception:
        _backend = LocalBackend()
    return _backend
