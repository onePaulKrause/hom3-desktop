"""ots -- OpenTimestamps proofs, read and written with no library.

The logbook sends each anchor batch's Merkle root to OpenTimestamps
calendars. A calendar answers with a small binary proof: steps (append
these bytes, prepend those, hash) that lead from the root to a commitment
the calendar keeps and, once it is in Bitcoin, on to a block's Merkle
root. This module reads and writes that format (the v1 serialization of
the python-opentimestamps reference client), checks a Bitcoin block
header, and knows which calendars HOM3 will ask. Standard library only.

The format, in short:
  timestamp   := (0xff item)* item        0xff: one more branch follows
  item        := 0x00 attestation | op timestamp
  attestation := tag (8 bytes) varbytes(payload)
  op          := 0xf0 varbytes (append) | 0xf1 varbytes (prepend)
                 | 0xf2 (reverse) | 0xf3 (hexlify)
                 | 0x02 sha1 | 0x03 ripemd160 | 0x08 sha256 | 0x67 keccak256
  varuint     := base 128, low 7 bits first, high bit = more follows
  varbytes    := varuint(length) bytes
A pending attestation's payload is varbytes(the calendar's address). A
Bitcoin attestation's payload is varuint(block height), and the message at
that point must be that block's Merkle root.

A timestamp is kept here as a plain tree of dicts:
  {"msg": bytes, "atts": [(tag, payload)], "ops": [(op, arg, child)]}
Everything is bounded (bytes, steps, branches) and nothing recurses, so a
hostile answer cannot exhaust memory or the stack. ASCII-only.
"""
from __future__ import annotations

import hashlib
import re

MAX_BYTES = 16384        # one serialized timestamp (a real one is under 3 KB)
MAX_MSG = 4096           # a message at any step
MAX_ARG = 4096           # bytes appended or prepended in one step
MAX_STEPS = 2000         # steps in one timestamp, all branches together
MAX_BRANCHES = 64        # branches open at once
MAX_PAYLOAD = 8192       # an attestation's payload
MAX_URI = 1000

TAG_PENDING = bytes.fromhex("83dfe30d2ef90c8e")
TAG_BITCOIN = bytes.fromhex("0588960d73d71901")
TAG_LITECOIN = bytes.fromhex("06869a0d73d71b45")
MAGIC = b"\x00OpenTimestamps\x00\x00Proof\x00\xbf\x89\xe2\xe8\x84\xe8\x92\x94"

OP_APPEND, OP_PREPEND, OP_REVERSE, OP_HEXLIFY = 0xF0, 0xF1, 0xF2, 0xF3
OP_SHA1, OP_RIPEMD160, OP_SHA256, OP_KECCAK256 = 0x02, 0x03, 0x08, 0x67
OP_NAMES = {OP_APPEND: "append", OP_PREPEND: "prepend", OP_REVERSE: "reverse", OP_HEXLIFY: "hexlify",
            OP_SHA1: "sha1", OP_RIPEMD160: "ripemd160", OP_SHA256: "sha256", OP_KECCAK256: "keccak256"}
OP_TAGS = {v: k for k, v in OP_NAMES.items()}
_WITH_ARG = (OP_APPEND, OP_PREPEND)

# The calendars HOM3 will ask for a finished proof: the address must be one a
# public calendar answer names (the reference client's own default list).
CALENDAR_SUFFIXES = (".calendar.opentimestamps.org", ".calendar.eternitywall.com", ".calendar.catallaxy.com")
_URI_RE = re.compile(r"https://[a-z0-9][a-z0-9.-]{0,120}")
_URI_CHARS = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._/:")

# Bitcoin: the easiest target there is (difficulty 1), and the least
# difficulty HOM3 takes for a real block. Bitcoin's has been above 10**13
# since 2020; a header below it was not mined by the Bitcoin network.
MAX_TARGET = 0xFFFF << 208
MIN_DIFFICULTY = 10 ** 13


class OtsError(ValueError):
    """The bytes are not a proof HOM3 can use; the message says why."""


# ---------------------------------------------------------------- bytes

def varuint(n: int) -> bytes:
    if n < 0:
        raise OtsError("a negative number cannot be written")
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def varbytes(b: bytes) -> bytes:
    return varuint(len(b)) + bytes(b)


class _Reader:
    def __init__(self, data: bytes):
        self.b = bytes(data)
        self.i = 0

    def take(self, n: int) -> bytes:
        if n < 0 or self.i + n > len(self.b):
            raise OtsError("the proof ends too soon")
        out = self.b[self.i:self.i + n]
        self.i += n
        return out

    def byte(self) -> int:
        return self.take(1)[0]

    def varuint(self) -> int:
        value, shift = 0, 0
        while True:
            b = self.byte()
            value |= (b & 0x7F) << shift
            if not b & 0x80:
                return value
            shift += 7
            if shift > 63:
                raise OtsError("a number in the proof is too long")

    def varbytes(self, most: int, least: int = 0) -> bytes:
        n = self.varuint()
        if n > most or n < least:
            raise OtsError("a length in the proof is out of range (%d)" % n)
        return self.take(n)

    def eof(self) -> bool:
        return self.i == len(self.b)


# ---------------------------------------------------------------- steps

def sha256d(b: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


def apply_op(op: int, arg: bytes, msg: bytes) -> bytes:
    """One step. Raises OtsError for a step HOM3 cannot take."""
    if op == OP_APPEND:
        out = msg + arg
    elif op == OP_PREPEND:
        out = arg + msg
    elif op == OP_SHA256:
        out = hashlib.sha256(msg).digest()
    elif op == OP_SHA1:
        out = hashlib.sha1(msg).digest()
    elif op == OP_REVERSE:
        if not msg:
            raise OtsError("nothing to reverse")
        out = msg[::-1]
    elif op == OP_HEXLIFY:
        if not msg:
            raise OtsError("nothing to hexlify")
        out = msg.hex().encode("ascii")
    elif op == OP_RIPEMD160:
        try:
            out = hashlib.new("ripemd160", msg).digest()
        except (ValueError, TypeError):
            raise OtsError("this Python has no ripemd160") from None
    elif op == OP_KECCAK256:
        raise OtsError("keccak256 steps are not supported")
    else:
        raise OtsError("unknown step 0x%02x" % op)
    if len(out) > MAX_MSG:
        raise OtsError("a step makes the message too long")
    return out


def _new(msg: bytes) -> dict:
    return {"msg": bytes(msg), "atts": [], "ops": []}


def _check_att(tag: bytes, payload: bytes) -> None:
    """A known attestation's payload must be well formed."""
    if tag == TAG_PENDING:
        r = _Reader(payload)
        uri = r.varbytes(MAX_URI)
        if not r.eof() or not set(uri) <= _URI_CHARS:
            raise OtsError("a pending attestation is malformed")
    elif tag in (TAG_BITCOIN, TAG_LITECOIN):
        r = _Reader(payload)
        r.varuint()
        if not r.eof():
            raise OtsError("a block attestation is malformed")


def parse(data: bytes, msg: bytes) -> dict:
    """The timestamp in `data`, for the message `msg`. Raises OtsError.
    Every byte must belong to it; every step is taken, so each node's "msg"
    is the message at that point."""
    if len(data) > MAX_BYTES:
        raise OtsError("the proof is too large (%d bytes)" % len(data))
    if not 0 < len(msg) <= MAX_MSG:
        raise OtsError("the message is empty or too long")
    r = _Reader(data)
    root = _new(msg)
    waiting = []            # nodes with more items to read after a branch
    cur = root
    steps = 0
    while True:
        tag = r.byte()
        forked = tag == 0xFF
        if forked:
            tag = r.byte()
            if tag == 0xFF:
                raise OtsError("the proof has an empty branch")
        if tag == 0x00:
            att = (r.take(8), r.varbytes(MAX_PAYLOAD))
            _check_att(*att)
            if att not in cur["atts"]:
                cur["atts"].append(att)
            if forked:
                continue
            if not waiting:
                break
            cur = waiting.pop()
            continue
        if tag not in OP_NAMES:
            raise OtsError("unknown step 0x%02x" % tag)
        arg = r.varbytes(MAX_ARG, 1) if tag in _WITH_ARG else b""
        if any(o == tag and a == arg for o, a, _ in cur["ops"]):
            raise OtsError("the proof takes the same step twice")
        child = _new(apply_op(tag, arg, cur["msg"]))
        cur["ops"].append((tag, arg, child))
        steps += 1
        if steps > MAX_STEPS:
            raise OtsError("the proof has too many steps")
        if forked:
            waiting.append(cur)
            if len(waiting) > MAX_BRANCHES:
                raise OtsError("the proof branches too deep")
        cur = child
    if not r.eof():
        raise OtsError("bytes are left over after the proof")
    return root


def serialize(root: dict) -> bytes:
    """The timestamp as bytes, in the reference client's order (attestations
    first, then steps, each sorted), so the same tree always gives the same
    bytes."""
    out = bytearray()
    work = [root]
    while work:
        x = work.pop()
        if isinstance(x, (bytes, bytearray)):
            out += x
            continue
        items = [(b"\x00" + t + varbytes(p), None) for t, p in sorted(x["atts"])]
        for op, arg, child in sorted(x["ops"], key=lambda o: (o[0], o[1])):
            items.append((bytes([op]) + (varbytes(arg) if op in _WITH_ARG else b""), child))
        if not items:
            raise OtsError("a timestamp with nothing in it cannot be written")
        seq = []
        for i, (head, child) in enumerate(items):
            seq.append((b"" if i == len(items) - 1 else b"\xff") + head)
            if child is not None:
                seq.append(child)
        work.extend(reversed(seq))
    if len(out) > MAX_BYTES:
        raise OtsError("the proof is too large (%d bytes)" % len(out))
    return bytes(out)


def merge(into: dict, other: dict) -> dict:
    """Add everything `other` knows to `into` (both for the same message)."""
    work = [(into, other)]
    while work:
        a, b = work.pop()
        if a["msg"] != b["msg"]:
            raise OtsError("the two proofs are not for the same message")
        for att in b["atts"]:
            if att not in a["atts"]:
                a["atts"].append(att)
        for op, arg, child in b["ops"]:
            for o2, a2, c2 in a["ops"]:
                if o2 == op and a2 == arg:
                    work.append((c2, child))
                    break
            else:
                a["ops"].append((op, arg, child))
    return into


def leaves(root: dict) -> list:
    """Every attestation with the steps that lead to it:
    [(steps, msg, tag, payload)], steps = [(op, arg)]."""
    out = []
    work = [(root, ())]
    while work:
        node, path = work.pop()
        for tag, payload in node["atts"]:
            out.append((list(path), node["msg"], tag, payload))
        for op, arg, child in node["ops"]:
            work.append((child, path + ((op, arg),)))
    return out


def pending(root: dict) -> list:
    """[(calendar address, commitment)] for every pending attestation."""
    out = []
    for _steps, msg, tag, payload in leaves(root):
        if tag == TAG_PENDING:
            uri = _Reader(payload).varbytes(MAX_URI).decode("ascii", "replace")
            out.append((uri, msg))
    return sorted(out)


def bitcoin(root: dict) -> list:
    """[(height, block Merkle root as the header holds it, steps)] for every
    Bitcoin attestation, lowest block first. An attestation whose message is
    not 32 bytes long proves nothing and is left out."""
    out = []
    for steps, msg, tag, payload in leaves(root):
        if tag == TAG_BITCOIN and len(msg) == 32:
            out.append((_Reader(payload).varuint(), msg, steps))
    return sorted(out, key=lambda x: (x[0], x[1]))


def attach(root: dict, commitment: bytes, data: bytes) -> int:
    """Merge a calendar's answer to /timestamp/<commitment> (`data`, a
    timestamp for that commitment) into every node of `root` that stands at
    that message. Returns how many nodes took it. Raises OtsError when the
    answer cannot be read."""
    found = []
    work = [root]
    while work:
        node = work.pop()
        if node["msg"] == commitment:
            found.append(node)
        for _op, _arg, child in node["ops"]:
            work.append(child)
    for node in found:
        merge(node, parse(data, commitment))
    return len(found)


def calendar_ok(uri: str) -> bool:
    """Is this an address HOM3 will ask for a finished proof? https, a bare
    host, under one of the public calendars' domains."""
    if not isinstance(uri, str) or not _URI_RE.fullmatch(uri):
        return False
    host = uri[len("https://"):]
    if ".." in host or host.endswith((".", "-")):
        return False
    return any(host.endswith(s) and len(host) > len(s) for s in CALENDAR_SUFFIXES)


# ---------------------------------------------------------------- files, steps as text

def detached(digest: bytes, root: dict) -> bytes:
    """A standard .ots file (a detached timestamp) for a SHA-256 digest."""
    if len(digest) != 32 or root["msg"] != digest:
        raise OtsError("a detached timestamp needs the 32-byte digest it is for")
    return MAGIC + varuint(1) + bytes([OP_SHA256]) + bytes(digest) + serialize(root)


def read_detached(data: bytes) -> tuple:
    """(digest, timestamp) from a .ots file for a SHA-256 digest."""
    if len(data) > MAX_BYTES + 64:
        raise OtsError("the file is too large")
    r = _Reader(data)
    if r.take(len(MAGIC)) != MAGIC:
        raise OtsError("not an OpenTimestamps file")
    if r.varuint() != 1:
        raise OtsError("an OpenTimestamps file of a version HOM3 does not read")
    if r.byte() != OP_SHA256:
        raise OtsError("the file is not for a SHA-256 digest")
    digest = r.take(32)
    return digest, parse(r.b[r.i:], digest)


def steps_text(steps: list) -> list:
    """Steps as plain lists, for JSON: [["append", hex], ["sha256"], ...]."""
    out = []
    for op, arg in steps:
        out.append([OP_NAMES[op], arg.hex()] if op in _WITH_ARG else [OP_NAMES[op]])
    return out


def run_steps(steps: list, msg: bytes) -> bytes:
    """Take steps written by steps_text(). Raises OtsError."""
    if not isinstance(steps, list) or len(steps) > MAX_STEPS:
        raise OtsError("the steps are not a list HOM3 can take")
    for s in steps:
        if not isinstance(s, list) or not s or s[0] not in OP_TAGS:
            raise OtsError("a step is not one HOM3 knows")
        op = OP_TAGS[s[0]]
        arg = b""
        if op in _WITH_ARG:
            if len(s) != 2 or not isinstance(s[1], str) or not 0 < len(s[1]) <= 2 * MAX_ARG:
                raise OtsError("a step's bytes are missing or too long")
            try:
                arg = bytes.fromhex(s[1])
            except ValueError:
                raise OtsError("a step's bytes are not hex") from None
        elif len(s) != 1:
            raise OtsError("a step has more than it needs")
        msg = apply_op(op, arg, msg)
    return msg


# ---------------------------------------------------------------- Bitcoin block headers

def header_facts(header: bytes) -> dict:
    """What an 80-byte Bitcoin block header says, after checking that its
    hash meets the difficulty the header itself states. Raises OtsError."""
    if len(header) != 80:
        raise OtsError("a block header is 80 bytes; this is %d" % len(header))
    bits = int.from_bytes(header[72:76], "little")
    exp, mant = bits >> 24, bits & 0x007FFFFF
    if bits & 0x00800000 or mant == 0 or exp > 32:
        raise OtsError("the header's difficulty field is not valid")
    target = mant >> (8 * (3 - exp)) if exp <= 3 else mant << (8 * (exp - 3))
    if target <= 0 or target > MAX_TARGET:
        raise OtsError("the header's difficulty field is out of range")
    h = sha256d(header)
    if int.from_bytes(h, "little") > target:
        raise OtsError("the header's proof-of-work does not hold")
    return {"hash": h[::-1].hex(), "prev": header[4:36][::-1].hex(), "merkle_root": header[36:68],
            "time": int.from_bytes(header[68:72], "little"), "bits": bits,
            "difficulty": MAX_TARGET // target}


def check_header(header: bytes, block_root: bytes, min_difficulty: int | None = None) -> dict:
    """header_facts(), and the header must hold `block_root` (the message a
    Bitcoin attestation sits on) and be as hard to make as a Bitcoin block."""
    f = header_facts(header)
    if f["merkle_root"] != block_root:
        raise OtsError("the header's Merkle root is not the one the proof ends at")
    if f["difficulty"] < (MIN_DIFFICULTY if min_difficulty is None else min_difficulty):
        raise OtsError("the header's difficulty (%d) is far below Bitcoin's" % f["difficulty"])
    return f
