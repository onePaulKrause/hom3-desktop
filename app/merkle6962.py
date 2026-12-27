"""RFC 6962 Merkle trees for the logbook's anchor batches.

Batches use the tree of RFC 6962 (Certificate Transparency), section 2.1.
A leaf and an inner node are hashed differently and no entry is copied, so
every list of entries has a root of its own:

  leaf      SHA-256(0x00 || leaf data)
  node      SHA-256(0x01 || left || right)
  n > 1     the tree splits at k, the largest power of two below n:
            the first k leaves on the left, the rest on the right
            (no copying)

The leaf data is SHA-256 of the entry's signature. What goes to the
calendars is the batch's 32-byte root.

Each batch says which tree it uses: a row in logbook.logbook_anchor_trees
(batch_id, version 2). A batch without a row is version 1, a Bitcoin style
tree (an older batch), and is checked as that, so its proofs still verify.

A proof is a list of steps, {"sibling": hex, "side": "left"|"right"},
from the leaf up, in both versions. A version 2 proof also names the
leaf's place and the tree's size, and steps_for(index, size) gives the
sides that place must have, so a proof cannot be moved to another place.

Standard library only. ASCII-only.
"""
from __future__ import annotations

import hashlib
from typing import Any

V1, V2 = 1, 2
CURRENT = V2
NAMES = {V1: "Bitcoin style (older batches)", V2: "RFC 6962"}
TREE_IDS = {V1: "bitcoin-style", V2: "rfc6962"}      # as the signed anchor/v1 entry says it

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS logbook.logbook_anchor_trees ("
    " batch_id INTEGER PRIMARY KEY, version INTEGER NOT NULL)",
)


# ---------------------------------------------------------------- RFC 6962
def leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + bytes(data)).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + bytes(left) + bytes(right)).digest()


def _split(n: int) -> int:
    """The largest power of two smaller than n (n > 1)."""
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def root(leaves: list) -> bytes:
    """MTH(D[n]) of RFC 6962 section 2.1. leaves are the leaf data (bytes)."""
    n = len(leaves)
    if n == 0:
        return hashlib.sha256(b"").digest()
    if n == 1:
        return leaf_hash(leaves[0])
    k = _split(n)
    return node_hash(root(leaves[:k]), root(leaves[k:]))


def path(leaves: list, m: int) -> list:
    """PATH(m, D[n]) of RFC 6962 section 2.1.1: the siblings from the leaf
    up, as (side, hash) pairs."""
    n = len(leaves)
    if not 0 <= m < n:
        raise ValueError("invalid leaf index")
    if n == 1:
        return []
    k = _split(n)
    if m < k:
        return path(leaves[:k], m) + [("right", root(leaves[k:]))]
    return path(leaves[k:], m - k) + [("left", root(leaves[:k]))]


def sides_for(index: int, size: int) -> list:
    """The sides a proof for leaf `index` of a tree of `size` leaves must
    have, from the leaf up."""
    if not 0 <= index < size:
        raise ValueError("invalid leaf index")
    if size == 1:
        return []
    k = _split(size)
    if index < k:
        return sides_for(index, k) + ["right"]
    return sides_for(index - k, size - k) + ["left"]


def verify_steps(leaf_data: bytes, steps: list, root_bytes: bytes) -> bool:
    try:
        h = leaf_hash(leaf_data)
        for s in steps:
            sib = bytes.fromhex(s["sibling"])
            if len(sib) != 32:
                return False
            if s["side"] == "right":
                h = node_hash(h, sib)
            elif s["side"] == "left":
                h = node_hash(sib, h)
            else:
                return False
        return h == bytes(root_bytes)
    except (KeyError, TypeError, ValueError):
        return False


# ---------------------------------------------------------------- the older tree
# The tree of the older anchor batches; its root is app/anchors.py's
# merkle_root (tests/test_merkle6962.py checks they agree). It is here so
# that this module needs nothing but the standard library.
def v1_root(leaves_hex: list) -> str:
    if not leaves_hex:
        return "0" * 64
    layer = [bytes.fromhex(h) for h in leaves_hex]
    while len(layer) > 1:
        if len(layer) % 2 == 1:
            layer.append(layer[-1])
        layer = [hashlib.sha256(layer[i] + layer[i + 1]).digest() for i in range(0, len(layer), 2)]
    return layer[0].hex()


def v1_proof(leaves_hex: list, index: int) -> list:
    if not leaves_hex or index < 0 or index >= len(leaves_hex):
        raise ValueError("invalid leaf index")
    layer = [bytes.fromhex(h) for h in leaves_hex]
    proof, idx = [], index
    while len(layer) > 1:
        if len(layer) % 2 == 1:
            layer.append(layer[-1])
        proof.append({"sibling": layer[idx ^ 1].hex(), "side": "right" if idx % 2 == 0 else "left"})
        layer = [hashlib.sha256(layer[i] + layer[i + 1]).digest() for i in range(0, len(layer), 2)]
        idx //= 2
    return proof


def v1_verify(leaf_hex: str, steps: list, root_hex_: str) -> bool:
    h = bytes.fromhex(leaf_hex)
    for s in steps:
        sib = bytes.fromhex(s["sibling"])
        h = hashlib.sha256(h + sib).digest() if s["side"] == "right" else hashlib.sha256(sib + h).digest()
    return h.hex() == root_hex_


# ---------------------------------------------------------------- both versions, hex in and out
def root_hex(leaves_hex: list, version: int = CURRENT) -> str:
    if int(version) == V1:
        return v1_root(leaves_hex)
    return root([bytes.fromhex(x) for x in leaves_hex]).hex()


def proof_hex(leaves_hex: list, index: int, version: int = CURRENT) -> dict:
    """{"v", "steps"[, "index", "size"]} for leaf `index`."""
    if int(version) == V1:
        return {"v": V1, "steps": v1_proof(leaves_hex, index)}
    steps = [{"sibling": h.hex(), "side": side}
             for side, h in path([bytes.fromhex(x) for x in leaves_hex], index)]
    return {"v": V2, "steps": steps, "index": int(index), "size": len(leaves_hex)}


def verify_hex(leaf_hex: str, proof: Any, root_hex_: str, version: int | None = None) -> bool:
    """proof is proof_hex()'s dict, or a bare list of steps (then version
    decides; a bare list without a version is version 1)."""
    try:
        if isinstance(proof, dict):
            v, steps = int(proof.get("v") or version or V1), proof.get("steps") or []
        else:
            v, steps = int(version or V1), list(proof or [])
        if v == V1:
            return v1_verify(leaf_hex, steps, root_hex_)
        if v != V2:
            return False
        if isinstance(proof, dict) and "index" in proof and "size" in proof:
            if [s.get("side") for s in steps] != sides_for(int(proof["index"]), int(proof["size"])):
                return False
        return verify_steps(bytes.fromhex(leaf_hex), steps, bytes.fromhex(root_hex_))
    except (TypeError, ValueError, AttributeError):
        return False


# ---------------------------------------------------------------- which tree a batch uses
def ensure(conn: Any) -> None:
    for stmt in SCHEMA:
        conn.execute(stmt)


def set_version(conn: Any, batch_id: int, version: int = CURRENT) -> None:
    ensure(conn)
    if int(version) != V1:
        conn.execute("INSERT OR REPLACE INTO logbook.logbook_anchor_trees (batch_id, version) VALUES (?, ?)",
                     (int(batch_id), int(version)))


def version(conn: Any, batch_id: int) -> int:
    """The tree a batch uses: 2 when it has a row, else 1."""
    try:
        r = conn.execute("SELECT version FROM logbook.logbook_anchor_trees WHERE batch_id = ?",
                         (int(batch_id),)).fetchone()
    except Exception:
        return V1
    return int(r[0]) if r is not None else V1


def tree_id(batch_id: int) -> str:
    """The tree for the signed anchor/v1 entry: "rfc6962" or
    "bitcoin-style" ("unknown" when the logbook cannot be read)."""
    try:
        from app import db
        with db.connect() as conn:
            return TREE_IDS.get(version(conn, batch_id), "unknown")
    except Exception:
        return "unknown"
