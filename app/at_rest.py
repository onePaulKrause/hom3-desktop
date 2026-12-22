"""Message bodies sealed at rest.

What it does, said in one place.
  What a message says, wherever this device keeps it, is kept sealed to
  this device's own message key -- the key app/msg_seal.py describes
  (ML-KEM-1024 with ECDH P-384, HKDF-SHA-384, AES-256-GCM), made from the
  24 words with the signing keys and opened with the PIN at unlock. The
  places:
    inbox    a message this device received (logbook.comms_inbox)
    sent     this device's own copy of a message it sent, kept so the
             sender can read it back (the Comms outbox list shows it)
    outbox   the envelope of a message already sent, given up on or
             cancelled, when that envelope carries a readable body
    reject   the start of a message the gateway refused (kept for the
             operator to look at; the logbook entry no longer holds it)
    local    a Comms DM's own copy, or a message in a room that runs
             without hom3sync (data/comms.db)
  The column that held the text holds TEXT below; logbook.at_rest holds
  the seal. A page opens a seal while the device is unlocked, and only
  then. Nothing opened is cached: a page that is drawn again opens
  again, and after a lock nothing readable stays in HOM3's memory.

  Sealing needs only the public half of the key, so a message that
  arrives while the device is locked is sealed as it arrives: the public
  key is noted at each unlock (logbook.at_rest_key). A device not
  unlocked since this update, or whose noted key belongs to a signing key
  revoked since, keeps what arrives readable until the next unlock; every
  unlock seals what is still readable on disk (rows from before this
  update too). When the signing key is replaced (Settings), every seal is
  opened with the old message key and made again to the new one, in the
  same step as the key change (app/device_key_replace.py).

  Each seal names its place and its row in its context, so a seal moved
  to another row, or another place, does not open there.

  The way back (for a rollback to an older version, which cannot open
  a seal): open_for_rollback() puts every record this device's open key
  opens back where it was, readable on disk, and pauses sealing
  (data/at_rest.json), so nothing is sealed again until resume(). This
  device's own copies of what it sent stay sealed: no older version
  keeps or shows them. Both are signed into the logbook (at_rest/v1), and
  opening is on the fail-closed list.

What this is not, said plainly.
  * A device whose key has no message key (an older key, or a package
    that cannot do ML-KEM) seals nothing: its messages stay readable on
    disk, and the Comms page says so.
  * A message on its way to a peer without a contact card travels
    readable, so its envelope waits in the outbox readable while it is
    sent and retried (24 hours at most); once sent or given up on it is
    sealed.
  * What a message says is sealed; who sent it, when, how long it is and
    between which devices are not.
  * Copies made before a row was sealed keep what they hold: a backup
    from before, a snapshot, blocks the file system freed. HOM3 tells
    SQLite to zero what it frees (secure_delete) and empties the
    logbook's write-ahead log after the backlog is sealed when nothing
    else holds it; the disk itself is the operating system's to encrypt
    (BitLocker, LUKS).
  * Whoever holds the PIN and the key files, or the 24 words, opens it.
  * HOM3 is not a validated module.

Formats, to the byte.
  record   plaintext = len(salt) (one byte, 0 or 32) || salt || UTF-8 text;
           sealed with app/msg_seal.py to this device's public message
           key; context b"HOM3 at rest v1\\n" + place + b"\\n" + row id
           (the message id; a reject's row number; a local row's seal ref)
  kept     logbook.at_rest (place, ident, key_id, sealed = enc || ct,
           at_unix); logbook.at_rest_key (id 1, ed25519, key_id, ek,
           point, at_unix): the public message key as last opened;
           logbook.comms_sent (message_id, body, salt, at_unix): a sent
           copy on a device that cannot seal, until it can

ASCII-only.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from app import msg_seal, pq_sign

DOMAIN = b"HOM3 at rest v1\n"
PLACES = ("inbox", "sent", "outbox", "reject", "local")
TEXT = "[sealed at rest: it opens on this device while it is unlocked]"
LOCKED_TEXT = "[sealed at rest: unlock this device to read it]"
NO_KEY_TEXT = "[sealed at rest: this device's message key is not open here (%s)]"
OTHER_KEY_TEXT = "[sealed at rest to a message key this device does not have (key id %s...)]"
BROKEN_TEXT = "[sealed at rest, and it does not open: %s]"
OUTBOX_NOTE = "the envelope of a message already sent, given up on or cancelled, sealed at rest"
DONE = ("sent", "delivery_failed", "cancelled")       # outbox states that send nothing more
SALT_SIZES = (0, 32)
SETTINGS_NAME = "at_rest.json"
BACK = ("inbox", "outbox", "reject")                  # the places an older version reads

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS logbook.at_rest ("
    " place TEXT NOT NULL, ident TEXT NOT NULL, key_id TEXT NOT NULL, sealed BLOB NOT NULL,"
    " at_unix INTEGER NOT NULL, PRIMARY KEY (place, ident))",
    "CREATE INDEX IF NOT EXISTS logbook.idx_at_rest_key ON at_rest(key_id)",
    "CREATE TABLE IF NOT EXISTS logbook.at_rest_key ("
    " id INTEGER PRIMARY KEY CHECK (id = 1), ed25519 TEXT NOT NULL, key_id TEXT NOT NULL,"
    " ek BLOB NOT NULL, point BLOB NOT NULL, at_unix INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS logbook.comms_sent ("
    " message_id TEXT PRIMARY KEY, body TEXT NOT NULL, salt TEXT, at_unix INTEGER NOT NULL)",
)


def ensure(conn: Any) -> None:
    for stmt in SCHEMA:
        conn.execute(stmt)


def _zero_freed(conn: Any) -> None:
    """SQLite overwrites what it frees from here on (this connection, the
    logbook file): a row that was readable and is sealed now leaves no
    readable copy in the file's free pages."""
    try:
        conn.execute("PRAGMA logbook.secure_delete = ON")
    except sqlite3.Error:
        pass


# ---------------------------------------------------------------- paused (the way back)
def _settings_path() -> Path:
    import app.config as app_config
    return Path(app_config.DATA_DIR) / SETTINGS_NAME


def paused() -> bool:
    """Sealing paused by open_for_rollback(): nothing is sealed until
    resume(). A file that cannot be read means not paused (sealed)."""
    try:
        with open(_settings_path(), "r", encoding="ascii") as f:
            return json.load(f).get("paused") is True
    except (OSError, ValueError, AttributeError):
        return False


def _set_paused(on: bool) -> None:
    p = _settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(p) + ".tmp"
    with open(tmp, "w", encoding="ascii") as f:
        json.dump({"paused": bool(on)}, f)
    os.replace(tmp, p)


# ---------------------------------------------------------------- this device's key
def _session() -> tuple:
    """(unlocked, Ed25519 public key hex or None, open MessageKey or None, why it has none)."""
    from app import ops_chain
    s = ops_chain._get_session_signer()
    if s is None:
        return False, None, None, ""
    pub = s.pubkey_hex
    return True, pub, pq_sign.message_key_for(pub), pq_sign.message_problem_for(pub)


def note_key(conn: Any, public: Any = None, ed25519_hex: Any = None) -> bool:
    """Note this device's public message key, so what arrives while it is
    locked is sealed to it: the open key's (at unlock), or the one given
    (at a key change). False when there is none to note."""
    if public is None:
        unlocked, ed, key, _why = _session()
        if key is None:
            return False
        public, ed25519_hex = key.public, ed
    ensure(conn)
    conn.execute(
        "INSERT INTO logbook.at_rest_key (id, ed25519, key_id, ek, point, at_unix) VALUES (1, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET ed25519 = excluded.ed25519, key_id = excluded.key_id, ek = excluded.ek, "
        "point = excluded.point, at_unix = excluded.at_unix",
        (str(ed25519_hex or ""), public.key_id, bytes(public.ek), bytes(public.point), int(time.time())))
    return True


def forget_key(conn: Any) -> None:
    """No key to seal to while locked (the signing key changed to one with
    no message key): what arrives stays readable until an unlock can seal it."""
    try:
        conn.execute("DELETE FROM logbook.at_rest_key")
    except sqlite3.Error:
        pass


def _noted(conn: Any) -> Any:
    """The noted public key, or None: none noted, not a valid key, or its
    signing key has been revoked since (a key change happened that did not
    note the new one): never seal to a key that may not be this device's."""
    try:
        r = conn.execute("SELECT ed25519, key_id, ek, point FROM logbook.at_rest_key WHERE id = 1").fetchone()
    except sqlite3.Error:
        return None
    if r is None:
        return None
    try:
        rv = conn.execute("SELECT revoked_ts FROM logbook.logbook_signers WHERE pubkey_hex = ?",
                          (str(r[0]),)).fetchone()
    except sqlite3.Error:
        rv = None
    if rv is not None and rv[0]:
        return None
    try:
        pub = msg_seal.PublicKey(bytes(r[2]), bytes(r[3]))
    except msg_seal.SealError:
        return None
    return pub if pub.key_id == str(r[1]) else None


def my_public(conn: Any) -> Any:
    """The public message key to seal to now, or None. Unlocked: the open
    key's (None when this device's key has none: never a noted one then).
    Locked: the one noted at the last unlock."""
    unlocked, _ed, key, _why = _session()
    if unlocked:
        return key.public if key is not None else None
    return _noted(conn)


# ---------------------------------------------------------------- one record
def _aad(place: str, ident: Any) -> bytes:
    if place not in PLACES:
        raise ValueError("not a place HOM3 seals at rest: %r" % (place,))
    return DOMAIN + place.encode("ascii") + b"\n" + str(ident).encode("utf-8")


def make(conn: Any, place: str, ident: Any, text: Any, salt: bytes = b"", public: Any = None) -> tuple | None:
    """(key_id, sealed bytes) of `text` (and `salt`) sealed to this
    device's message key for this place and row, or None when it cannot
    be sealed now (no key to seal to, a package that cannot, or sealing
    paused for a rollback)."""
    if paused():
        return None
    pub = public if public is not None else my_public(conn)
    if pub is None:
        return None
    return _seal_to(pub, place, ident, text, salt)


def _seal_to(pub: Any, place: str, ident: Any, text: Any, salt: bytes = b"") -> tuple | None:
    salt = bytes(salt or b"")
    if len(salt) not in SALT_SIZES:
        raise ValueError("a salt kept at rest is 0 or 32 bytes")
    plain = bytes([len(salt)]) + salt + str(text).encode("utf-8")
    try:
        enc, ct = msg_seal.seal(pub, plain, _aad(place, ident))
    except msg_seal.SealError:
        return None
    return pub.key_id, enc + ct


def put(conn: Any, place: str, ident: Any, sealed: tuple) -> None:
    ensure(conn)
    _aad(place, ident)
    conn.execute("INSERT OR REPLACE INTO logbook.at_rest (place, ident, key_id, sealed, at_unix) "
                 "VALUES (?, ?, ?, ?, ?)", (place, str(ident), sealed[0], sealed[1], int(time.time())))


def keep(conn: Any, place: str, ident: Any, text: Any, salt: bytes = b"", public: Any = None) -> bool:
    """Seal and keep `text` for this place and row. False (nothing kept)
    when it cannot be sealed now: the caller keeps it readable."""
    sealed = make(conn, place, ident, text, salt, public)
    if sealed is None:
        return False
    put(conn, place, ident, sealed)
    return True


def has(conn: Any, place: str, ident: Any) -> bool:
    try:
        return conn.execute("SELECT 1 FROM logbook.at_rest WHERE place = ? AND ident = ?",
                            (place, str(ident))).fetchone() is not None
    except sqlite3.Error:
        return False


def drop(conn: Any, place: str, ident: Any) -> None:
    _zero_freed(conn)
    conn.execute("DELETE FROM logbook.at_rest WHERE place = ? AND ident = ?", (place, str(ident)))


def _plain(key: Any, place: str, ident: Any, blob: bytes) -> tuple:
    """(text, salt) of one record. Raises msg_seal.SealError."""
    blob = bytes(blob)
    plain = key.open(blob[:msg_seal.ENC_BYTES], blob[msg_seal.ENC_BYTES:], _aad(place, ident))
    if not plain or plain[0] not in SALT_SIZES or len(plain) < 1 + plain[0]:
        raise msg_seal.SealError("the record is not in the form HOM3 writes")
    n = plain[0]
    try:
        return plain[1 + n:].decode("utf-8"), plain[1:1 + n]
    except UnicodeDecodeError:
        raise msg_seal.SealError("the record's text is not UTF-8")


def view(conn: Any, place: str, idents: Any) -> dict:
    """{ident: {"state", "text", "salt"}} for each of these rows that has a
    record. state: open (the text is the message), locked, no_key (the
    device is unlocked and its message key is not open), other_key,
    broken. Rows with no record are not in the answer."""
    idents = [str(i) for i in idents]
    if not idents:
        return {}
    found = []
    try:
        for i in range(0, len(idents), 400):
            part = idents[i:i + 400]
            found += conn.execute("SELECT ident, key_id, sealed FROM logbook.at_rest WHERE place = ? AND ident IN (%s)"
                                  % ",".join("?" * len(part)), [place] + part).fetchall()
    except sqlite3.Error:
        return {}
    if not found:
        return {}
    unlocked, _ed, key, why = _session()
    out = {}
    for ident, key_id, blob in found:
        if not unlocked:
            out[ident] = {"state": "locked", "text": LOCKED_TEXT, "salt": b""}
        elif key is None:
            out[ident] = {"state": "no_key", "text": NO_KEY_TEXT % (why or "it has none, or it did not open"),
                          "salt": b""}
        elif key.key_id != key_id:
            out[ident] = {"state": "other_key", "text": OTHER_KEY_TEXT % str(key_id)[:16], "salt": b""}
        else:
            try:
                text, salt = _plain(key, place, ident, blob)
                out[ident] = {"state": "open", "text": text, "salt": salt}
            except msg_seal.SealError as exc:
                out[ident] = {"state": "broken", "text": BROKEN_TEXT % str(exc)[:160], "salt": b""}
    return out


def show_rows(conn: Any, place: str, rows: list, ident_field: str, text_field: str) -> list:
    """Rows (dicts) as a page shows them: the text of each row that has a
    record replaced by what it opens to now (or why it does not), and
    "at_rest" set on every row: the record's state, or "plain"."""
    seen = view(conn, place, [r.get(ident_field) for r in rows if r.get(ident_field) is not None])
    for r in rows:
        v = seen.get(str(r.get(ident_field)))
        if v is None:
            r["at_rest"] = "plain"
        else:
            r[text_field] = v["text"]
            r["at_rest"] = v["state"]
    return rows


# ---------------------------------------------------------------- the sender's copy
def keep_copy(conn: Any, message_id: str, text: Any, salt: bytes = b"") -> str:
    """The sender's own copy of a message it sent: "sealed", or "plain"
    (kept readable in logbook.comms_sent on a device that cannot seal yet;
    the next unlock that can seals it)."""
    if keep(conn, "sent", message_id, text, salt):
        return "sealed"
    ensure(conn)
    conn.execute("INSERT OR REPLACE INTO logbook.comms_sent (message_id, body, salt, at_unix) VALUES (?, ?, ?, ?)",
                 (str(message_id), str(text), bytes(salt or b"").hex() or None, int(time.time())))
    return "plain"


def _envelope_body(text: Any) -> str | None:
    """The body of a plain envelope (JSON text), or None."""
    try:
        env = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return None
    if isinstance(env, dict) and isinstance(env.get("body"), str):
        return env["body"]
    return None


def show_copies(conn: Any, rows: list) -> list:
    """Outbox rows (dicts) with "copy" (what this device sent, as it opens
    now, or a line that says why not) and "copy_state" (open, locked,
    no_key, other_key, broken, plain, or none: no copy is here)."""
    mids = [str(r.get("message_id")) for r in rows if r.get("message_id")]
    sent = view(conn, "sent", mids)
    env = view(conn, "outbox", [m for m in mids if m not in sent])
    raw = {}
    try:
        for i in range(0, len(mids), 400):
            part = mids[i:i + 400]
            raw.update({str(a): b for a, b in conn.execute(
                "SELECT message_id, body FROM logbook.comms_sent WHERE message_id IN (%s)"
                % ",".join("?" * len(part)), part).fetchall()})
    except sqlite3.Error:
        pass
    for r in rows:
        mid = str(r.get("message_id"))
        if mid in sent:
            r["copy"], r["copy_state"] = sent[mid]["text"], sent[mid]["state"]
        elif mid in raw:
            r["copy"], r["copy_state"] = raw[mid], "plain"
        elif mid in env:
            body = _envelope_body(env[mid]["text"]) if env[mid]["state"] == "open" else None
            r["copy"], r["copy_state"] = (body, "open") if body is not None else (env[mid]["text"], env[mid]["state"])
        else:
            body = _envelope_body(r.get("envelope_json"))
            if body is not None:
                r["copy"], r["copy_state"] = body, "plain"
            else:
                r["copy"] = ("[no copy here: this message was sealed to the peer before HOM3 kept a copy for its "
                             "sender]")
                r["copy_state"] = "none"
    return rows


# ---------------------------------------------------------------- the outbox
def placeholder(message_id: str) -> str:
    """What an outbox row's envelope says while its envelope is sealed at rest."""
    return json.dumps({"what": "HOM3 at rest", "v": 1, "message_id": str(message_id), "note": OUTBOX_NOTE},
                      sort_keys=True, separators=(",", ":"))


def is_placeholder(text: Any) -> bool:
    try:
        env = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return False
    return isinstance(env, dict) and env.get("what") == "HOM3 at rest"


def seal_outbox(conn: Any, message_id: str) -> bool:
    """A finished message's envelope (sent, given up on, cancelled) sealed
    at rest when it carries a readable body. True when it is sealed now or
    carries none to seal; False when it is not finished or cannot be
    sealed now (the next unlock tries again)."""
    try:
        r = conn.execute("SELECT status, envelope_json FROM logbook.comms_outbox WHERE message_id = ?",
                         (str(message_id),)).fetchone()
    except sqlite3.Error:
        return False
    if r is None or r[0] not in DONE:
        return False
    if _envelope_body(r[1]) is None:
        return True
    sealed = make(conn, "outbox", message_id, r[1])
    if sealed is None:
        return False
    _zero_freed(conn)
    put(conn, "outbox", message_id, sealed)
    conn.execute("UPDATE logbook.comms_outbox SET envelope_json = ? WHERE message_id = ?",
                 (placeholder(message_id), str(message_id)))
    return True


def restore_outbox(conn: Any, message_id: str) -> bool:
    """Before a manual retry: a sealed envelope put back in the outbox so it
    can be sent again. True when there is nothing to put back or it is put
    back; False when it is sealed and cannot be opened now."""
    try:
        r = conn.execute("SELECT status FROM logbook.comms_outbox WHERE message_id = ?",
                         (str(message_id),)).fetchone()
    except sqlite3.Error:
        r = None
    if r is None or r[0] not in ("delivery_failed", "retrying", "cancelled"):
        return True                                 # not one a retry takes: left as it is
    v = view(conn, "outbox", [message_id]).get(str(message_id))
    if v is None:
        return True
    if v["state"] != "open":
        return False
    conn.execute("UPDATE logbook.comms_outbox SET envelope_json = ? WHERE message_id = ?",
                 (v["text"], str(message_id)))
    drop(conn, "outbox", message_id)
    return True


# ---------------------------------------------------------------- at unlock, at a key change
def _tables(conn: Any) -> set:
    try:
        return {r[0] for r in conn.execute("SELECT name FROM logbook.sqlite_master WHERE type = 'table'").fetchall()}
    except sqlite3.Error:
        return set()


def _inbox_backlog(conn: Any) -> list:
    """Inbox rows that hold a readable body and no record: (id, message_id,
    body, salt hex or None). A message still sealed to this device by its
    sender (held), or one that could not be opened, holds no body."""
    have = _tables(conn)
    if "comms_inbox" not in have:
        return []
    sql = "SELECT i.id, i.message_id, i.body, %s FROM logbook.comms_inbox i" % (
        "q.salt" if "comms_pq" in have else "NULL")
    where = []
    if "comms_pq" in have:
        sql += " LEFT JOIN logbook.comms_pq q ON q.message_id = i.message_id AND q.direction = 'in'"
        where.append("(q.state IS NULL OR q.state NOT IN ('held', 'failed'))")
    if "at_rest" in have:
        where.append("NOT EXISTS (SELECT 1 FROM logbook.at_rest a WHERE a.place = 'inbox' "
                     "AND a.ident = i.message_id)")
    if where:
        sql += " WHERE " + " AND ".join(where)
    try:
        return [tuple(r) for r in conn.execute(sql).fetchall()]
    except sqlite3.Error:
        return []


def seal_backlog(conn: Any) -> dict:
    """Seal every message body still readable on disk (older rows, or
    rows from while no key was noted): the inbox, the sender's copies
    kept readable, finished envelopes in the outbox, and the rejects'
    previews. Needs a key to seal to; in the caller's transaction."""
    out = {"inbox": 0, "sent": 0, "outbox": 0, "reject": 0}
    pub = my_public(conn)
    if pub is None or paused():
        return out
    ensure(conn)
    _zero_freed(conn)
    for row_id, mid, body, salt_hex in _inbox_backlog(conn):
        try:
            salt = bytes.fromhex(salt_hex) if salt_hex else b""
        except ValueError:
            salt = b""
        if len(salt) not in SALT_SIZES:
            salt = b""
        if not keep(conn, "inbox", mid, body if body is not None else "", salt, pub):
            return out
        conn.execute("UPDATE logbook.comms_inbox SET body = ? WHERE id = ?", (TEXT, row_id))
        try:
            conn.execute("UPDATE logbook.comms_pq SET salt = NULL WHERE message_id = ? AND direction = 'in'", (mid,))
        except sqlite3.Error:
            pass
        out["inbox"] += 1
    try:
        copies = conn.execute("SELECT message_id, body, salt FROM logbook.comms_sent").fetchall()
    except sqlite3.Error:
        copies = []
    for mid, body, salt_hex in copies:
        try:
            salt = bytes.fromhex(salt_hex) if salt_hex else b""
        except ValueError:
            salt = b""
        if not keep(conn, "sent", mid, body, salt if len(salt) in SALT_SIZES else b"", pub):
            return out
        conn.execute("DELETE FROM logbook.comms_sent WHERE message_id = ?", (mid,))
        out["sent"] += 1
    try:
        finished = conn.execute("SELECT message_id FROM logbook.comms_outbox WHERE status IN (?, ?, ?) "
                                "AND envelope_json LIKE '%\"body\"%'", DONE).fetchall()
    except sqlite3.Error:
        finished = []
    for (mid,) in finished:
        if not has(conn, "outbox", mid) and seal_outbox(conn, mid):
            out["outbox"] += 1
    try:
        rejects = conn.execute(
            "SELECT r.id, r.body_preview FROM logbook.comms_rejects r WHERE r.body_preview IS NOT NULL "
            "AND r.body_preview != '' AND NOT EXISTS (SELECT 1 FROM logbook.at_rest a WHERE a.place = 'reject' "
            "AND a.ident = CAST(r.id AS TEXT))").fetchall()
    except sqlite3.Error:
        rejects = []
    for rid, preview in rejects:
        if not keep(conn, "reject", rid, preview, b"", pub):
            return out
        conn.execute("UPDATE logbook.comms_rejects SET body_preview = ? WHERE id = ?", (TEXT, rid))
        out["reject"] += 1
    return out


def empty_log(conn: Any) -> None:
    """After a commit that sealed rows: copy the logbook's write-ahead log
    into the file and empty it, when nothing else holds it (best effort;
    the copies the log held are overwritten in the file)."""
    try:
        conn.execute("PRAGMA logbook.wal_checkpoint(TRUNCATE)").fetchall()
    except sqlite3.Error:
        pass


def reseal(conn: Any, old_key: Any, new_public: Any, new_ed25519: Any = None) -> dict:
    """At a signing key change: every record made to the old message key
    opened with it and sealed again to the new one, and the new public key
    noted (or none noted, when the new key has none). In the caller's
    transaction; raises msg_seal.SealError if a record that should open
    does not (nothing changes then)."""
    out = {"resealed": 0, "other_key": 0}
    ensure(conn)
    if old_key is not None and new_public is not None and old_key.key_id != new_public.key_id:
        _zero_freed(conn)
        keys = conn.execute("SELECT place, ident FROM logbook.at_rest WHERE key_id = ?",
                            (old_key.key_id,)).fetchall()
        for place, ident in keys:
            blob = conn.execute("SELECT sealed FROM logbook.at_rest WHERE place = ? AND ident = ?",
                                (place, ident)).fetchone()[0]
            text, salt = _plain(old_key, place, ident, blob)
            sealed = _seal_to(new_public, place, ident, text, salt)
            if sealed is None:
                raise msg_seal.SealError("a record could not be sealed to the new key")
            conn.execute("UPDATE logbook.at_rest SET key_id = ?, sealed = ?, at_unix = ? WHERE place = ? AND ident = ?",
                         (sealed[0], sealed[1], int(time.time()), place, ident))
            out["resealed"] += 1
    if new_public is not None:
        note_key(conn, new_public, new_ed25519)
    else:
        forget_key(conn)
    want = new_public.key_id if new_public is not None else ""
    out["other_key"] = int(conn.execute("SELECT COUNT(*) FROM logbook.at_rest WHERE key_id != ?",
                                        (want,)).fetchone()[0])
    return out


# ---------------------------------------------------------------- the way back
def open_all(conn: Any) -> dict:
    """Each record of the inbox, the outbox and the rejects that this
    device's open key opens, put back in its row as an older version keeps it
    (readable on disk) and dropped; sealing paused first, so nothing is
    sealed again until resume(). A record whose row is gone or holds
    something else, or that is sealed to another key, is kept. In the
    caller's transaction. Raises ValueError with why (nothing changes)."""
    unlocked, _ed, key, why = _session()
    if not unlocked:
        raise ValueError("unlock this device first: its message key opens the seals")
    if key is None:
        raise ValueError("this device's message key is not open here" + (": " + why if why else ""))
    _set_paused(True)
    ensure(conn)
    out = {"inbox": 0, "outbox": 0, "reject": 0, "kept_sealed": 0}
    rows = conn.execute("SELECT place, ident, key_id, sealed FROM logbook.at_rest WHERE place IN (?, ?, ?)",
                        BACK).fetchall()
    for place, ident, key_id, blob in rows:
        if key_id != key.key_id:
            out["kept_sealed"] += 1
            continue
        try:
            text, salt = _plain(key, place, ident, blob)
        except msg_seal.SealError:
            out["kept_sealed"] += 1
            continue
        try:
            if place == "inbox":
                cur = conn.execute("UPDATE logbook.comms_inbox SET body = ? WHERE message_id = ? AND body = ?",
                                   (text, ident, TEXT))
                if cur.rowcount and salt:
                    conn.execute("UPDATE logbook.comms_pq SET salt = ? WHERE message_id = ? AND direction = 'in' "
                                 "AND salt IS NULL", (salt.hex(), ident))
            elif place == "outbox":
                cur = conn.execute("UPDATE logbook.comms_outbox SET envelope_json = ? WHERE message_id = ? "
                                   "AND envelope_json = ?", (text, ident, placeholder(ident)))
            else:
                cur = conn.execute("UPDATE logbook.comms_rejects SET body_preview = ? WHERE id = ? "
                                   "AND body_preview = ?", (text, int(ident), TEXT))
        except (sqlite3.Error, ValueError):
            out["kept_sealed"] += 1
            continue
        if cur.rowcount:
            conn.execute("DELETE FROM logbook.at_rest WHERE place = ? AND ident = ?", (place, ident))
            out[place] += 1
        else:
            out["kept_sealed"] += 1
    return out


def _entry(action: str, counts: dict) -> None:
    try:
        from app import ops_chain
        ops_chain.emit("at_rest/v1", dict({"action": action}, **{k: int(v) for k, v in counts.items()}))
    except Exception:
        pass


def open_for_rollback() -> dict:
    """The way back: open_all() on its own connection and committed, then
    the rooms' messages (data/comms.db), then the logbook entry. Raises
    ValueError with why."""
    from app import db
    with db.connect() as conn:
        out = open_all(conn)
        conn.commit()
    try:
        from app import comms_net
        out["local"] = int(comms_net.open_local_all())
    except Exception:
        out["local"] = 0
    _entry("opened for a rollback", out)
    return out


def resume() -> dict:
    """Sealing again after open_for_rollback(): the pause lifted and what is
    readable sealed now (when this device can seal), then the entry."""
    _set_paused(False)
    from app import db
    with db.connect() as conn:
        out = seal_backlog(conn)
        conn.commit()
        empty_log(conn)
    try:
        from app import comms_net
        out["local"] = int(comms_net.seal_local_backlog())
    except Exception:
        out["local"] = 0
    _entry("sealing resumed", out)
    return out


# ---------------------------------------------------------------- for the page
def _count(conn: Any, sql: str, args: tuple = ()) -> int:
    try:
        return int(conn.execute(sql, args).fetchone()[0])
    except sqlite3.Error:
        return 0


def status(conn: Any) -> dict:
    """What the Comms page says about messages at rest on this device."""
    unlocked, _ed, key, why = _session()
    pub = my_public(conn)
    lib_ok, lib_why = msg_seal.library()
    is_paused = paused()
    out = {"sealing": pub is not None and not is_paused, "unlocked": unlocked,
           "key_id": pub.key_id if pub is not None else None, "paused": is_paused,
           "can_open": bool(unlocked and key is not None and not is_paused),
           "alg": msg_seal.ALG, "suite": msg_seal.SUITE, "sealed": 0, "other_key": 0, "readable": 0,
           "waiting_to_go": 0, "text": ""}
    out["sealed"] = _count(conn, "SELECT COUNT(*) FROM logbook.at_rest")
    if pub is not None:
        out["other_key"] = _count(conn, "SELECT COUNT(*) FROM logbook.at_rest WHERE key_id != ?", (pub.key_id,))
    inbox = len(_inbox_backlog(conn))
    sent = _count(conn, "SELECT COUNT(*) FROM logbook.comms_sent")
    finished = _count(conn, "SELECT COUNT(*) FROM logbook.comms_outbox WHERE status IN (?, ?, ?) "
                            "AND envelope_json LIKE '%\"body\"%'", DONE)
    rejects = _count(conn, "SELECT COUNT(*) FROM logbook.comms_rejects r WHERE r.body_preview IS NOT NULL AND "
                           "r.body_preview != ''" + (" AND NOT EXISTS (SELECT 1 FROM logbook.at_rest a WHERE "
                           "a.place = 'reject' AND a.ident = CAST(r.id AS TEXT))" if "at_rest" in _tables(conn)
                                                     else ""))
    local = 0
    try:
        from app import comms_net
        local = int(comms_net.local_readable_count())
    except Exception:
        local = 0
    out["readable"] = inbox + sent + finished + rejects + local
    out["waiting_to_go"] = _count(conn, "SELECT COUNT(*) FROM logbook.comms_outbox WHERE status IN "
                                        "('pending', 'retrying') AND envelope_json LIKE '%\"body\"%'")
    if is_paused:
        t = ("Sealing at rest is PAUSED (messages were opened for a rollback): message bodies on this device are "
             "readable on disk, %d of them, and nothing is sealed until you press \"seal them again\"."
             % out["readable"])
        if out["sealed"]:
            t += (" %d stay sealed (this device's own copies of what it sent, or sealed to another key)."
                  % out["sealed"])
    elif pub is not None:
        t = ("Message bodies on this device are sealed at rest to its own message key (%s): they open only while it "
             "is unlocked. %d sealed." % (msg_seal.ALG, out["sealed"] - out["other_key"]))
        if not unlocked:
            t += " It is locked: what arrives now is sealed as it arrives."
        if out["readable"]:
            t += " %d still readable on disk: they are sealed at the next unlock." % out["readable"]
        if out["waiting_to_go"]:
            t += (" %d wait in the outbox readable: they go to peers without a contact card, readable on the way, "
                  "and are sealed once sent or given up on." % out["waiting_to_go"])
        if out["other_key"]:
            t += " %d are sealed to a message key this device does not have, and do not open." % out["other_key"]
    elif unlocked and not lib_ok:
        t = ("Message bodies are NOT sealed at rest: they stay readable on disk. Sealing needs ML-KEM, and here: "
             + lib_why + ".")
    elif unlocked and key is None and why:
        t = "Message bodies are NOT sealed at rest: this device's message key cannot be used here: " + why + "."
    elif unlocked:
        t = ("Message bodies are NOT sealed at rest: this device's key has no message key, so what it keeps stays "
             "readable on disk. Replace the signing key (Settings) to get one; the next unlock then seals what is "
             "here.")
    else:
        t = ("This device is locked and has noted no message key to seal to: what arrives stays readable on disk "
             "until an unlock seals it.")
    if pub is None and out["sealed"] and not is_paused:
        t += " %d are sealed already: they open only with the message key they were sealed to." % out["sealed"]
    out["text"] = t
    return out
