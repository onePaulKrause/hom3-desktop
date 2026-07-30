"""
legacy: the family layer. Identities forged for kin, inheritance declared
as signed events, and a server-declared access profile for the young.

Everything here is chain-first: a family member IS an Ed25519 keypair whose
forging was witnessed on the logbook; an heirloom IS a signed declaration
from an adult naming what passes down and to whom. Nothing is a row that
can be quietly edited -- legacy that cannot be falsified.

Kid access is DECLARED here (server truth) and enforced progressively:
this drop declares + displays; the session gate lands next (v3i scope).
ASCII-only. Soli Deo Gloria -- to a thousand generations.
"""
from __future__ import annotations

import os
from typing import Any

KIND = "legacy/v1"
ALLOWED = ("member_forged", "heirloom_declared")

# What a kid's house looks like: wide-open wonder, sealed edges.
KID_ACCESS = {
    "rooms_open": ["library", "arcade", "stars", "lastlight", "parlor", "ethos"],
    "rooms_sealed": ["terminal", "portal", "settings", "office"],
    "comms": "family ring only -- no untrusted, no URL sends",
    "egress": "none -- the one door stays shut for kids",
    "note": "declared server-side; the session gate enforces it (next drop)",
}


class LegacyError(Exception):
    pass


def _emit(payload: dict[str, Any]) -> int:
    from app import ops_chain
    eid = ops_chain.emit(KIND, payload)
    if eid is None:
        raise LegacyError("legacy event did not persist (locked or db error)")
    return eid


def _fold() -> dict[str, Any]:
    from app import db, logbook
    members: list[dict[str, Any]] = []
    heirlooms: list[dict[str, Any]] = []
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT id, payload_json FROM logbook.logbook_events "
                "WHERE kind=? ORDER BY id", (KIND,)).fetchall()
        import json
        for r in rows:
            p = json.loads(r["payload_json"] if not isinstance(r, tuple) else r[1])
            ev = p.get("ev")
            if ev == "member_forged":
                if not any(m["pubkey"] == p.get("pubkey") for m in members):
                    members.append({"name": p.get("name", "?"),
                                    "role": p.get("role", "kid"),
                                    "pubkey": p.get("pubkey", ""),
                                    "eid": r["id"] if not isinstance(r, tuple) else r[0]})
            elif ev == "heirloom_declared":
                heirlooms.append({"what": p.get("what", ""),
                                  "to": p.get("to", ""),
                                  "line": p.get("line", ""),
                                  "eid": r["id"] if not isinstance(r, tuple) else r[0]})
    except Exception:
        pass
    return {"members": members, "heirlooms": heirlooms}


def forge_member(name: str, role: str) -> dict[str, Any]:
    """Forge a family member: fresh Ed25519 identity, signed onto the
    logbook by the operator. Confirm-gated. Names unique; role adult|kid."""
    from app import ops_chain
    if not ops_chain.is_unlocked():
        raise LegacyError("unlock the office to forge kin")
    name = (name or "").strip()[:32]
    if not name:
        raise LegacyError("a member needs a name")
    if role not in ("adult", "kid"):
        raise LegacyError("role must be adult or kid")
    st = _fold()
    if any(m["name"].lower() == name.lower() for m in st["members"]):
        raise LegacyError("that name is already in the family book")
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    priv = Ed25519PrivateKey.from_private_bytes(os.urandom(32))
    from cryptography.hazmat.primitives import serialization
    pub = priv.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    _emit({"ev": "member_forged", "name": name, "role": role, "pubkey": pub})
    # NOTE: the private key is intentionally NOT retained here. Kid signing
    # sessions derive their own keys at gate time (v3i); this drop witnesses
    # WHO exists, not custody. No key custody on any shared surface.
    return {"name": name, "role": role, "pubkey": pub}


def declare_heirloom(what: str, to_member: str, line: str = "") -> dict[str, Any]:
    """An adult names what passes down. Signed, append-only, unfalsifiable."""
    from app import ops_chain
    if not ops_chain.is_unlocked():
        raise LegacyError("unlock the office to declare an heirloom")
    what = (what or "").strip()[:160]
    to_member = (to_member or "").strip()[:32]
    if not what or not to_member:
        raise LegacyError("an heirloom needs a what and a to-whom")
    st = _fold()
    if not any(m["name"] == to_member for m in st["members"]):
        raise LegacyError("no such family member: " + to_member)
    _emit({"ev": "heirloom_declared", "what": what, "to": to_member,
           "line": (line or "").strip()[:240]})
    return {"what": what, "to": to_member}


def state() -> dict[str, Any]:
    st = _fold()
    return {"members": st["members"], "heirlooms": st["heirlooms"],
            "kid_access": KID_ACCESS,
            "counts": {"members": len(st["members"]),
                       "kids": sum(1 for m in st["members"] if m["role"] == "kid"),
                       "heirlooms": len(st["heirlooms"])}}
