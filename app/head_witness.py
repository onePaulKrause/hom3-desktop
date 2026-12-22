"""The outside witness: every logbook entry's head, signed with the
device key and sent where HOM3 cannot change it.

What a head is. For each entry the logbook writes, HOM3 makes a head:
  {"v": 1, "signer", "seq", "id", "kind", "ts", "prev", "hash"}
signer is the entry's key, seq its place in that key's chain (1, 2, 3...),
id its row, ts the time it says it was made, prev the hash it links to and
hash its own chain hash (what the signer's next entry carries as prev).
The head is signed with the entry's own key over b"HOM3 head v1\\n" plus
the head's canonical bytes (app/canonical.py), and kept in logbook.db
beside the entry, in the same transaction: no head, no entry.

Where heads go. Two witnesses, each on or off in Security:
  syslog  RFC 5424 lines in RFC 5425 framing, over TLS 1.2 or later, to a
          collector HOM3 does not control (port 6514 by default). Its
          certificate must match the SHA-256 pin you set, or a CA file
          you name. Each send opens a connection, sends what is waiting
          and closes with TLS's close_notify; heads count as taken when
          the collector has closed in turn, having read all before it.
          Syslog over TLS has no receipt of its own: the collector's log
          is the record.
  folder  the same lines added to hom3-heads.log in a folder you pick (a
          USB stick), flushed to the disk. HOM3 never makes the folder,
          so a stick that is not plugged in reads as missing.
Heads a witness has not taken wait in logbook.db (a restart loses none)
and go in order when it is back, 500 at a time. The syslog witness goes
through the egress guard (app/net.py): under airgap a collector off this
machine is held and no name is looked up. The folder witness keeps going.

The post-quantum seal. A head line carries an Ed25519 signature,
and a syslog line that every collector takes is 2,048 octets: an
ML-DSA-87 signature (4,627 bytes) does not fit in one. So a device whose
key signs with both keeps, per signer, a running SHA-256 over every head
it has made (each step: SHA-256 of the digest so far and the next head's
signed bytes), and with each head signs the state with ML-DSA-87:
  {"v": 1, "signer", "from", "seq", "digest"}
"from" is the first head in the digest, "seq" the last. Only the newest
seal is kept (one row per signer in logbook.witness_seals), in the
entry's own transaction: no seal, no entry. When a send has carried a
signer's newest head, the seal follows it in the same send, as four
lines of at most 2,048 octets (MSGID "seal"), each holding a part of the
signature. One seal vouches for every head from "from" to "seq": the
verifier folds the witness's own head lines and checks the signature
(scripts/verify_witness.py). A head line that someone who had broken
Ed25519 put into a collector's log is then told from the device's own:
it is under no seal. A device key that is Ed25519 only makes no seals,
and the verifier says so. Older lines are under no seal; a
seal's "from" says where sealing starts.

What it shows, said plainly. A witness holds what it was sent and, for a
collector, when it got it. An entry changed, deleted or re-signed after
its head reached a witness is caught against that witness's log
(scripts/verify_witness.py). An entry whose head has not reached it yet
is not pinned by it: a key holder can rewrite it until then, and the
verifier shows how late each head arrived. A head says an entry existed
with that hash; it says nothing about whether the entry is true. A folder
you control is not a witness against you.

Standard library, plus `cryptography` (a HOM3 dependency) for signing.
ASCII-only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import ssl
import threading
import time
from pathlib import Path
from typing import Any

HEAD_V = 1
DOMAIN = b"HOM3 head v1\n"
PRI = 134                       # facility local0 (16) * 8 + severity info (6)
APP_NAME = "hom3"
MSGID = "head"
MAX_LINE = 2048                 # RFC 5425: every receiver takes 2048 octets
MAX_FRAME = 8192                # what scripts/witness_collector.py accepts
BATCH = 500                     # heads per send
CONNECT_TIMEOUT = 5.0
IO_TIMEOUT = 10.0
PERIOD = 30.0                   # the pump looks again at least this often
BACKOFF = (5, 10, 20, 40, 60)   # seconds between tries while a witness is down
FOLDER_FILE = "hom3-heads.log"
SETTINGS_NAME = "witness.json"
DEFAULT_PORT = 6514
HEAD_KEYS = ("hash", "id", "kind", "prev", "seq", "signer", "ts", "v")
SEAL_V = 1                      # The post-quantum seal over a signer's heads
SEAL_ALG = "ML-DSA-87"
SEAL_DOMAIN = b"HOM3 head seal v1\n"
FOLD_DOMAIN = b"HOM3 head fold v1\n"
SEAL_MSGID = "seal"
SEAL_PART = 1600                # base64 characters of the signature in one line
SEAL_SIG_BYTES = 4627
SEAL_KEYS = ("alg", "digest", "from", "i", "n", "part", "seq", "signer", "v")

SCHEMA_SQL = (
    "CREATE TABLE IF NOT EXISTS logbook.witness_heads ("
    " hid INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER NOT NULL UNIQUE,"
    " signer TEXT NOT NULL, seq INTEGER NOT NULL, ts INTEGER NOT NULL, msg TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS logbook.idx_wh_signer_seq ON witness_heads(signer, seq)",
    "CREATE TABLE IF NOT EXISTS logbook.witness_sent ("
    " witness TEXT PRIMARY KEY, hid INTEGER NOT NULL DEFAULT 0, at_unix INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS logbook.witness_outages ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT, witness TEXT NOT NULL, from_unix INTEGER NOT NULL,"
    " to_unix INTEGER, error TEXT NOT NULL DEFAULT '')",
    # Each signer's newest post-quantum seal, and how far each witness has been sent it
    "CREATE TABLE IF NOT EXISTS logbook.witness_seals ("
    " signer TEXT PRIMARY KEY, from_seq INTEGER NOT NULL, seq INTEGER NOT NULL, hid INTEGER NOT NULL,"
    " digest TEXT NOT NULL, sig BLOB NOT NULL, ts INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS logbook.witness_seal_sent ("
    " witness TEXT NOT NULL, signer TEXT NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY (witness, signer))",
)


class WitnessDown(RuntimeError):
    """A witness could not take heads just now (the reason is the text)."""


# ---------------------------------------------------------------- format
def head_bytes(head: dict) -> bytes:
    from app.canonical import canonicalize
    return DOMAIN + canonicalize(head)


def make_head(*, signer_hex: str, seq: int, event_id: int, kind: str, ts: int,
              prev_hash: str, entry_hash: str) -> dict:
    return {"v": HEAD_V, "signer": str(signer_hex), "seq": int(seq), "id": int(event_id),
            "kind": str(kind), "ts": int(ts), "prev": str(prev_hash), "hash": str(entry_hash)}


def sign_head(private_key: Any, head: dict) -> str:
    return private_key.sign(head_bytes(head)).hex()


def message(head: dict, sig_hex: str) -> str:
    """The MSG part of the syslog line: canonical {"head": ..., "sig": ...}."""
    from app.canonical import canonicalize
    return canonicalize({"head": head, "sig": sig_hex}).decode("ascii")


_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX128 = re.compile(r"^[0-9a-f]{128}$")


def parse_message(text: str) -> tuple[dict, str]:
    """A head message back from text (strict). Raises ValueError."""
    obj = json.loads(text)
    if not isinstance(obj, dict) or set(obj) != {"head", "sig"}:
        raise ValueError("not a head message")
    head, sig = obj["head"], obj["sig"]
    if not isinstance(head, dict) or tuple(sorted(head)) != HEAD_KEYS:
        raise ValueError("head fields are not v1's")
    if head["v"] != HEAD_V:
        raise ValueError("head version %r" % (head["v"],))
    for k in ("signer", "prev", "hash"):
        if not isinstance(head[k], str) or not _HEX64.match(head[k]):
            raise ValueError("head %s is not 64 hex" % k)
    for k in ("seq", "id", "ts"):
        if not isinstance(head[k], int) or isinstance(head[k], bool) or head[k] < 0:
            raise ValueError("head %s is not a whole number" % k)
    if head["seq"] < 1 or not isinstance(head["kind"], str) or not head["kind"]:
        raise ValueError("head seq or kind is not valid")
    if not isinstance(sig, str) or not _HEX128.match(sig):
        raise ValueError("signature is not 128 hex")
    if message(head, sig) != text.strip():
        raise ValueError("not in canonical form")
    return head, sig


def verify_message(text: str) -> dict:
    """The head, when the message is well formed and its signature is the
    head's own signer's. Raises ValueError otherwise."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    head, sig = parse_message(text)
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(head["signer"])).verify(
            bytes.fromhex(sig), head_bytes(head))
    except (InvalidSignature, ValueError):
        raise ValueError("signature does not match the head and its signer")
    return head


def syslog_line(msg: str, ts: int, msgid: str = MSGID) -> str:
    """RFC 5424: PRI VERSION TIMESTAMP HOSTNAME APP-NAME PROCID MSGID SD MSG.
    TIMESTAMP is the time the entry says it was made; HOSTNAME is the nil
    value (the signer's key names the device)."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))
    line = "<%d>1 %s - %s - %s - %s" % (PRI, stamp, APP_NAME, msgid, msg)
    if len(line) > MAX_LINE:
        raise ValueError("a head line over %d octets" % MAX_LINE)
    return line


def frame(line: str) -> bytes:
    """RFC 5425 octet counting: MSG-LEN SP SYSLOG-MSG."""
    b = line.encode("ascii")
    return b"%d " % len(b) + b


class FrameReader:
    """RFC 5425 frames back out of a byte stream, however TLS splits it."""

    def __init__(self, max_len: int = MAX_FRAME):
        self.max_len = int(max_len)
        self._buf = b""

    def feed(self, data: bytes) -> list:
        self._buf += data
        out = []
        while self._buf:
            sp = self._buf.find(b" ", 0, 8)
            if sp < 0:
                if len(self._buf) >= 8 or not self._buf.isdigit():
                    raise ValueError("bad frame: no octet count")
                break
            digits = self._buf[:sp]
            if not digits.isdigit() or digits[:1] == b"0":
                raise ValueError("bad frame: octet count %r" % digits[:12])
            n = int(digits)
            if n > self.max_len:
                raise ValueError("oversized frame: %d octets (limit %d)" % (n, self.max_len))
            if len(self._buf) < sp + 1 + n:
                break
            out.append(self._buf[sp + 1: sp + 1 + n].decode("utf-8", "replace"))
            self._buf = self._buf[sp + 1 + n:]
        return out

    def pending(self) -> int:
        return len(self._buf)


def head_from_line(line: str) -> str | None:
    """The head message inside any syslog line or log line, or None."""
    i = line.find('{"head":')
    return line[i:].strip() if i >= 0 else None


# ---------------------------------------------------------------- the seal
def seal_start(signer_hex: str, from_seq: int) -> bytes:
    """The digest before the first head of a seal that starts at from_seq."""
    return hashlib.sha256(FOLD_DOMAIN + bytes.fromhex(signer_hex) + int(from_seq).to_bytes(8, "big")).digest()


def seal_step(digest: bytes, head: dict) -> bytes:
    """The digest after one more head: over the digest so far and the
    bytes the head's Ed25519 signature is over."""
    return hashlib.sha256(bytes(digest) + head_bytes(head)).digest()


def seal_statement(signer_hex: str, from_seq: int, seq: int, digest_hex: str) -> dict:
    return {"v": SEAL_V, "signer": str(signer_hex), "from": int(from_seq), "seq": int(seq),
            "digest": str(digest_hex)}


def seal_bytes(statement: dict) -> bytes:
    """What the ML-DSA-87 signature of a seal is over."""
    from app.canonical import canonicalize
    return SEAL_DOMAIN + canonicalize(statement)


def seal_messages(signer_hex: str, from_seq: int, seq: int, digest_hex: str, sig: bytes) -> list:
    """The MSG parts of a seal's syslog lines: canonical {"seal": {...}},
    each with one part of the signature (base64), so every line stays
    under 2,048 octets."""
    import base64
    from app.canonical import canonicalize
    text = base64.b64encode(bytes(sig)).decode("ascii")
    parts = [text[i:i + SEAL_PART] for i in range(0, len(text), SEAL_PART)]
    return [canonicalize({"seal": {"v": SEAL_V, "alg": SEAL_ALG, "signer": str(signer_hex), "from": int(from_seq),
                                   "seq": int(seq), "digest": str(digest_hex), "i": i + 1, "n": len(parts),
                                   "part": p}}).decode("ascii")
            for i, p in enumerate(parts)]


def seal_from_line(line: str) -> str | None:
    """The seal message inside any syslog line or log line, or None."""
    i = line.find('{"seal":')
    return line[i:].strip() if i >= 0 else None


_B64 = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")


def parse_seal_part(text: str) -> dict:
    """One seal line's message back from text (strict). Raises ValueError."""
    from app.canonical import canonicalize
    obj = json.loads(text)
    if not isinstance(obj, dict) or set(obj) != {"seal"}:
        raise ValueError("not a seal message")
    s = obj["seal"]
    if not isinstance(s, dict) or tuple(sorted(s)) != SEAL_KEYS:
        raise ValueError("seal fields are not v1's")
    if s["v"] != SEAL_V or isinstance(s["v"], bool) or s["alg"] != SEAL_ALG:
        raise ValueError("seal version or algorithm")
    for k in ("signer", "digest"):
        if not isinstance(s[k], str) or not _HEX64.match(s[k]):
            raise ValueError("seal %s is not 64 hex" % k)
    for k in ("from", "seq", "i", "n"):
        if not isinstance(s[k], int) or isinstance(s[k], bool) or s[k] < 1:
            raise ValueError("seal %s is not a whole number" % k)
    if s["from"] > s["seq"] or s["i"] > s["n"] or s["n"] > 8:
        raise ValueError("seal numbers do not fit together")
    if not isinstance(s["part"], str) or not 1 <= len(s["part"]) <= SEAL_PART or not _B64.match(s["part"]):
        raise ValueError("seal part is not base64")
    if canonicalize(obj).decode("ascii") != text.strip():
        raise ValueError("not in canonical form")
    return s


def assemble_seals(parts: list) -> tuple[list, int]:
    """Whole seals out of parsed parts (in any order, duplicates dropped):
    ([{"signer", "from", "seq", "digest", "sig"}], how many parts belong
    to seals that are not whole or whose signature is not %d bytes)."""
    import base64
    groups: dict = {}
    for s in parts:
        key = (s["signer"], s["from"], s["seq"], s["digest"], s["n"])
        groups.setdefault(key, {})[s["i"]] = s["part"]
    whole, loose = [], 0
    for (signer, frm, seq, digest, n), got in sorted(groups.items()):
        if sorted(got) != list(range(1, n + 1)):
            loose += len(got)
            continue
        try:
            sig = base64.b64decode("".join(got[i] for i in range(1, n + 1)).encode("ascii"), validate=True)
        except ValueError:                  # not base64 once the parts are put together
            sig = b""
        if len(sig) != SEAL_SIG_BYTES:
            loose += len(got)
            continue
        whole.append({"signer": signer, "from": frm, "seq": seq, "digest": digest, "sig": sig})
    return whole, loose


assemble_seals.__doc__ = assemble_seals.__doc__ % SEAL_SIG_BYTES


def verify_seal(seal: dict, pq_public: bytes) -> bool:
    """Whether a whole seal's ML-DSA-87 signature checks under the
    signer's post-quantum public key (app/pq_sign.py: with the package
    where it can, else in plain Python)."""
    from app import pq_sign
    return pq_sign.verify_blob(pq_public, seal_bytes(seal_statement(seal["signer"], seal["from"], seal["seq"],
                                                                    seal["digest"])), seal["sig"])


# ---------------------------------------------------------------- heads
def ensure_tables(conn: Any) -> None:
    for sql in SCHEMA_SQL:
        conn.execute(sql)


def _one(conn: Any, sql: str, args: tuple) -> Any:
    r = conn.execute(sql, args).fetchone()
    return None if r is None else r[0]


def _seq_for(conn: Any, signer_hex: str, event_id: int) -> int:
    prev_id = _one(conn, "SELECT id FROM logbook.logbook_events WHERE signer = ? AND id < ? "
                         "ORDER BY id DESC LIMIT 1", (signer_hex, event_id))
    if prev_id is None:
        return 1
    s = _one(conn, "SELECT seq FROM logbook.witness_heads WHERE event_id = ?", (prev_id,))
    if s is not None:
        return int(s) + 1
    return int(_one(conn, "SELECT COUNT(*) FROM logbook.logbook_events WHERE signer = ? AND id <= ?",
                    (signer_hex, event_id)))


def record_head(conn: Any, *, event_id: int, kind: str, ts: int, prev_hash: str,
                entry_hash: str, signer: Any) -> int:
    """logbook.emit calls this in the entry's own transaction. Raises if the
    head cannot be kept, so the entry is not kept either."""
    try:
        seq = _seq_for(conn, signer.pubkey_hex, int(event_id))
    except Exception as exc:
        if "no such table" not in str(exc):
            raise
        ensure_tables(conn)
        seq = _seq_for(conn, signer.pubkey_hex, int(event_id))
    head = make_head(signer_hex=signer.pubkey_hex, seq=seq, event_id=event_id, kind=kind,
                     ts=ts, prev_hash=prev_hash, entry_hash=entry_hash)
    msg = message(head, sign_head(signer.private_key, head))
    try:
        cur = conn.execute("INSERT INTO logbook.witness_heads (event_id, signer, seq, ts, msg) "
                           "VALUES (?, ?, ?, ?, ?)", (int(event_id), signer.pubkey_hex, seq, int(ts), msg))
    except Exception as exc:
        if "no such table" not in str(exc):
            raise
        ensure_tables(conn)
        cur = conn.execute("INSERT INTO logbook.witness_heads (event_id, signer, seq, ts, msg) "
                           "VALUES (?, ?, ?, ?, ?)", (int(event_id), signer.pubkey_hex, seq, int(ts), msg))
    hid = int(cur.lastrowid)
    pq = getattr(signer, "pq", None)
    if pq is not None:
        # The signer's post-quantum seal now covers this head too, kept
        # in this transaction: no seal, no entry
        try:
            _seal_head(conn, signer.pubkey_hex, pq, head, seq, hid, int(ts))
        except Exception as exc:
            if "no such table" not in str(exc):
                raise
            ensure_tables(conn)
            _seal_head(conn, signer.pubkey_hex, pq, head, seq, hid, int(ts))
    kick()
    return hid


def _seal_head(conn: Any, signer_hex: str, pq: Any, head: dict, seq: int, hid: int, ts: int) -> None:
    """Fold this head into the signer's running digest and sign the new
    state with ML-DSA-87. The fold goes on from the seal kept for the head
    before this one; where there is none (the signer's first head with a
    second key, or heads made in between by a HOM3 without seals), it
    starts again at this head, and the seal's "from" says so."""
    row = conn.execute("SELECT from_seq, seq, digest FROM logbook.witness_seals WHERE signer = ?",
                       (signer_hex,)).fetchone()
    if row is not None and int(row[1]) == int(seq) - 1:
        from_seq, digest = int(row[0]), seal_step(bytes.fromhex(row[2]), head)
    else:
        from_seq, digest = int(seq), seal_step(seal_start(signer_hex, seq), head)
    sig = bytes(pq.sign(seal_bytes(seal_statement(signer_hex, from_seq, seq, digest.hex()))))
    if len(sig) != SEAL_SIG_BYTES:
        raise ValueError("the seal's signature is not %d bytes" % SEAL_SIG_BYTES)
    conn.execute(
        "INSERT INTO logbook.witness_seals (signer, from_seq, seq, hid, digest, sig, ts) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(signer) DO UPDATE SET from_seq = excluded.from_seq, seq = excluded.seq, hid = excluded.hid, "
        "digest = excluded.digest, sig = excluded.sig, ts = excluded.ts",
        (signer_hex, from_seq, int(seq), int(hid), digest.hex(), sig, int(ts)))


# ---------------------------------------------------------------- settings
def _settings_path() -> Path:
    from app import config
    return Path(config.DATA_DIR) / SETTINGS_NAME


def default_settings() -> dict:
    return {"syslog": {"on": False, "host": "", "port": DEFAULT_PORT, "pin_sha256": "", "ca_file": ""},
            "folder": {"on": False, "path": ""}}


def load_settings() -> dict:
    s = default_settings()
    try:
        raw = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return s
    for part in ("syslog", "folder"):
        if isinstance(raw.get(part), dict):
            for k in s[part]:
                if k in raw[part]:
                    s[part][k] = raw[part][k]
    return s


def check_settings(new: Any) -> dict:
    """Validated settings, or ValueError naming what is wrong."""
    if not isinstance(new, dict):
        raise ValueError("settings must be an object")
    s = default_settings()
    sy, fo = new.get("syslog") or {}, new.get("folder") or {}
    if not isinstance(sy, dict) or not isinstance(fo, dict):
        raise ValueError("syslog and folder must be objects")
    s["syslog"]["on"] = bool(sy.get("on"))
    host = str(sy.get("host") or "").strip()
    if host and not re.match(r"^[A-Za-z0-9.:\-\[\]]{1,253}$", host):
        raise ValueError("collector host: letters, digits, dots, dashes or an IP address")
    s["syslog"]["host"] = host
    try:
        port = int(sy.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        raise ValueError("collector port must be a number")
    if not 1 <= port <= 65535:
        raise ValueError("collector port must be 1 to 65535")
    s["syslog"]["port"] = port
    pin = str(sy.get("pin_sha256") or "").strip().lower().replace(":", "")
    if pin and not _HEX64.match(pin):
        raise ValueError("certificate pin: the SHA-256 the collector printed (64 hex)")
    s["syslog"]["pin_sha256"] = pin
    ca = str(sy.get("ca_file") or "").strip()
    s["syslog"]["ca_file"] = ca
    if s["syslog"]["on"]:
        if not host:
            raise ValueError("to turn the collector on, give its host")
        if bool(pin) == bool(ca):
            raise ValueError("give the collector's certificate pin or a CA file (one of them)")
        if ca and not os.path.isfile(ca):
            raise ValueError("CA file not found: %s" % ca)
    s["folder"]["on"] = bool(fo.get("on"))
    path = str(fo.get("path") or "").strip()
    s["folder"]["path"] = path
    if s["folder"]["on"]:
        if not path:
            raise ValueError("to turn the folder witness on, give its folder")
        if not os.path.isdir(path):
            raise ValueError("folder not found: %s (HOM3 does not make it; plug the stick in, "
                             "or make the folder)" % path)
    return s


def save_settings(new: Any) -> dict:
    s = check_settings(new)
    p = _settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(s, indent=1, sort_keys=True), encoding="ascii")
    os.replace(tmp, p)
    kick()
    return s


def _key(kind: str, cfg: dict) -> str:
    if kind == "syslog":
        return "syslog:%s:%d" % (str(cfg.get("host") or "").lower(), int(cfg.get("port") or DEFAULT_PORT))
    return "folder:" + os.path.normcase(os.path.abspath(str(cfg.get("path") or "")))


def _label(key: str) -> str:
    kind, _, rest = key.partition(":")
    return ("collector " + rest) if kind == "syslog" else ("folder " + rest)


def witnesses(settings: dict | None = None) -> list:
    """[(key, kind, cfg)] for each witness that is on."""
    s = settings if settings is not None else load_settings()
    out = []
    for kind in ("syslog", "folder"):
        cfg = s.get(kind) or {}
        if cfg.get("on"):
            out.append((_key(kind, cfg), kind, cfg))
    return out


def required(after: dict | None = None) -> list:
    """The witnesses an action's intent must reach: each that is on now
    and stays on after the action (a witness being turned off, or moved
    to another place, is not waited for, so a dead witness can be
    turned off)."""
    now = [k for k, _, _ in witnesses()]
    if after is None:
        return now
    later = {k for k, _, _ in witnesses(after)}
    return [k for k in now if k in later]


# ---------------------------------------------------------------- delivery
def _tls_context(cfg: dict) -> ssl.SSLContext:
    if cfg.get("ca_file"):
        ctx = ssl.create_default_context(cafile=str(cfg["ca_file"]))
    else:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE     # the pin decides, below
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def send_syslog(cfg: dict, lines: list) -> None:
    """Send lines to the collector; return only when it has closed in turn.
    Raises WitnessDown (or EgressBlocked under airgap)."""
    from app import net
    host, port = str(cfg.get("host") or ""), int(cfg.get("port") or DEFAULT_PORT)
    data = b"".join(frame(x) for x in lines)
    try:
        s = net.guarded_tls_connect(host, port, _tls_context(cfg), timeout=CONNECT_TIMEOUT,
                                    why="outside witness")
    except (OSError, ssl.SSLError) as exc:
        raise WitnessDown("cannot reach %s:%d (%s)" % (host, port, _why(exc)))
    try:
        s.settimeout(IO_TIMEOUT)
        if not cfg.get("ca_file"):
            der = s.getpeercert(binary_form=True) or b""
            got = hashlib.sha256(der).hexdigest()
            if got != str(cfg.get("pin_sha256") or ""):
                raise WitnessDown("the collector's certificate does not match the pin "
                                  "(it has %s...); nothing was sent" % got[:16])
        if s.version() not in ("TLSv1.2", "TLSv1.3"):
            raise WitnessDown("the collector spoke %s; TLS 1.2 or later is required" % s.version())
        s.sendall(data)
        try:
            s.unwrap()
        except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
            pass                            # it closed after reading all
    except WitnessDown:
        raise
    except (OSError, ssl.SSLError) as exc:
        raise WitnessDown("sending to %s:%d failed (%s)" % (host, port, _why(exc)))
    finally:
        try:
            s.close()
        except Exception:
            pass


def send_folder(cfg: dict, lines: list) -> None:
    path = str(cfg.get("path") or "")
    if not os.path.isdir(path):
        raise WitnessDown("folder not found: %s (not plugged in?)" % path)
    data = "".join(x + "\n" for x in lines).encode("ascii")
    try:
        with open(os.path.join(path, FOLDER_FILE), "ab") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except OSError as exc:
        raise WitnessDown("cannot write to %s (%s)" % (path, _why(exc)))


def _why(exc: BaseException) -> str:
    t = str(exc) or exc.__class__.__name__
    return t if len(t) <= 160 else t[:157] + "..."


# ---------------------------------------------------------------- state
_send_lock = threading.Lock()
_kick = threading.Event()
_stop = threading.Event()
_thread: threading.Thread | None = None
_state: dict[str, dict] = {}
_next_try: dict[str, float] = {}
_fails: dict[str, int] = {}


def kick() -> None:
    _kick.set()


def _connect():
    from app import db
    return db.connect()


def _cursor(conn: Any, key: str) -> int:
    v = _one(conn, "SELECT hid FROM logbook.witness_sent WHERE witness = ?", (key,))
    return int(v or 0)


def _set_cursor(conn: Any, key: str, hid: int) -> None:
    conn.execute("INSERT INTO logbook.witness_sent (witness, hid, at_unix) VALUES (?, ?, ?) "
                 "ON CONFLICT(witness) DO UPDATE SET hid = excluded.hid, at_unix = excluded.at_unix",
                 (key, int(hid), int(time.time())))


def _note_ok(conn: Any, key: str) -> None:
    conn.execute("UPDATE logbook.witness_outages SET to_unix = ? WHERE witness = ? AND to_unix IS NULL",
                 (int(time.time()), key))
    _state[key] = {"ok_unix": int(time.time()), "error": "", "held": False}
    _fails.pop(key, None)
    _next_try.pop(key, None)


def _note_down(conn: Any, key: str, error: str, held: bool) -> None:
    open_id = _one(conn, "SELECT id FROM logbook.witness_outages WHERE witness = ? AND to_unix IS NULL",
                   (key,))
    if open_id is None:
        conn.execute("INSERT INTO logbook.witness_outages (witness, from_unix, error) VALUES (?, ?, ?)",
                     (key, int(time.time()), error[:300]))
    prev = _state.get(key) or {}
    _state[key] = {"ok_unix": prev.get("ok_unix"), "error": error[:300], "held": bool(held)}
    n = _fails.get(key, 0)
    _fails[key] = n + 1
    _next_try[key] = time.monotonic() + BACKOFF[min(n, len(BACKOFF) - 1)]


def _deliver(conn: Any, key: str, kind: str, cfg: dict, upto: int | None, deadline: float) -> None:
    """Send this witness its waiting heads, in order, up to hid `upto` (all
    when None). Caller holds _send_lock. Raises WitnessDown."""
    from app import egress_guard
    while time.monotonic() < deadline:
        cur = _cursor(conn, key)
        seals = _seals_due(conn, key)       # read before the heads, so each seal's head is among them or sent
        if upto is not None and cur >= upto and not any(s[3] <= cur for s in seals):
            return
        rows = conn.execute("SELECT hid, ts, msg FROM logbook.witness_heads WHERE hid > ? "
                            "ORDER BY hid LIMIT ?", (cur, BATCH)).fetchall()
        last = rows[-1][0] if rows else cur
        # A signer's newest seal goes in the send that has carried the
        # head it was made at (and every head before it)
        seals = [s for s in seals if s[3] <= last]
        if not rows and not seals:
            return
        lines = [syslog_line(r[2], r[1]) for r in rows]
        for signer_hex, from_seq, seq, _hid, digest, sig, sts in seals:
            lines += [syslog_line(m, sts, SEAL_MSGID)
                      for m in seal_messages(signer_hex, from_seq, seq, digest, sig)]
        try:
            (send_syslog if kind == "syslog" else send_folder)(cfg, lines)
        except egress_guard.EgressBlocked as exc:
            _note_down(conn, key, "held: airgap is on (%s)" % _why(exc), True)
            conn.commit()
            raise WitnessDown("held: airgap is on, and the collector is not on this machine")
        except WitnessDown as exc:
            _note_down(conn, key, str(exc), False)
            conn.commit()
            raise
        if rows:
            _set_cursor(conn, key, rows[-1][0])
        for s in seals:
            conn.execute("INSERT INTO logbook.witness_seal_sent (witness, signer, seq) VALUES (?, ?, ?) "
                         "ON CONFLICT(witness, signer) DO UPDATE SET seq = excluded.seq", (key, s[0], int(s[2])))
        _note_ok(conn, key)
        conn.commit()
        if not rows:
            return
    if upto is not None and _cursor(conn, key) < upto:
        raise WitnessDown("still sending what was waiting; try again in a moment")


def pass_once(force: bool = False, budget: float = 5.0) -> bool:
    """One round: each witness that is on gets what waits for it (for up to
    `budget` seconds each; the pump goes round again while more wait).
    Witnesses that failed lately wait out their backoff unless force.
    True when no witness failed."""
    ok, more = True, False
    if not _send_lock.acquire(timeout=0.5):
        return ok
    try:
        with _connect() as conn:
            ensure_tables(conn)
            for key, kind, cfg in witnesses():
                if not force and time.monotonic() < _next_try.get(key, 0):
                    ok = False
                    continue
                try:
                    _deliver(conn, key, kind, cfg, None, time.monotonic() + budget)
                    more = more or _pending(conn, key) > 0
                except WitnessDown:
                    ok = False
    finally:
        _send_lock.release()
    if more:
        kick()
    return ok


def _hid_for(conn: Any, event_id: int) -> int | None:
    v = _one(conn, "SELECT hid FROM logbook.witness_heads WHERE event_id = ?", (int(event_id),))
    return None if v is None else int(v)


def wait_taken(event_id: int, keys: list, timeout: float = 15.0) -> tuple[bool, str]:
    """Deliver now, in this thread, until every witness in keys has taken
    the head of entry event_id. (True, "") or (False, the reason)."""
    if not keys:
        return True, ""
    deadline = time.monotonic() + timeout
    if not _send_lock.acquire(timeout=max(0.1, timeout)):
        return False, "the witness sender is busy; try again in a moment"
    try:
        with _connect() as conn:
            ensure_tables(conn)
            hid = _hid_for(conn, event_id)
            if hid is None:
                return False, "entry %s has no head" % event_id
            by_key = {k: (kind, cfg) for k, kind, cfg in witnesses()}
            for key in keys:
                if key not in by_key:
                    return False, "%s is not on" % _label(key)
                try:
                    _deliver(conn, key, by_key[key][0], by_key[key][1], hid, deadline)
                except WitnessDown as exc:
                    return False, "%s did not take it: %s" % (_label(key), exc)
        return True, ""
    finally:
        _send_lock.release()


def ready(keys: list, timeout: float = 15.0) -> tuple[bool, str]:
    """Each witness in keys is taking heads: whatever waits for it goes now.
    Used before an action on the fail-closed list writes its intent."""
    if not keys:
        return True, ""
    deadline = time.monotonic() + timeout
    if not _send_lock.acquire(timeout=max(0.1, timeout)):
        return False, "the witness sender is busy; try again in a moment"
    try:
        with _connect() as conn:
            ensure_tables(conn)
            by_key = {k: (kind, cfg) for k, kind, cfg in witnesses()}
            for key in keys:
                if key not in by_key:
                    return False, "%s is not on" % _label(key)
                kind, cfg = by_key[key]
                try:
                    if _pending(conn, key):
                        _deliver(conn, key, kind, cfg, None, deadline)
                    else:
                        _probe(conn, key, kind, cfg)
                except WitnessDown as exc:
                    return False, "%s is not taking heads: %s" % (_label(key), exc)
                if _pending(conn, key):
                    return False, "%s is still behind; try again in a moment" % _label(key)
        return True, ""
    finally:
        _send_lock.release()


def _probe(conn: Any, key: str, kind: str, cfg: dict) -> None:
    """Nothing waits for this witness: check it is there all the same (a
    TLS connection that sends nothing, or the folder). Raises WitnessDown."""
    from app import egress_guard
    try:
        if kind == "syslog":
            send_syslog(cfg, [])
        elif not os.path.isdir(str(cfg.get("path") or "")):
            raise WitnessDown("folder not found: %s (not plugged in?)" % cfg.get("path"))
    except egress_guard.EgressBlocked as exc:
        _note_down(conn, key, "held: airgap is on (%s)" % _why(exc), True)
        conn.commit()
        raise WitnessDown("held: airgap is on, and the collector is not on this machine")
    except WitnessDown as exc:
        _note_down(conn, key, str(exc), False)
        conn.commit()
        raise
    _note_ok(conn, key)
    conn.commit()


def _pending(conn: Any, key: str) -> int:
    return int(_one(conn, "SELECT COUNT(*) FROM logbook.witness_heads WHERE hid > ?",
                    (_cursor(conn, key),)) or 0)


def _seals_due(conn: Any, key: str) -> list:
    """[(signer, from_seq, seq, hid, digest, sig, ts)]: each signer's
    newest seal that this witness has not been sent."""
    try:
        return [tuple(r) for r in conn.execute(
            "SELECT s.signer, s.from_seq, s.seq, s.hid, s.digest, s.sig, s.ts FROM logbook.witness_seals s "
            "LEFT JOIN logbook.witness_seal_sent t ON t.witness = ? AND t.signer = s.signer "
            "WHERE t.seq IS NULL OR t.seq < s.seq ORDER BY s.hid", (key,)).fetchall()]
    except Exception as exc:
        if "no such table" not in str(exc):
            raise
        return []


# ---------------------------------------------------------------- pump
def _loop() -> None:
    _stop.wait(3.0)                         # let startup finish first
    while not _stop.is_set():
        _kick.wait(PERIOD)
        if _stop.is_set():
            return
        _kick.clear()
        time.sleep(0.3)                     # gather the entries of one action
        try:
            pass_once()
        except Exception:
            pass


def start() -> dict:
    """Start the sender (main.py's startup calls it). Safe to call again."""
    global _thread
    if _thread is None or not _thread.is_alive():
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="hom3-witness", daemon=True)
        _thread.start()
    return status()


def stop() -> None:
    _stop.set()
    _kick.set()


def status() -> dict:
    s = load_settings()
    out = {"heads": 0, "witnesses": [], "behind": 0, "settings": s}
    try:
        with _connect() as conn:
            ensure_tables(conn)
            out["heads"] = int(_one(conn, "SELECT COUNT(*) FROM logbook.witness_heads", ()) or 0)
            for key, kind, cfg in witnesses(s):
                n = _pending(conn, key)
                st = _state.get(key) or {}
                row = conn.execute("SELECT from_unix, error FROM logbook.witness_outages WHERE witness = ? "
                                   "AND to_unix IS NULL ORDER BY id DESC LIMIT 1", (key,)).fetchone()
                since = row[0] if row is not None else None
                err = st.get("error") or (row[1] if row is not None else "") or ""
                at = _one(conn, "SELECT at_unix FROM logbook.witness_sent WHERE witness = ?", (key,))
                held = bool(st.get("held")) or err.startswith("held:")
                state = ("held" if held else "down") if (since is not None and n) else (
                    "behind" if n else "ok")
                out["witnesses"].append({"key": key, "kind": kind, "label": _label(key), "state": state,
                                         "behind": n, "down_since_unix": since, "last_taken_unix": at,
                                         "error": err if (since is not None and n) else ""})
                out["behind"] = max(out["behind"], n)
            out["seal"] = _seal_status(conn)
    except Exception as exc:
        out["error"] = _why(exc)
    out["text"] = _text(out)
    return out


def _seal_status(conn: Any) -> dict:
    """Whether the newest head is under a post-quantum seal, in words
    the Security page shows."""
    newest = conn.execute("SELECT signer, seq FROM logbook.witness_heads ORDER BY hid DESC LIMIT 1").fetchone()
    if newest is None:
        return {"on": False, "alg": None, "text": "No head yet."}
    row = conn.execute("SELECT from_seq, seq FROM logbook.witness_seals WHERE signer = ?", (newest[0],)).fetchone()
    if row is not None and int(row[1]) == int(newest[1]):
        return {"on": True, "alg": SEAL_ALG, "from_seq": int(row[0]), "seq": int(row[1]),
                "text": "Post-quantum seal: each send ends with an %s seal over this device's heads %d to the "
                        "newest (four more lines)." % (SEAL_ALG, int(row[0]))}
    # under no seal: say why only where it can be told (the open signer)
    try:
        from app import ops_chain
        s = ops_chain._get_session_signer()
    except Exception:
        s = None
    if s is not None and s.pubkey_hex == newest[0] and getattr(s, "pq", None) is None:
        text = ("No post-quantum seal: this device's signing key is Ed25519 only, so its head lines carry "
                "Ed25519 signatures alone.")
    elif s is not None and s.pubkey_hex == newest[0]:
        text = ("The newest head is under no post-quantum seal yet: it was made before this device sealed its "
                "heads. The seal starts with the next entry.")
    else:
        text = "The newest head is under no post-quantum seal: its line carries an Ed25519 signature alone."
    return {"on": False, "alg": None, "text": text}


def _text(st: dict) -> str:
    if st.get("error"):
        return "cannot read the heads (%s)" % st["error"]
    if not st["witnesses"]:
        return "off: no witness is on (entries are signed; their heads wait in logbook.db)"
    parts = []
    for w in st["witnesses"]:
        if w["state"] == "ok":
            parts.append("%s: up to date" % w["label"])
        elif w["state"] == "behind":
            parts.append("%s: witness behind by %d (sending)" % (w["label"], w["behind"]))
        else:
            parts.append("%s: witness behind by %d (%s)" % (w["label"], w["behind"], w["error"] or w["state"]))
    return "; ".join(parts)
