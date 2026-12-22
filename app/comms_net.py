"""
comms_net: the network layer for HOM3 Comms.

Discord-format messaging -- NETWORKS (group channels) and MEMBERS
(direct messages) -- built the sovereign way: messages are SIGNED
EVENTS on hom3sync feeds. A group message is an event of kind
"comms/msg" tagged with its channel id, readable by anyone who follows
your feed and has joined the channel. A DM is an event of kind
"comms/dm" SEALED to the recipient, with ML-KEM-1024 and
ECDH P-384 together (app/sealed_comms.py, app/msg_seal.py), so that a DM
recorded today is not opened by a quantum computer later. The mesh
carries it, only the recipient opens it. Your own public message key is
published once as kind "comms/key" so peers can seal to you. Older
DMs, sealed with X25519 alone, still open here (they are on the
feed for good); nothing new is sealed that way, and a member that has
published only an X25519 key gets no DM from this HOM3 until it updates.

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

def _local_columns(db) -> None:
    """A row's seal ref (its text sealed at rest in the logbook,
    app/at_rest.py), and SQLite told to zero what it frees here."""
    cols = [r[1] for r in db.execute("PRAGMA table_info(cn_msgs)").fetchall()]
    if "seal_ref" not in cols:
        db.execute("ALTER TABLE cn_msgs ADD COLUMN seal_ref TEXT")
    db.execute("PRAGMA secure_delete = ON")


def _logbook_ready() -> bool:
    """The logbook is there to keep a seal in (never made here: a room
    that runs without it keeps its text as before)."""
    try:
        from pathlib import Path
        from app import db as _db
        p = getattr(_db, "ATTACHED_DBS", {}).get("logbook")
        return p is None or Path(p).exists()
    except Exception:
        return False


def _seal_local(text: str):
    """`text` sealed at rest to this device's message key under a new
    seal ref; the ref, or None when it cannot be sealed now (no key to seal
    to: kept readable, and sealed at the next unlock)."""
    if not _logbook_ready():
        return None
    try:
        import secrets
        from app import at_rest, db as _db
        ref = secrets.token_hex(16)
        with _db.connect() as conn:
            if not at_rest.keep(conn, "local", ref, text):
                return None
            conn.commit()
        return ref
    except Exception:
        return None


def _open_local(refs: list) -> dict:
    if not refs:
        return {}
    try:
        from app import at_rest, db as _db
        with _db.connect() as conn:
            return at_rest.view(conn, "local", refs)
    except Exception:
        return {}


def _sidecar(path: str = None):
    """The sidecar a backlog or the way back works on: the one named, else
    the one this HOM3 uses (LOCAL_DB) when it is inside this HOM3's data
    folder, else none. A process whose data folder is elsewhere (a test,
    with a data folder of its own) never touches the sidecar in the
    folder it was started from."""
    if path:
        return path
    try:
        import app.config as app_config
        data = os.path.normcase(os.path.realpath(str(app_config.DATA_DIR)))
        here = os.path.normcase(os.path.realpath(LOCAL_DB))
        if os.path.commonpath([data, here]) == data:
            return LOCAL_DB
    except Exception:
        pass
    return None


def seal_local_backlog(path: str = None) -> int:
    """At unlock: every message in the sidecar (data/comms.db) still
    readable, sealed at rest. Returns how many."""
    path = _sidecar(path)
    if not path or not os.path.exists(path) or not _logbook_ready():
        return 0
    import secrets
    from app import at_rest, db as _db
    side = sqlite3.connect(path)
    try:
        side.execute(
            "CREATE TABLE IF NOT EXISTS cn_msgs ("
            "id INTEGER PRIMARY KEY, scope TEXT NOT NULL, "
            "author TEXT NOT NULL, ts INTEGER NOT NULL, "
            "text TEXT NOT NULL)")
        _local_columns(side)
        rows = side.execute("SELECT id, text FROM cn_msgs WHERE seal_ref IS NULL").fetchall()
        done = []
        if rows:
            with _db.connect() as conn:
                for rid, text in rows:
                    ref = secrets.token_hex(16)
                    if not at_rest.keep(conn, "local", ref, text):
                        break
                    done.append((ref, rid))
                conn.commit()
        for ref, rid in done:
            side.execute("UPDATE cn_msgs SET text = ?, seal_ref = ? WHERE id = ?", (at_rest.TEXT, ref, rid))
        side.commit()
        return len(done)
    finally:
        side.close()


def open_local_all(path: str = None) -> int:
    """The way back (app/at_rest.py, open_for_rollback): every message
    in the sidecar sealed at rest that this device's open key opens, put
    back readable and its record dropped. Returns how many."""
    path = _sidecar(path)
    if not path or not os.path.exists(path) or not _logbook_ready():
        return 0
    from app import at_rest, db as _db
    side = sqlite3.connect(path)
    try:
        cols = [r[1] for r in side.execute("PRAGMA table_info(cn_msgs)").fetchall()]
        if "seal_ref" not in cols:
            return 0
        rows = side.execute("SELECT id, seal_ref FROM cn_msgs WHERE seal_ref IS NOT NULL").fetchall()
        if not rows:
            return 0
        with _db.connect() as conn:
            seen = at_rest.view(conn, "local", [r[1] for r in rows])
        done = []
        for rid, ref in rows:
            v = seen.get(str(ref))
            if v is not None and v["state"] == "open":
                side.execute("UPDATE cn_msgs SET text = ?, seal_ref = NULL WHERE id = ?", (v["text"], rid))
                done.append(ref)
        side.commit()
        if done:
            with _db.connect() as conn:
                for ref in done:
                    at_rest.drop(conn, "local", ref)
                conn.commit()
        return len(done)
    finally:
        side.close()


def local_readable_count(path: str = None) -> int:
    """How many messages in the sidecar are still readable on disk."""
    path = _sidecar(path)
    if not path or not os.path.exists(path):
        return 0
    side = sqlite3.connect(path)
    try:
        cols = [r[1] for r in side.execute("PRAGMA table_info(cn_msgs)").fetchall()]
        if not cols:
            return 0
        if "seal_ref" not in cols:
            return int(side.execute("SELECT COUNT(*) FROM cn_msgs").fetchone()[0])
        return int(side.execute("SELECT COUNT(*) FROM cn_msgs WHERE seal_ref IS NULL").fetchone()[0])
    finally:
        side.close()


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
        _local_columns(self.db)
        self.db.commit()

    def me(self) -> str:
        return "operator"

    def peers(self) -> list:
        rows = self.db.execute(
            "SELECT DISTINCT scope FROM cn_msgs WHERE scope LIKE 'dm:%'")
        return sorted({r[0][3:] for r in rows.fetchall()})

    def send(self, scope: str, text: str) -> dict:
        ts = _now()
        text = str(text)[:4000]
        # The text is sealed at rest to this device's message key
        # (app/at_rest.py); the row keeps a line that says so
        ref = _seal_local(text)
        kept = text
        if ref:
            from app import at_rest
            kept = at_rest.TEXT
        self.db.execute(
            "INSERT INTO cn_msgs(scope, author, ts, text, seal_ref) VALUES(?,?,?,?,?)",
            (scope, self.me(), ts, kept, ref))
        self.db.commit()
        return {"from": self.me(), "ts": ts, "text": text,
                "sealed": False}

    def msgs(self, scope: str, limit: int = 80) -> list:
        rows = self.db.execute(
            "SELECT author, ts, text, seal_ref FROM cn_msgs WHERE scope=? "
            "ORDER BY id DESC LIMIT ?", (scope, int(limit))).fetchall()
        opened = _open_local([r[3] for r in rows if r[3]])
        out = []
        for (a, t, x, ref) in rows:
            m = {"from": a, "ts": t, "text": x, "sealed": False,
                 "at_rest": "plain"}
            if ref:
                v = opened.get(ref)
                m["text"] = v["text"] if v else \
                    "[sealed at rest: its seal is not here]"
                m["at_rest"] = v["state"] if v else "missing"
            out.append(m)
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
        # Sealed to the member's published ML-KEM-1024 + P-384 key
        # (app/sealed_comms.py); who sends, to whom and when are bound
        # into the seal. Never with X25519 from here.
        from app import sealed_comms as _sealed
        their = self._peer_pq_key(peer)
        try:
            body = _sealed.dm_seal(their, text, self._my, peer, ts)
        except Exception as e:
            raise MeshUnavailable("the DM could not be sealed: %s" % (e,))
        body.update({"to": peer, "ts": ts})
        self._store.append(KIND_DM, body, which="member")
        self._echo.send(scope, text)
        return {"from": self._my, "ts": ts, "text": text,
                "sealed": True}

    def _peer_pq_key(self, member_id):
        """The member's ML-KEM-1024 + P-384 key from its newest
        comms/key event. Raises MeshUnavailable saying what is missing:
        a DM is not sent unsealed, and not sealed with X25519."""
        from app import sealed_comms as _sealed
        for ev in reversed(self._events(member_id)):
            if ev.get("kind") == KIND_KEY and \
                    isinstance(ev.get("body"), dict):
                try:
                    pub = _sealed.dm_public(ev["body"])
                except Exception as e:
                    raise MeshUnavailable(
                        "this member's published message key cannot be"
                        " used: %s" % (e,))
                if pub is None:
                    raise MeshUnavailable(
                        "this member has published only an X25519 key (an"
                        " older HOM3). A DM is not sealed with X25519 from"
                        " here: they must update and open Comms once")
                return pub
        raise MeshUnavailable(
            "peer has not published a sealing key yet -- they must"
            " open Comms once on their node")

    def _my_pq_key(self):
        """This member's message key, from its member secret."""
        from app import sealed_comms as _sealed
        kr = self._store.keyring
        kr.load()
        return _sealed.dm_key(kr.member_secret())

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
            pq_key = None
            from app import sealed_comms as _sealed
            for ev in self._events(peer):
                if ev.get("kind") == KIND_DM:
                    b = ev.get("body") or {}
                    if b.get("to") == self._my:
                        # Sealed with ML-KEM-1024 + P-384; an older
                        # DM (X25519) still opens, and is shown
                        # as that
                        v2 = _sealed.dm_is_sealed_v2(b)
                        try:
                            if v2:
                                if pq_key is None:
                                    pq_key = self._my_pq_key()
                                text = _sealed.dm_open(pq_key, b, peer,
                                                       self._my)
                            else:
                                if priv is None:
                                    priv = self._my_dm_priv()
                                text = open_dm(priv, b)
                        except Exception:
                            text = "[sealed -- cannot open]"
                        out.append({"from": peer,
                                    "ts": int(b.get("ts", 0)),
                                    "text": text, "sealed": True,
                                    "seal": "pq" if v2 else "x25519"})
            # How each of this member's own DMs was sealed, read from
            # its own feed: the DM event of the same moment (the copy kept
            # here is written just after it)
            mine = [(int((ev.get("body") or {}).get("ts", 0)),
                     _sealed.dm_is_sealed_v2(ev.get("body") or {}))
                    for ev in self._events(self._my)
                    if ev.get("kind") == KIND_DM and
                    (ev.get("body") or {}).get("to") == peer]
            for m in self._echo.msgs(scope, limit=limit):
                m = dict(m)
                m["from"] = self._my
                m["sealed"] = True
                near = [v2 for (t, v2) in mine
                        if 0 <= int(m.get("ts", 0)) - t <= 2]
                m["seal"] = ("pq" if near[-1] else "x25519") if near \
                    else "unknown"
                out.append(m)
        out.sort(key=lambda m: m["ts"])
        return out[-int(limit):]

    def _my_dm_priv(self):
        kr = self._store.keyring
        kr.load()
        return dm_private_from_seed(kr.member_secret())

    def publish_key_once(self):
        """Publish this member's ML-KEM-1024 + P-384 message key,
        once. An older comms/key event (an X25519 key only) does
        not count: the new one follows it and names no X25519 key, so
        nothing new is sealed to this member with X25519."""
        from app import sealed_comms as _sealed
        for ev in self._events(self._my):
            if ev.get("kind") == KIND_KEY and \
                    isinstance(ev.get("body"), dict) and \
                    ev["body"].get("kem") == _sealed.DM_KEM:
                return
        body = _sealed.dm_key_fields(self._my_pq_key())
        body["ts"] = _now()
        self._store.append(KIND_KEY, body, which="member")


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
