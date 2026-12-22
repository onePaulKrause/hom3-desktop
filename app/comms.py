"""
Comms — cross-Home signed message transport.

ONE substrate, TWO UI affordances:
  - "Send to Peer" picks a known peer from the trust ring; destination URL
     resolves from the peer's registered endpoint
  - "Send to URL" accepts any URL the operator trusts; same protocol,
    manual destination

Both flow through this module.  Cleaner than parallel implementations.

Wire format:

  POST /api/comms/gateway/receive   (on the recipient's Home)
    body: signed message envelope (JSON)

    {
      "sender_pubkey":  "<hex>",       # 32-byte Ed25519 pubkey, who signed
      "sender_name":    "<str>",        # advisory, not trusted; pubkey is auth
      "recipient_pubkey": "<hex>",      # who this is addressed to (optional;
                                        # if absent, treated as broadcast)
      "ts":             "<iso8601>",    # sender's local timestamp
      "message_id":     "<hex>",        # unique id (32 random bytes hex)
      "body":           "<str>",        # the message text/payload
      "kind":           "message/v1",   # what kind of message this is
      "signature":      "<hex>"         # Ed25519 sig over the canonical body
    }

The signature covers everything except the signature field itself, serialized
as canonical JSON (sorted keys, no whitespace).  Same canonicalization rule
as logbook events.

Hardening on receive:

  Unknown signer pubkey         -> 403, no inbox write, emit gateway_reject/v1
  Valid sig but signer revoked  -> 403, emit gateway_reject/v1
  Rate limit exceeded            -> 429, emit gateway_reject/v1
  Body size > 1MB                -> 413, no event (client error before parsing)

Rate limit: 100 messages/signer/hour at the endpoint.  Configurable in
app/config.py via COMMS_RATE_LIMIT_PER_HOUR.

Body size cap: 1MB = 1_048_576 bytes.  Conversation events should be tiny.
Attachments are not part of a message.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey,
)


# Configuration — operator-overridable in app/config.py
RATE_LIMIT_PER_HOUR = 100   # max messages per signer per rolling hour
MAX_MESSAGE_BYTES = 1_048_576  # 1 MB body size cap


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical_signing_bytes(envelope: dict[str, Any]) -> bytes:
    """Canonical JSON of the envelope MINUS the signature field.

    Same discipline as logbook event canonicalization — sorted keys,
    no whitespace, UTF-8.
    """
    payload = {k: v for k, v in envelope.items() if k != "signature"}
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


# ---------------------------------------------------------------------------
# Envelope construction (sender side)
# ---------------------------------------------------------------------------

def build_envelope(
    *,
    sender_priv: Ed25519PrivateKey,
    sender_pubkey_hex: str,
    sender_name: str,
    recipient_pubkey_hex: str | None,
    body: str,
    kind: str = "message/v1",
) -> dict[str, Any]:
    """Build a signed message envelope.  Returns the dict ready to POST."""
    envelope: dict[str, Any] = {
        "sender_pubkey": sender_pubkey_hex,
        "sender_name": sender_name,
        "recipient_pubkey": recipient_pubkey_hex,
        "ts": _now_iso(),
        "message_id": secrets.token_hex(16),
        "body": body,
        "kind": kind,
    }
    sig = sender_priv.sign(_canonical_signing_bytes(envelope))
    envelope["signature"] = sig.hex()
    return envelope


# ---------------------------------------------------------------------------
# Sneakernet: USB-carry of signed envelopes. No network -- the most
# sovereign transport: write a signed envelope to a file the operator
# physically carries (USB), import + verify on the other Home. The envelope
# is the SAME Ed25519-signed substrate as every other transport; sneakernet
# just moves the bytes by hand. Zero egress by construction.
# ---------------------------------------------------------------------------

SNEAKERNET_MAGIC = "HOME-SNEAKERNET-v1"


def sneakernet_export(envelope: dict[str, Any]) -> str:
    """Serialize a signed envelope to a sneakernet bundle (JSON text) the
    operator writes to USB. Verifies the envelope is well-formed + signed
    before exporting (never carry an unsigned bundle)."""
    verify_envelope(envelope)  # raises if malformed/bad-signature
    bundle = {
        "magic": SNEAKERNET_MAGIC,
        "exported_at": _now_iso(),
        "envelope": envelope,
    }
    return json.dumps(bundle, indent=2, sort_keys=True)


def sneakernet_import(bundle_text: str) -> dict[str, Any]:
    """Parse + verify a sneakernet bundle carried in from USB. Returns the
    verified envelope. Raises EnvelopeError on malformed/bad-signature --
    the signature is what makes carrying-by-hand trustworthy."""
    try:
        bundle = json.loads(bundle_text)
    except (ValueError, TypeError):
        raise EnvelopeMalformed("sneakernet bundle is not valid JSON")
    if bundle.get("magic") != SNEAKERNET_MAGIC:
        raise EnvelopeMalformed("not a HOM3 sneakernet bundle")
    envelope = bundle.get("envelope")
    if not isinstance(envelope, dict):
        raise EnvelopeMalformed("sneakernet bundle missing envelope")
    verify_envelope(envelope)  # raises on bad signature
    return envelope


# ---------------------------------------------------------------------------
# Envelope verification (receiver side)
# ---------------------------------------------------------------------------

class EnvelopeError(Exception):
    """Base for envelope-validation failures."""


class EnvelopeMalformed(EnvelopeError):
    """Envelope is missing required fields or fields are wrong type."""


class EnvelopeBadSignature(EnvelopeError):
    """Signature didn't verify against the claimed sender pubkey."""


REQUIRED_FIELDS = (
    "sender_pubkey", "sender_name", "ts", "message_id", "body",
    "kind", "signature",
)


def verify_envelope(envelope: dict[str, Any]) -> None:
    """Verify the envelope's signature and basic structure.

    Raises EnvelopeMalformed for structural issues, EnvelopeBadSignature
    if the signature doesn't verify.  Returns None on success.

    Does NOT check whether the sender is in the trust ring — that's a
    separate authorization step done by the calling code.  This function
    only proves "whoever holds the private key for sender_pubkey signed
    this body."
    """
    for field in REQUIRED_FIELDS:
        if field not in envelope:
            raise EnvelopeMalformed(f"missing field: {field}")
        if not isinstance(envelope[field], str):
            raise EnvelopeMalformed(f"field {field} must be string")

    pubkey_hex = envelope["sender_pubkey"].strip().lower()
    if len(pubkey_hex) != 64:
        raise EnvelopeMalformed("sender_pubkey must be 32 bytes hex")
    try:
        pubkey_bytes = bytes.fromhex(pubkey_hex)
    except ValueError as exc:
        raise EnvelopeMalformed(f"sender_pubkey not hex: {exc}") from exc

    try:
        sig_bytes = bytes.fromhex(envelope["signature"])
    except ValueError as exc:
        raise EnvelopeMalformed(f"signature not hex: {exc}") from exc

    try:
        pub = Ed25519PublicKey.from_public_bytes(pubkey_bytes)
        pub.verify(sig_bytes, _canonical_signing_bytes(envelope))
    except InvalidSignature as exc:
        raise EnvelopeBadSignature("signature did not verify") from exc


# ---------------------------------------------------------------------------
# Schema for gateway_rejects (forensic visibility into intrusion attempts)
# ---------------------------------------------------------------------------

REJECT_SCHEMA = """
CREATE TABLE IF NOT EXISTS logbook.comms_rejects (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    sender_pubkey   TEXT,                 -- nullable if envelope was malformed
    reason          TEXT NOT NULL,        -- 'unknown_signer' | 'revoked' | 'rate_limit' | 'bad_sig' | 'malformed' | 'too_large'
    body_preview    TEXT,                 -- first 200 chars of body, for triage
    sender_ip       TEXT,                 -- if available from the request
    notes           TEXT
);
CREATE INDEX IF NOT EXISTS logbook.idx_rejects_ts
    ON comms_rejects(ts DESC);
CREATE INDEX IF NOT EXISTS logbook.idx_rejects_signer
    ON comms_rejects(sender_pubkey);
"""


def init_db(conn: sqlite3.Connection) -> None:
    """Create comms_rejects table.  Idempotent."""
    conn.executescript(REJECT_SCHEMA)


# A sender that keeps being refused cannot grow the logbook. For each
# sender (its address, else its key) the first REJECT_FULL refusals in
# REJECT_WINDOW_S seconds are recorded one by one, as before. The rest of
# that window are only counted, and the count goes into the next refusal
# that is recorded for that sender ("held").
REJECT_FULL = 5
REJECT_WINDOW_S = 600
_REJECT_MAX_SENDERS = 4096
_REJECT_SEEN: dict = {}        # (logbook file, sender) -> [window start, recorded, held]


def _reject_gate(sender, now: float) -> tuple[bool, int]:
    """(record this refusal?, refusals held back since the last one recorded)."""
    st = _REJECT_SEEN.get(sender)
    if st is None or now - st[0] >= REJECT_WINDOW_S or now < st[0]:
        held = st[2] if st else 0
        if st is None and len(_REJECT_SEEN) >= _REJECT_MAX_SENDERS:
            # room for a new sender: the oldest quarter is forgotten
            for old in sorted(_REJECT_SEEN, key=lambda k: _REJECT_SEEN[k][0])[:_REJECT_MAX_SENDERS // 4]:
                del _REJECT_SEEN[old]
        _REJECT_SEEN[sender] = [now, 1, 0]
        return True, held
    if st[1] < REJECT_FULL:
        st[1] += 1
        return True, 0
    st[2] += 1
    return False, 0


def record_reject(
    conn: sqlite3.Connection,
    *,
    sender_pubkey: str | None,
    reason: str,
    body_preview: str = "",
    sender_ip: str = "",
    notes: str = "",
) -> int:
    """Record a rejection and emit gateway_reject/v1 to the chain.

    Returns the reject row id (0 when this refusal was only counted:
    see REJECT_FULL above).

    The preview (the start of a refused message) is sealed at rest
    to this device's message key when it can be (app/at_rest.py), and the
    chain entry no longer carries it: what a message said never goes
    into the logbook, which cannot be changed later.
    """
    import time as _time
    _book = ""
    try:
        for _row in conn.execute("PRAGMA database_list").fetchall():
            if _row[1] == "logbook":
                _book = str(_row[2])
    except Exception:
        pass
    record, held = _reject_gate((_book, str(sender_ip or sender_pubkey or "?")[:80]), _time.time())
    if not record:
        return 0
    if held:
        notes = (str(notes or "") + " | " if notes else "") + (
            "%d more from this sender were refused before this one and only counted" % held)
    preview = str(body_preview or "")[:200]
    cur = conn.execute(
        """INSERT INTO logbook.comms_rejects
           (ts, sender_pubkey, reason, body_preview, sender_ip, notes)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (_now_iso(), sender_pubkey, reason, "", sender_ip, notes),
    )
    reject_id = cur.lastrowid
    if preview:
        kept = False
        try:
            from app import at_rest
            kept = at_rest.keep(conn, "reject", reject_id, preview)
        except Exception:
            kept = False
        conn.execute("UPDATE logbook.comms_rejects SET body_preview = ? WHERE id = ?",
                     (at_rest.TEXT if kept else preview, reject_id))

    # Best-effort chain emission so the rejection has forensic visibility
    try:
        from app import ops_chain
        _entry = {
            "sender_pubkey": sender_pubkey or "<malformed>",
            "reason": reason,
        }
        if held:
            _entry["held"] = int(held)
        ops_chain.emit_on(conn, "gateway_reject/v1", _entry)
    except Exception:
        pass

    return reject_id


def recent_rejects(
    conn: sqlite3.Connection, limit: int = 50,
) -> list[dict[str, Any]]:
    """Return recent rejections for operator triage."""
    rows = conn.execute(
        "SELECT * FROM logbook.comms_rejects ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    out = []
    for r in rows:
        if hasattr(r, "keys"):
            out.append({k: r[k] for k in r.keys()})
        else:
            out.append({
                "id": r[0], "ts": r[1], "sender_pubkey": r[2],
                "reason": r[3], "body_preview": r[4],
                "sender_ip": r[5], "notes": r[6],
            })
    # A preview sealed at rest opens while this device is unlocked
    try:
        from app import at_rest
        at_rest.show_rows(conn, "reject", out, "id", "body_preview")
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Rate limiting — per signer, rolling hour
# ---------------------------------------------------------------------------

def check_rate_limit(
    conn: sqlite3.Connection,
    sender_pubkey: str,
    *,
    limit_per_hour: int = RATE_LIMIT_PER_HOUR,
) -> tuple[bool, int]:
    """Check if this signer has exceeded the rate limit in the rolling hour.

    Returns (allowed, count_in_window).
    """
    from datetime import timedelta
    cutoff = (
        datetime.now(timezone.utc) - timedelta(hours=1)
    ).isoformat(timespec="seconds")
    # Count successful inbox deliveries from this signer in last hour
    row = conn.execute(
        """SELECT COUNT(*) FROM logbook.comms_inbox
           WHERE sender_pubkey = ? AND received_ts >= ?""",
        (sender_pubkey, cutoff),
    ).fetchone()
    count = row[0] if row else 0
    return (count < limit_per_hour, count)
