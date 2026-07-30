"""
license_verify.py — HOM3 sovereign-compatible license verification.

THE ETHOS, IN CODE (non-negotiable, per LICENSE_KEYS spec):
  * Runtime NEVER locks, expires, or phones home. No activation. No DRM.
  * Verification is FULLY OFFLINE against an embedded public key — works
    under airgap, identical to every other Ed25519 verify in this tree.
  * Absence or invalidity of a license degrades NOTHING in the running
    product. The ONLY effects anywhere in HOM3 are:
        1. the footer string  ("Licensed to Harry K." / "Unlicensed")
        2. update-channel entitlement, which is checked SERVER-SIDE at
           download time on the sales server — never by this client.
  * This module performs no I/O beyond reading data/license.json. It must
    never import httpx, sockets, or anything that can egress.

License file format (emitted by the sales server's license_issue.py):
  {
    "name":            "Harry K.",
    "email_or_wallet": "harry@example.com",
    "product":         "HOM3",
    "edition":         "personal",        # personal | commercial
    "issued":          "2026-06-17T00:00:00Z",
    "license_id":      "<32 hex chars>",
    "signature":       "<hex Ed25519 sig over canonical JSON sans signature>"
  }

Canonicalization rule is the same as comms/logbook: sorted keys, no
whitespace, signature field excluded from the signed bytes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# ---------------------------------------------------------------------------
# The issuer's public key, embedded at packaging time.
# Generated ONCE on the sales server by tools/license_issue.py keygen;
# the PRIVATE key never enters this repository or any shipped artifact.
# ---------------------------------------------------------------------------
ISSUER_PUBKEY_HEX = "0353dc5ee81b2a906b5640365b43e333ee991dc24591098fc2a730f1032a825f"  # embedded at packaging, 2026-06-11  # 64 hex chars

LICENSE_FILENAME = "license.json"

_REQUIRED_FIELDS = ("name", "email_or_wallet", "product", "edition",
                    "issued", "license_id", "signature")


def _canonical_signing_bytes(payload: dict[str, Any]) -> bytes:
    """Sorted keys, no whitespace, signature excluded — same discipline as
    logbook event and comms envelope canonicalization."""
    body = {k: v for k, v in payload.items() if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def load_license(data_dir: str | Path = "data") -> dict[str, Any] | None:
    """Read data/license.json if present. Never raises."""
    try:
        path = Path(data_dir) / LICENSE_FILENAME
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def verify_license(lic: dict[str, Any] | None) -> tuple[bool, str]:
    """Offline Ed25519 verify. Returns (ok, reason). Never raises, never
    egresses, never affects anything but the caller's display string."""
    if lic is None:
        return False, "no license file"
    if not all(f in lic for f in _REQUIRED_FIELDS):
        return False, "malformed license"
    if lic.get("product") != "HOM3":
        return False, "wrong product"
    if "REPLACE_AT_PACKAGING" in ISSUER_PUBKEY_HEX:
        return False, "issuer pubkey not embedded (dev build)"
    try:
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(ISSUER_PUBKEY_HEX))
        pub.verify(bytes.fromhex(lic["signature"]), _canonical_signing_bytes(lic))
        return True, "ok"
    except (InvalidSignature, ValueError):
        return False, "signature invalid"
    except Exception:
        return False, "verify error"


def license_status(data_dir: str | Path = "data") -> dict[str, Any]:
    """Footer-ready status. The ONLY consumer-facing surface of licensing.

    {"licensed": bool, "footer": str, "name": str|None,
     "edition": str|None, "license_id": str|None, "reason": str}
    """
    lic = load_license(data_dir)
    ok, reason = verify_license(lic)
    if ok:
        name = str(lic.get("name", "")).strip() or "you"
        return {
            "licensed": True,
            "footer": f"Licensed to {name}",
            "name": name,
            "edition": lic.get("edition"),
            "license_id": lic.get("license_id"),
            "reason": reason,
        }
    return {
        "licensed": False,
        "footer": "Unlicensed",
        "name": None,
        "edition": None,
        "license_id": None,
        "reason": reason,
    }
