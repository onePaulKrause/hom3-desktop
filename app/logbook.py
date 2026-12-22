"""
Logbook: signed, chained, anchored event substrate.

Per Home v0 addendum:
  - Logbook lives in its own attached SQLite file (data/logbook.db) for
    forensic isolation. Backups pick it up automatically via backup.DB_FILES.
  - emit() writes a signed event. The chain is per-signer: each device
    sub-key produces its own ordered chain. Cross-chain anchoring happens
    via OpenTimestamps batch receipts (see logbook_anchors table).
  - Existing db.log_event() keeps writing operational chatter to events
    table. Logbook is the consequential-actions chain. They coexist.

Event format (canonical, signed):
    kind | payload_json_canonical | signer_pubkey_hex | prev_hash | ts

Signed bytes = sha256(kind || 0x1F || payload || 0x1F || signer || 0x1F ||
                       prev_hash || 0x1F || ts).digest()

The 0x1F separator is ASCII US (unit separator), guaranteed not to appear
in any of the field values (kind is alnum/slash, hex fields are hex,
payload is JSON which doesn't contain raw control bytes, ts is ISO).

prev_hash is sha256(prev_event.signature) for the previous event in this
signer's chain. The first event in a chain has prev_hash = 64 zeros.

verify_chain() walks the chain in order, recomputes prev_hash links and
recomputes each canonical signed-bytes payload, and checks every signature.
Any mismatch returns (False, first_bad_event_id).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


# ---------------------------------------------------------------------------
# Event kind registry
# ---------------------------------------------------------------------------
# Each kind has:
#   - a semantic-versioned string ("kind/v1")
#   - a severity bucket (info/warn/error) used by the Shelf filter
#   - a one-line description
#
# Adding a kind: append here. Removing: never. Use vN+1 for breaking changes.

# Each kind has:
#   - a semantic-versioned string ("kind/v1")
#   - severity bucket (info/warn/error) used by the Shelf filter
#   - classification (HIGH_STAKES/ACTIVE/SYSTEM)
#       HIGH_STAKES: requires Vault passphrase re-prompt (irreversible/expensive)
#       ACTIVE:      active-session-sufficient (operator unlocked, no re-prompt)
#       SYSTEM:      emitted by system, no operator action implied
#   - a one-line description
#
# Adding a kind: append here. Removing: never. Use vN+1 for breaking changes.
#
# The classification axis is separate from severity. A delegate/v1 is severity:info but classification:HIGH_STAKES
# because registering a cross-process delegate is consequential. A
# conversation/v1 is severity:info classification:ACTIVE — frequent, can't
# gate each on Vault.

CLASSIFICATION_HIGH_STAKES = "HIGH_STAKES"
CLASSIFICATION_ACTIVE = "ACTIVE"
CLASSIFICATION_SYSTEM = "SYSTEM"

KIND_REGISTRY: dict[str, dict[str, str]] = {
    # Identity / sovereignty
    "device/v1":       {"severity": "info", "classification": CLASSIFICATION_HIGH_STAKES,
                        "desc": "Device sub-key registered"},
    "key-rotation/v1": {"severity": "warn", "classification": CLASSIFICATION_HIGH_STAKES,
                        "desc": "Device key rotation handoff"},
    # post-quantum signing (app/pq_sign.py). The first entry a signer
    # with an ML-DSA-87 key makes; from it on, each of its entries carries
    # an ML-DSA-87 signature beside its Ed25519 one.
    "pq-key/v1":       {"severity": "info", "classification": CLASSIFICATION_HIGH_STAKES,
                        "desc": "Post-quantum signing key (ML-DSA-87) of this signer"},

    # cross-process delegate lifecycle
    "delegate/v1":     {"severity": "info", "classification": CLASSIFICATION_HIGH_STAKES,
                        "desc": "Cross-process delegate registered"},
    "delegate-revoke/v1": {"severity": "warn", "classification": CLASSIFICATION_HIGH_STAKES,
                        "desc": "Cross-process delegate revoked"},

    # Security shipment 2
    "media_witness/v1": {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                        "desc": "Tamper-evident witness of a media file (sha256 chained)"},
    "security_audit/v1": {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                        "desc": "Security tab audit run: per-tool verdicts"},

    # First Mate operational kinds
    "conversation/v1":  {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                        "desc": "Operator/avatar conversation utterance"},
    "anchorage_change/v1": {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                        "desc": "Operator's anchorage location updated"},
    "provisioning_extension/v1": {"severity": "warn", "classification": CLASSIFICATION_ACTIVE,
                        "desc": "Provisioning ceremony window extended"},

    # Comms primitives
    "message/v1":        {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                          "desc": "Cross-peer signed message"},
    "outbox/v1":         {"severity": "info", "classification": CLASSIFICATION_SYSTEM,
                          "desc": "Outbound message queued / retried / sent / failed"},
    "gateway_reject/v1": {"severity": "warn", "classification": CLASSIFICATION_SYSTEM,
                          "desc": "Inbound message rejected at gateway"},

    # Trading
    "paul/v1":           {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                          "desc": "Operator Polymarket trade activity"},

    # Consequential ops actions
    "snapshot/v1":    {"severity": "info", "classification": CLASSIFICATION_SYSTEM,
                       "desc": "DB snapshot taken"},
    "killswitch/v1":  {"severity": "warn", "classification": CLASSIFICATION_HIGH_STAKES,
                       "desc": "Power/kill action triggered"},
    "rotation/v1":    {"severity": "info", "classification": CLASSIFICATION_HIGH_STAKES,
                       "desc": "Secret added/rotated/deleted"},

    # Trading actions
    "pick/v1":        {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                       "desc": "Arena position opened"},
    "trade/v1":       {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                       "desc": "Arena position closed"},
    "opportunity/v1": {"severity": "info", "classification": CLASSIFICATION_SYSTEM,
                       "desc": "Arbie opportunity spotted"},

    # Mesh routing primitives
    "peer/v1":        {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                       "desc": "Trusted Node peer recorded"},
    "gateway/v1":     {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                       "desc": "Broadband Gateway recorded"},
    "mesh/v1":        {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                       "desc": "Mesh-transport message"},
    # Mesh presence-witness (presence only). mesh_witness/v1 records a peer's signed
    # attestation that a subject was in LoRa radio range at a time.
    # mesh_gate/v1 is the operator consent act enabling RF presence
    # broadcast (HIGH_STAKES: enables a new location-exposure surface).
    "mesh_witness/v1": {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                        "desc": "Mesh presence witness (peer attests subject in radio range)"},
    "mesh_gate/v1":    {"severity": "warn", "classification": CLASSIFICATION_HIGH_STAKES,
                        "desc": "Mesh RF presence-broadcast consent gate changed"},
    # The LAN door (app/lan_door.py) opened or closed: a second
    # listener, on a LAN address, that takes messages from this network
    "lan_door/v1":     {"severity": "warn", "classification": CLASSIFICATION_HIGH_STAKES,
                        "desc": "LAN door for messages opened or closed"},
    # Messages opened back to readable for a rollback, or sealed again
    # (app/at_rest.py)
    "at_rest/v1":      {"severity": "warn", "classification": CLASSIFICATION_HIGH_STAKES,
                        "desc": "Messages at rest opened for a rollback, or sealed again"},

    # Vault primitives
    "wallet/v1":      {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                       "desc": "Vault wallet/address activity"},

    # Anchoring meta-events
    "anchor/v1":      {"severity": "info", "classification": CLASSIFICATION_SYSTEM,
                       "desc": "OTS batch anchor submitted"},

    # Library room
    "library_artifact/v1": {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                            "desc": "Artifact ingested into Library"},
    "library_export/v1":   {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                            "desc": "Library bundle exported"},
    "library_import/v1":   {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                            "desc": "Library bundle imported"},
    "library_edit/v1":     {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                            "desc": "Library artifact edited (versioned, prior preserved)"},
    "media_gen/v1":        {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                            "desc": "Media generated (local or cloud; salted prompt commitment)"},
    "command/v1":          {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                            "desc": "Command-layer dispatch (verb/target/origin/result; HIGH-reaching verbs flagged)"},

    "ship/v1":        {"severity": "info", "classification": CLASSIFICATION_HIGH_STAKES,
                       "desc": "Operator-attested release shipped"},

    # Proof package exports
    "proof_export/v1": {"severity": "info", "classification": CLASSIFICATION_HIGH_STAKES,
                        "desc": "Self-verifying audit-trail package exported"},

    # Social publishing pipeline
    "eula_accept/v1": {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                       "description": "the operator accepted the EULA at first run"},
    "distribution/v1": {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                        "description": "a release artifact was distributed to a named recipient (sha256 + build id)"},
    "social_post/v1": {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                       "desc": "Social post queued or published"},
    "social_gate/v1": {"severity": "warn", "classification": CLASSIFICATION_HIGH_STAKES,
                       "desc": "Social live-posting gate changed"},
    # Independent post-publication verification
    "social_post_verified/v1": {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "Social post independently verified on-platform"},

    # reserved-but-not-implemented
    # These names are reserved in the registry so future implementations
    # don't reinvent them. v0.1 verifiers surface equivalent state in the
    # audit viewer rather than emitting these events.
    "anchorage_historical/v1": {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "[reserved] Backdated anchorage declaration", "reserved": "true"},
    "witness_anomaly/v1":      {"severity": "warn", "classification": CLASSIFICATION_SYSTEM,
                                "desc": "[reserved] Cross-algorithm witness divergence", "reserved": "true"},
    "witness_partial/v1":      {"severity": "info", "classification": CLASSIFICATION_SYSTEM,
                                "desc": "[reserved] Single-implementation partial verification", "reserved": "true"},
    "celestial_witness/v1":    {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "Celestial witness: first-principles sky signature on events"},
    "bitcoin_send/v1":         {"severity": "high", "classification": CLASSIFICATION_HIGH_STAKES,
                                "desc": "Bitcoin send intent (PSBT + external signer; HOM3 holds no key)"},
    "home_binding/v1":         {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "home:// authority claim: address->content binding (salted target)"},
    "home_unbinding/v1":       {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "home:// authority revocation"},

    # LastLight (sovereign gaming): Ed25519-bound character identity
    # + append-only signed progression. Rides the Logbook like any other
    # signed event; signing stays in core under the confirm gate. Game-content
    # cadence is decoupled from the OS version cadence (never on the critical
    # path). Tamper-evident, not tamper-proof.
    "charchain/v1":            {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "LastLight character genesis/progression (append-only, signed)"},
    "legacy/v1":               {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "family legacy: kin forged and heirlooms declared (append-only, signed)"},
    "plainspeak/v1":           {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "plainspeak terminal: a run you confirmed, signed after it"},
    "command_exec/v1":         {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "plainspeak system layer: native command execution attest (intent, shell, exit)"},
    "portal_session/v1":       {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "browse portal: web-mode session open/close (origin + timestamps; never contents)"},
    "home_mount/v1":           {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "home:// selective mount: explicit disk-root registration"},
    "home_web_allow/v1":       {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "home://web allowlist host registration (configured egress)"},
    # Reserved for watermark provenance: watermark_witness is a provenance
    # assertion (ACTIVE); consent_record is a consent/legal artifact
    # (HIGH_STAKES). HOM3 does not emit them.
    "watermark_witness/v1":    {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "[reserved] Watermark provenance witness", "reserved": "true"},
    "consent_record/v1":       {"severity": "info", "classification": CLASSIFICATION_HIGH_STAKES,
                                "desc": "[reserved] Consent record for likeness/identity use", "reserved": "true"},

    # Helm -- the logbook goes to sea. Voyage lifecycle, Merkle
    # segment seals with position-bound celestial witness, owner's log,
    # cargo binding and cold-chain break semantics (AZ.MRV+ reference).
    "voyage/v1":               {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "Voyage opened/closed (Helm)"},
    "voyage_seal/v1":          {"severity": "info", "classification": CLASSIFICATION_SYSTEM,
                                "desc": "Segment seal: Merkle root over telemetry batches, seal-chained, sky-bound"},
    "helm_log/v1":             {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "Ship's log entry (manual or auto)"},
    "cargo/v1":                {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "Pallet bound to voyage with envelope + phytosanitary attachment hash"},
    "chain_break/v1":          {"severity": "warn", "classification": CLASSIFICATION_SYSTEM,
                                "desc": "Cold-chain envelope break opened/cleared"},

    # CREATOR -- a release stamped by its maker: title, artist, notes
    # and the name, kind, size and SHA-256 of each file (app/creator.py).
    "creator_release/v1":      {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                                "desc": "Studio release stamped: title, artist and each file's SHA-256"},
}


# Fail closed and the outside witness (app/fail_closed.py,
# app/head_witness.py). Added, never removed.
KIND_REGISTRY.update({
    "action_intent/v1":  {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                          "desc": "About to run an action on the fail-closed list: what, and its plan's SHA-256"},
    "action_result/v1":  {"severity": "info", "classification": CLASSIFICATION_ACTIVE,
                          "desc": "How an action on the fail-closed list ended, or why it was refused"},
    "boot/v1":           {"severity": "info", "classification": CLASSIFICATION_SYSTEM,
                          "desc": "Unlocked: version, the code files' SHA-256 (self-reported), what was not signed while locked"},
    "airgap/v1":         {"severity": "warn", "classification": CLASSIFICATION_ACTIVE,
                          "desc": "Airgap turned on or off (never waited on; recorded at the next unlock when locked)"},
    "witness_config/v1": {"severity": "warn", "classification": CLASSIFICATION_ACTIVE,
                          "desc": "Outside witness settings changed: where each entry's head goes"},
})


# Genesis prev_hash sentinel: 64 hex zeros for the first event in any chain.
GENESIS_PREV_HASH = "0" * 64

# ASCII Unit Separator - canonical field delimiter in the signed payload.
_SEP = b"\x1f"


# ---------------------------------------------------------------------------
# Schema (lives in attached schema name "logbook")
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS logbook.logbook_events (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    -- v0 columns retained for back-compat with any reader; v1 emit
    -- populates both ts and timestamp_unix_seconds.
    ts                       TEXT NOT NULL,             -- ISO-8601 UTC (legacy / display)
    kind                     TEXT NOT NULL,             -- e.g. 'snapshot/v1'
    payload_json             TEXT NOT NULL,             -- JCS canonical JSON of payload object
    signer                   TEXT NOT NULL,             -- pubkey hex
    prev_hash                TEXT NOT NULL,             -- sha256 hex (v1: full envelope incl sig)
    signature                TEXT NOT NULL,             -- ed25519 sig hex
    anchor_batch_id          INTEGER,                   -- FK to logbook_anchors.id
    severity                 TEXT NOT NULL DEFAULT 'info',
    -- v1 envelope fields
    client_event_id          TEXT UNIQUE,               -- emitter-generated UUID/ULID (idempotency)
    timestamp_unix_seconds   INTEGER,                   -- integer unix seconds
    classification           TEXT DEFAULT 'SYSTEM'      -- HIGH_STAKES/ACTIVE/SYSTEM
);
CREATE INDEX IF NOT EXISTS logbook.idx_lb_ts ON logbook_events(ts);
CREATE INDEX IF NOT EXISTS logbook.idx_lb_kind ON logbook_events(kind);
CREATE INDEX IF NOT EXISTS logbook.idx_lb_signer ON logbook_events(signer);
CREATE INDEX IF NOT EXISTS logbook.idx_lb_pending_anchor
    ON logbook_events(anchor_batch_id) WHERE anchor_batch_id IS NULL;
CREATE INDEX IF NOT EXISTS logbook.idx_lb_client_event_id
    ON logbook_events(client_event_id);

CREATE TABLE IF NOT EXISTS logbook.logbook_signers (
    pubkey_hex      TEXT PRIMARY KEY,
    name            TEXT NOT NULL,             -- e.g. 'device-0/signing'
    derivation_path TEXT NOT NULL,             -- BIP32 path
    registered_ts   TEXT NOT NULL,
    revoked_ts      TEXT
);

CREATE TABLE IF NOT EXISTS logbook.logbook_anchors (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    submitted_ts    TEXT NOT NULL,
    calendar_urls   TEXT NOT NULL,             -- JSON list of OTS calendars
    merkle_root     TEXT NOT NULL,             -- hex
    event_count     INTEGER NOT NULL,
    receipt_blob    BLOB,                      -- OTS receipt (filled when received)
    confirmed_ts    TEXT,                      -- when Bitcoin confirmed
    bitcoin_height  INTEGER                    -- block height when confirmed
);
"""


# ---------------------------------------------------------------------------
# Canonical serialization
# ---------------------------------------------------------------------------
#
# HOM3 signs through the JCS canonicalizer in app/canonical.py. There is NO
# json.dumps-based signing path: its \uXXXX escapes for non-ASCII would NOT
# cross-verify with JCS's literal-UTF-8 rule. Use app.canonical.canonicalize.

# ---------------------------------------------------------------------------
# Canonical bytes (v1)
# ---------------------------------------------------------------------------
#
# v1 envelope (seven fields):
#   client_event_id, kind, payload, prev_hash, signer_pubkey,
#   timestamp_unix_seconds, signature
#
# signing_bytes = JCS-canonicalize(envelope with signature="")
# signature = ed25519.sign(signing_bytes)
# storage_bytes = JCS-canonicalize(envelope with signature populated)
# prev_hash[N+1] = sha256(storage_bytes[N])
#
# v0 formula (custom 0x1F-concat with ISO timestamp and sig-only prev_hash)
# is preserved in app/logbook_v0.py for archive verification ONLY.


def _build_envelope_v1(
    client_event_id: str,
    kind: str,
    payload: dict,
    prev_hash: str | None,
    signer_pubkey: str,
    timestamp_unix_seconds: int,
    signature: str = "",
) -> dict:
    """Build a v1 envelope as a Python dict (pre-canonicalization)."""
    return {
        "client_event_id": client_event_id,
        "kind": kind,
        "payload": payload,
        "prev_hash": prev_hash,
        "signer_pubkey": signer_pubkey,
        "timestamp_unix_seconds": timestamp_unix_seconds,
        "signature": signature,
    }


def _signing_bytes_v1(envelope_without_sig: dict) -> bytes:
    """Canonical signing bytes for a v1 envelope (signature field empty)."""
    from app.canonical import canonicalize
    return canonicalize(envelope_without_sig)


def _storage_bytes_v1(envelope_with_sig: dict) -> bytes:
    """Canonical storage bytes for a v1 envelope (signature populated).

    The next event in this signer's chain uses sha256 of these bytes as
    its prev_hash. Includes the signature — defense-in-depth tying
    sig integrity to chain integrity.
    """
    from app.canonical import canonicalize
    return canonicalize(envelope_with_sig)


def _v1_prev_hash_for_event(envelope_with_sig: dict) -> str:
    """sha256 hex of v1 storage bytes."""
    return hashlib.sha256(_storage_bytes_v1(envelope_with_sig)).hexdigest()


def _now_unix() -> int:
    """Integer unix seconds (v1 timestamp format)."""
    import time
    return int(time.time())


# Legacy v0 helper retained for tests that exercise pre-migration code
# paths and for fallback during migration. NOT used to emit new events.
def _signed_bytes_v0_legacy(
    kind: str,
    payload_json: str,
    signer: str,
    prev_hash: str,
    ts: str,
) -> bytes:
    """v0 digest formula. Kept for legacy verification only."""
    h = hashlib.sha256()
    h.update(kind.encode("ascii"))
    h.update(_SEP)
    h.update(payload_json.encode("utf-8"))
    h.update(_SEP)
    h.update(signer.encode("ascii"))
    h.update(_SEP)
    h.update(prev_hash.encode("ascii"))
    h.update(_SEP)
    h.update(ts.encode("ascii"))
    return h.digest()


def _now_iso() -> str:
    """UTC ISO-8601 timestamp (seconds precision).

    General-purpose timestamp helper used across the app for human-readable
    `created_ts`/`last_used_ts`-style columns. (The v1 wire format uses
    integer unix seconds via `_now_unix`; this is for storage/display
    columns, not signing input.)
    """
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

@dataclass
class Signer:
    """Pairs a private key with its public key hex (the chain identifier)."""

    private_key: Ed25519PrivateKey
    pubkey_hex: str
    name: str
    derivation_path: str
    # The signer's ML-DSA-87 key (app/pq_sign.py), or None for a key
    # made before post-quantum signing. With one, emit signs twice.
    pq: Any = None

    @classmethod
    def from_private_bytes(
        cls,
        priv_bytes: bytes,
        name: str,
        derivation_path: str,
    ) -> "Signer":
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            PublicFormat,
        )
        pk = Ed25519PrivateKey.from_private_bytes(priv_bytes)
        pub_bytes = pk.public_key().public_bytes(
            encoding=Encoding.Raw, format=PublicFormat.Raw
        )
        signer = cls(
            private_key=pk,
            pubkey_hex=pub_bytes.hex(),
            name=name,
            derivation_path=derivation_path,
        )
        # When keys.load_device_private_key opened the device's
        # ML-DSA-87 key along with this one, the signer carries it
        try:
            from app import pq_sign as _pq_sign
            signer.pq = _pq_sign.loaded_for(signer.pubkey_hex)
        except Exception:
            signer.pq = None
        return signer


def init_db(conn: sqlite3.Connection) -> None:
    """Create logbook tables. Idempotent and resilient to prior state.

    Handles three cases:
    1. Fresh install: CREATE TABLE creates the table with full v1 shape.
    2. Already-v1 install: CREATE TABLE IF NOT EXISTS is a no-op; ALTER
       checks find columns already present; indices already exist.
    3. **Pre-existing v0 install** (from before the v1 logbook):
       CREATE TABLE IF NOT EXISTS is a no-op leaving the v0-shape table.
       The ALTER TABLE block then adds missing v1 columns. Existing v0
       rows keep NULL in those columns — they're identifiable as "v0
       row" by the verifier, which returns a clear "missing v1 envelope
       fields" message rather than crashing.

    Caller passes a conn that already has 'logbook' attached.
    """
    # Create the table at v1 spec (no-op if it already exists)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS logbook.logbook_events (
            id                       INTEGER PRIMARY KEY AUTOINCREMENT,
            ts                       TEXT NOT NULL,
            kind                     TEXT NOT NULL,
            payload_json             TEXT NOT NULL,
            signer                   TEXT NOT NULL,
            prev_hash                TEXT NOT NULL,
            signature                TEXT NOT NULL,
            anchor_batch_id          INTEGER,
            severity                 TEXT NOT NULL DEFAULT 'info',
            client_event_id          TEXT UNIQUE,
            timestamp_unix_seconds   INTEGER,
            classification           TEXT DEFAULT 'SYSTEM'
        )
    """)

    # If we just created the table fresh, the v1 columns are already
    # present. If the table pre-existed at v0 shape, the columns are
    # missing -- ALTER TABLE ADD COLUMN to bring them in.
    #
    # SCOPE BOUNDARY:
    # This ALTER-on-init behavior is BOUNDED to the v0->v1 transition
    # recovery path. It exists ONLY because a v0-shape table can still be
    # there and needs its v1 columns added at next boot. It is NOT a general
    # "auto-migrate schema on connect" pattern -- that pattern is locked
    # AGAINST by the migration discipline (explicit runner + PRAGMA
    # user_version + operator acknowledgment). This block MUST be removed
    # once no operator box can still be in pre-v1 state. Do not extend it
    # to add columns for any future schema change; future migrations go
    # through scripts/migrate*.ps1, never here.
    existing_cols = {
        row[1] for row in conn.execute(
            "PRAGMA logbook.table_info(logbook_events)"
        ).fetchall()
    }
    v1_columns_needed = [
        ("client_event_id", "TEXT UNIQUE"),
        ("timestamp_unix_seconds", "INTEGER"),
        ("classification", "TEXT DEFAULT 'SYSTEM'"),
    ]
    for col_name, col_type in v1_columns_needed:
        if col_name not in existing_cols:
            # SQLite doesn't accept UNIQUE in ALTER TABLE ADD COLUMN
            # directly; UNIQUE constraints from ALTER are enforced via
            # the index we create below. So strip UNIQUE from the type
            # spec for ALTER and rely on the explicit unique index.
            alter_type = col_type.replace("UNIQUE", "").strip()
            conn.execute(
                f"ALTER TABLE logbook.logbook_events "
                f"ADD COLUMN {col_name} {alter_type}"
            )

    # Indices. CREATE INDEX IF NOT EXISTS now safe because the columns
    # are guaranteed to exist by this point.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS logbook.idx_lb_ts "
        "ON logbook_events(ts)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS logbook.idx_lb_kind "
        "ON logbook_events(kind)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS logbook.idx_lb_signer "
        "ON logbook_events(signer)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS logbook.idx_lb_pending_anchor "
        "ON logbook_events(anchor_batch_id) WHERE anchor_batch_id IS NULL"
    )
    # Unique index serves both as index (for lookups) and as the UNIQUE
    # constraint enforcement (since ALTER TABLE couldn't carry UNIQUE).
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS logbook.idx_lb_client_event_id "
        "ON logbook_events(client_event_id) WHERE client_event_id IS NOT NULL"
    )

    # Signers + anchors tables
    conn.execute("""
        CREATE TABLE IF NOT EXISTS logbook.logbook_signers (
            pubkey_hex      TEXT PRIMARY KEY,
            name            TEXT NOT NULL,
            derivation_path TEXT NOT NULL,
            registered_ts   TEXT NOT NULL,
            revoked_ts      TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS logbook.logbook_anchors (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            submitted_ts    TEXT NOT NULL,
            calendar_urls   TEXT NOT NULL,
            merkle_root     TEXT NOT NULL,
            event_count     INTEGER NOT NULL,
            receipt_blob    BLOB,
            confirmed_ts    TEXT,
            bitcoin_height  INTEGER
        )
    """)


def register_signer(conn: sqlite3.Connection, signer: Signer) -> None:
    """Record a device sub-key in logbook_signers.

    Idempotent: if the pubkey is already registered with the same name,
    no-op. Different name on the same pubkey raises.
    """
    row = conn.execute(
        "SELECT name FROM logbook.logbook_signers WHERE pubkey_hex = ?",
        (signer.pubkey_hex,),
    ).fetchone()
    if row is not None:
        existing_name = row[0] if not hasattr(row, "keys") else row["name"]
        if existing_name != signer.name:
            raise ValueError(
                f"pubkey {signer.pubkey_hex[:8]}... already registered "
                f"as '{existing_name}', cannot rename to '{signer.name}'"
            )
        return
    conn.execute(
        """INSERT INTO logbook.logbook_signers
           (pubkey_hex, name, derivation_path, registered_ts)
           VALUES (?, ?, ?, ?)""",
        (signer.pubkey_hex, signer.name, signer.derivation_path, _now_iso()),
    )


def _last_event_for_signer(
    conn: sqlite3.Connection,
    signer_pubkey_hex: str,
) -> dict | None:
    """Return full last-event row for this signer's chain (for prev_hash
    computation), or None if no events yet.
    """
    row = conn.execute(
        "SELECT id, ts, kind, payload_json, signer, prev_hash, signature, "
        "client_event_id, timestamp_unix_seconds "
        "FROM logbook.logbook_events WHERE signer = ? "
        "ORDER BY id DESC LIMIT 1",
        (signer_pubkey_hex,),
    ).fetchone()
    if row is None:
        return None
    if hasattr(row, "keys"):
        return dict(row)
    return {
        "id": row[0], "ts": row[1], "kind": row[2], "payload_json": row[3],
        "signer": row[4], "prev_hash": row[5], "signature": row[6],
        "client_event_id": row[7], "timestamp_unix_seconds": row[8],
    }


def _last_signature_for_signer(
    conn: sqlite3.Connection,
    signer_pubkey_hex: str,
) -> str | None:
    """Legacy v0 helper — returns prev signature only. Kept for any v0
    code path that may still call it. v1 emit uses _last_event_for_signer.
    """
    row = conn.execute(
        "SELECT signature FROM logbook.logbook_events "
        "WHERE signer = ? ORDER BY id DESC LIMIT 1",
        (signer_pubkey_hex,),
    ).fetchone()
    if row is None:
        return None
    return row[0] if not hasattr(row, "keys") else row["signature"]


def hold_write_lock(conn: sqlite3.Connection) -> None:
    """Before the chain's last entry is read and a new one is linked to it:
    from here to the caller's commit no other thread and no other program
    can add an entry in between. The statement changes no row; it takes the
    logbook's write lock (and only that one)."""
    conn.execute("UPDATE logbook.logbook_events SET id = id WHERE 0")


def _gen_client_event_id() -> str:
    """Generate a fresh UUID v4 hex for emitter-generated client_event_id."""
    import uuid
    return uuid.uuid4().hex


def emit(
    conn: sqlite3.Connection,
    kind: str,
    payload: dict[str, Any],
    signer: Signer,
    client_event_id: str | None = None,
) -> int:
    """v1: Sign and persist a new event under the v1 envelope spec.

    Envelope: {client_event_id, kind, payload, prev_hash, signer_pubkey,
               timestamp_unix_seconds, signature}
    Signature covers JCS-canonical envelope with signature="".
    prev_hash = sha256 of prior event's full canonical envelope (incl sig).
    Idempotent on client_event_id (re-emit returns the prior id).

    Caller is responsible for transactions if atomicity with surrounding
    writes is desired. We do not commit here.
    """
    if kind not in KIND_REGISTRY:
        raise ValueError(f"unknown event kind: {kind}")
    if KIND_REGISTRY[kind].get("reserved") == "true":
        raise ValueError(
            f"event kind {kind} is reserved-but-not-implemented in v0.1"
        )

    # The sky for this minute is worked out first (and kept for the
    # minute), so that the lock below is held only for a moment
    if kind != "celestial_witness/v1" and "_celestial_witness" not in payload:
        try:
            from app import celestial_witness as _sky
            _sky.compute_global_layer(_now_unix())
        except Exception:
            pass
    hold_write_lock(conn)

    if client_event_id is None:
        client_event_id = _gen_client_event_id()
    else:
        # Idempotency check: if this client_event_id already exists for
        # this signer, return its id without re-emitting.
        existing = conn.execute(
            "SELECT id FROM logbook.logbook_events "
            "WHERE client_event_id = ? AND signer = ?",
            (client_event_id, signer.pubkey_hex),
        ).fetchone()
        if existing is not None:
            return existing[0] if not hasattr(existing, "keys") else existing["id"]

    # A signer with a post-quantum key signs its key entry (pq-key/v1)
    # before anything else; a signer whose entries carry ML-DSA-87
    # signatures and has no such key loaded signs nothing (PQError)
    from app import pq_sign as _pq_sign
    _pq_sign.before_emit(conn, signer, kind, payload)

    timestamp_unix = _now_unix()
    ts_iso = datetime.fromtimestamp(timestamp_unix, timezone.utc).isoformat(
        timespec="seconds"
    )

    # Celestial witness. Add the DEFAULT global/time-binding layer
    # to every event's payload BEFORE signing, so it's covered by the
    # signature. The global layer is latitude-INDEPENDENT (no location
    # disclosure). The location-binding layer is per-event opt-in (caller
    # sets payload["_celestial_bind_location"]=True) and only applies when
    # a real, non-placeholder location is set -- never against a placeholder.
    #
    # Fences: first-principles only (no weather/observed/fetch), minimal-
    # disclosure default (global only). If Skyfield/ephemeris is absent the
    # witness records available:false -- the event still emits (the witness
    # is an additive record of the sky for the claimed time -- not tamper
    # evidence, as the signer can compute it for any time -- and not a hard
    # dependency of emitting).
    #
    # The witness is NOT added to celestial_witness/v1 events themselves
    # (avoid recursion) nor to the witness on a witness.
    if kind != "celestial_witness/v1" and "_celestial_witness" not in payload:
        try:
            from app import celestial_witness as _cw
            bind = bool(payload.get("_celestial_bind_location"))
            lat = lon = None
            is_placeholder = True
            if bind:
                try:
                    from app import celestial as _cel
                    _loc = _cel.load_location()
                    is_placeholder = _loc.is_placeholder
                    if not is_placeholder:
                        lat, lon = _loc.lat_deg, _loc.lon_deg
                except Exception:
                    is_placeholder = True
            witness = _cw.compute_witness(
                timestamp_unix, location_bind=bind,
                lat_deg=lat, lon_deg=lon, is_placeholder=is_placeholder,
            )
            # Strip the opt-in control flag; it's not part of the signed
            # semantic payload (the witness result records what was bound).
            payload = {k: v for k, v in payload.items()
                       if k != "_celestial_bind_location"}
            payload["_celestial_witness"] = witness
        except Exception:
            # Witness compute must never block emitting a chain event.
            pass

    # Compute prev_hash from the last event in this signer's chain.
    prev_event = _last_event_for_signer(conn, signer.pubkey_hex)
    if prev_event is None:
        prev_hash = GENESIS_PREV_HASH
    else:
        # Reconstruct prior event's envelope and canonicalize WITH signature
        # to compute prev_hash for this event.
        prior_envelope = _reconstruct_envelope_from_row(prev_event)
        prev_hash = _v1_prev_hash_for_event(prior_envelope)

    # Build envelope for signing (signature="")
    envelope_for_sig = _build_envelope_v1(
        client_event_id=client_event_id,
        kind=kind,
        payload=payload,
        prev_hash=prev_hash,
        signer_pubkey=signer.pubkey_hex,
        timestamp_unix_seconds=timestamp_unix,
        signature="",
    )
    signing_bytes = _signing_bytes_v1(envelope_for_sig)
    signature_hex = signer.private_key.sign(signing_bytes).hex()

    # Payload-only canonical JSON for storage (display + back-compat with
    # the legacy schema column that holds the payload).
    from app.canonical import canonicalize as _jcs
    payload_json_canonical = _jcs(payload).decode("utf-8")

    info = KIND_REGISTRY[kind]
    severity = info["severity"]
    classification = info.get("classification", CLASSIFICATION_SYSTEM)

    cur = conn.execute(
        """INSERT INTO logbook.logbook_events
           (ts, kind, payload_json, signer, prev_hash, signature, severity,
            client_event_id, timestamp_unix_seconds, classification)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (ts_iso, kind, payload_json_canonical, signer.pubkey_hex,
         prev_hash, signature_hex, severity,
         client_event_id, timestamp_unix, classification),
    )
    # The entry's head, signed with the same key and kept with the
    # entry in this transaction, for the outside witness
    # (app/head_witness.py): no head, no entry
    from app import head_witness as _head_witness
    _head_witness.record_head(
        conn, event_id=cur.lastrowid, kind=kind, ts=timestamp_unix, prev_hash=prev_hash,
        entry_hash=_v1_prev_hash_for_event(dict(envelope_for_sig, signature=signature_hex)),
        signer=signer)
    # The entry's ML-DSA-87 signature, over its stored bytes (the
    # envelope with its Ed25519 signature), kept with it in this
    # transaction: no post-quantum signature, no entry
    _pq_sign.after_emit(conn, cur.lastrowid,
                        _storage_bytes_v1(dict(envelope_for_sig, signature=signature_hex)), signer)
    return cur.lastrowid


def _reconstruct_envelope_from_row(row: dict) -> dict:
    """Rebuild a v1 envelope dict from a stored event row.

    Used to compute prev_hash for the next event in the chain — we need
    the prior event's canonical envelope bytes (including signature).
    """
    import json as _json
    payload = _json.loads(row["payload_json"])
    return _build_envelope_v1(
        client_event_id=row["client_event_id"],
        kind=row["kind"],
        payload=payload,
        prev_hash=row["prev_hash"],
        signer_pubkey=row["signer"],
        timestamp_unix_seconds=row["timestamp_unix_seconds"],
        signature=row["signature"],
    )


def verify_event(
    conn: sqlite3.Connection,
    event_id: int,
) -> tuple[bool, str]:
    """Verify a single v1 event's signature.

    Returns (ok, reason). reason is empty on success.
    """
    row = conn.execute(
        "SELECT ts, kind, payload_json, signer, prev_hash, signature, "
        "client_event_id, timestamp_unix_seconds "
        "FROM logbook.logbook_events WHERE id = ?",
        (event_id,),
    ).fetchone()
    if row is None:
        return False, f"event {event_id} not found"

    if hasattr(row, "keys"):
        r = dict(row)
    else:
        r = {
            "ts": row[0], "kind": row[1], "payload_json": row[2],
            "signer": row[3], "prev_hash": row[4], "signature": row[5],
            "client_event_id": row[6], "timestamp_unix_seconds": row[7],
        }

    # v1 verification requires the v1 fields
    if r.get("client_event_id") is None or r.get("timestamp_unix_seconds") is None:
        return False, (
            f"event {event_id} missing v1 envelope fields (client_event_id, "
            f"timestamp_unix_seconds). May be a pre-migration v0 row."
        )

    import json as _json
    payload = _json.loads(r["payload_json"])
    envelope_for_sig = _build_envelope_v1(
        client_event_id=r["client_event_id"],
        kind=r["kind"],
        payload=payload,
        prev_hash=r["prev_hash"],
        signer_pubkey=r["signer"],
        timestamp_unix_seconds=r["timestamp_unix_seconds"],
        signature="",
    )
    signing_bytes = _signing_bytes_v1(envelope_for_sig)
    try:
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(r["signer"]))
        pub.verify(bytes.fromhex(r["signature"]), signing_bytes)
    except InvalidSignature:
        return False, "v1 signature verification failed"
    except Exception as exc:
        return False, f"v1 verify error: {exc}"

    # And its ML-DSA-87 signature, when its signer has a post-quantum
    # key entry at or before it (app/pq_sign.py)
    from app import pq_sign as _pq_sign
    return _pq_sign.check_event(conn, event_id, dict(envelope_for_sig, signature=r["signature"]))


def verify_chain(
    conn: sqlite3.Connection,
    signer_pubkey_hex: str | None = None,
    from_id: int | None = None,
) -> tuple[bool, int | None, str]:
    """Walk the chain in order. Recompute prev_hash links + verify every
    signature.

    If signer_pubkey_hex is given, verify only that signer's chain.
    Otherwise verify every signer's chain (each chain independent).

    Returns (ok, first_bad_event_id, reason). first_bad_event_id is None
    on success.
    """
    if signer_pubkey_hex is not None:
        signers = [signer_pubkey_hex]
    else:
        rows = conn.execute(
            "SELECT DISTINCT signer FROM logbook.logbook_events"
        ).fetchall()
        signers = [r[0] if not hasattr(r, "keys") else r["signer"] for r in rows]

    for signer_hex in signers:
        q = (
            "SELECT id, ts, kind, payload_json, signer, prev_hash, signature, "
            "client_event_id, timestamp_unix_seconds "
            "FROM logbook.logbook_events WHERE signer = ?"
        )
        params: tuple[Any, ...] = (signer_hex,)
        if from_id is not None:
            q += " AND id >= ?"
            params = (signer_hex, from_id)
        q += " ORDER BY id ASC"

        # From this signer's post-quantum key entry on, every entry
        # also needs an ML-DSA-87 signature that checks (app/pq_sign.py)
        from app import pq_sign as _pq_sign
        _pq_check = _pq_sign.ChainCheck(conn, signer_hex)
        expected_prev = GENESIS_PREV_HASH
        if from_id is not None and from_id > 1:
            first = conn.execute(q, params).fetchone()
            if first is None:
                continue
            expected_prev = (
                first["prev_hash"] if hasattr(first, "keys") else first[5]
            )

        for row in conn.execute(q, params):
            r = dict(row) if hasattr(row, "keys") else {
                "id": row[0], "ts": row[1], "kind": row[2],
                "payload_json": row[3], "signer": row[4],
                "prev_hash": row[5], "signature": row[6],
                "client_event_id": row[7], "timestamp_unix_seconds": row[8],
            }

            if r["prev_hash"] != expected_prev:
                return (
                    False, r["id"],
                    f"prev_hash mismatch at event {r['id']} "
                    f"(expected {expected_prev[:8]}..., got {r['prev_hash'][:8]}...)",
                )

            # v1 signature check
            if r["client_event_id"] is None or r["timestamp_unix_seconds"] is None:
                return False, r["id"], (
                    f"event {r['id']} missing v1 envelope fields; "
                    f"chain has mixed v0/v1 events (should not happen post-migration)"
                )

            import json as _json
            payload = _json.loads(r["payload_json"])
            envelope_for_sig = _build_envelope_v1(
                client_event_id=r["client_event_id"],
                kind=r["kind"],
                payload=payload,
                prev_hash=r["prev_hash"],
                signer_pubkey=r["signer"],
                timestamp_unix_seconds=r["timestamp_unix_seconds"],
                signature="",
            )
            signing_bytes = _signing_bytes_v1(envelope_for_sig)
            try:
                pub = Ed25519PublicKey.from_public_bytes(
                    bytes.fromhex(r["signer"])
                )
                pub.verify(bytes.fromhex(r["signature"]), signing_bytes)
            except InvalidSignature:
                # multi-algorithm — a silicon device key may be
                # ECDSA-P256. Fall back to the multi-algo verifier (Ed25519
                # already failed above; try P256) before declaring bad-sig.
                from app import root_of_trust as _rot
                if not _rot.verify_signature(r["signer"], _rot.ALGO_ECDSA_P256,
                                             bytes.fromhex(r["signature"]), signing_bytes):
                    return False, r["id"], f"bad signature at event {r['id']}"
            except Exception as exc:
                return False, r["id"], f"verify error at event {r['id']}: {exc}"

            # Next expected_prev = sha256 of THIS event's full envelope incl sig
            full_envelope = _build_envelope_v1(
                client_event_id=r["client_event_id"],
                kind=r["kind"],
                payload=payload,
                prev_hash=r["prev_hash"],
                signer_pubkey=r["signer"],
                timestamp_unix_seconds=r["timestamp_unix_seconds"],
                signature=r["signature"],
            )
            expected_prev = _v1_prev_hash_for_event(full_envelope)
            _pq_ok, _pq_why = _pq_check.entry(r, full_envelope)
            if not _pq_ok:
                return False, r["id"], _pq_why

    return True, None, ""


def time_steps_back(conn: sqlite3.Connection, limit: int = 20) -> dict[str, Any]:
    """Entries whose signed time is earlier than the entry before
    them in the same signer's chain. Not a broken chain -- a clock can be
    set back -- but it is also what a backdated entry looks like, so the
    verify paths report it. Returns {count, first: [...]} (at most
    `limit` listed)."""
    count, first = 0, []
    prev: dict[str, tuple[int, int]] = {}
    for row in conn.execute(
        "SELECT id, signer, timestamp_unix_seconds FROM logbook.logbook_events "
        "WHERE timestamp_unix_seconds IS NOT NULL ORDER BY signer, id"
    ):
        eid, signer, t = int(row[0]), str(row[1]), int(row[2])
        p = prev.get(signer)
        if p is not None and t < p[1]:
            count += 1
            if len(first) < limit:
                first.append({"event_id": eid, "previous_event_id": p[0],
                              "ts_unix": t, "previous_ts_unix": p[1],
                              "seconds_back": p[1] - t, "signer": signer[:16]})
        prev[signer] = (eid, t)
    return {"count": count, "first": first}


def list_events(
    conn: sqlite3.Connection,
    kind: str | None = None,
    signer: str | None = None,
    severity: str | None = None,
    since_iso: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Read events for the Logbook Shelf UI. Filterable.

    Returns dicts (not Row objects) so the caller can return them via JSON.
    """
    q = ["SELECT id, ts, kind, payload_json, signer, prev_hash, signature, "
         "       anchor_batch_id, severity "
         "FROM logbook.logbook_events WHERE 1=1"]
    params: list[Any] = []
    if kind:
        q.append(" AND kind = ?")
        params.append(kind)
    if signer:
        q.append(" AND signer = ?")
        params.append(signer)
    if severity:
        q.append(" AND severity = ?")
        params.append(severity)
    if since_iso:
        q.append(" AND ts >= ?")
        params.append(since_iso)
    q.append(" ORDER BY id DESC LIMIT ?")
    params.append(int(limit))

    out: list[dict[str, Any]] = []
    for row in conn.execute("".join(q), params):
        if hasattr(row, "keys"):
            out.append({k: row[k] for k in row.keys()})
        else:
            out.append({
                "id": row[0], "ts": row[1], "kind": row[2],
                "payload_json": row[3], "signer": row[4],
                "prev_hash": row[5], "signature": row[6],
                "anchor_batch_id": row[7], "severity": row[8],
            })
    return out


def pending_anchor_count(conn: sqlite3.Connection) -> int:
    """How many events are waiting for an OpenTimestamps anchor.

    The anchor scheduler reads this to decide when
    to fire a batch. Threshold: 10 events OR 1 hour, whichever first.
    """
    row = conn.execute(
        "SELECT COUNT(*) FROM logbook.logbook_events "
        "WHERE anchor_batch_id IS NULL"
    ).fetchone()
    return int(row[0])
