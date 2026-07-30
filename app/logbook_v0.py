"""
v0 Logbook verifier — read-only, frozen at home1h migration.

This module reads events from `data/logbook_v0_archive.db` (the archived
pre-v1 chain) and verifies them under v0 canonical-bytes rules. It is
NEVER used to write new events. After home1h migration, the v0 archive
is appendable-by-no-one; only verifiable.

v0 canonical-bytes formula:
    sha256(kind || 0x1F || payload_json || 0x1F || signer || 0x1F ||
           prev_hash || 0x1F || ts)

Where:
  - payload_json = json.dumps(payload, sort_keys=True, separators=(',', ':'))
  - ts = ISO-8601 UTC string with seconds precision
  - prev_hash = sha256(prev_event.signature) for the prior event,
    or "0" * 64 for the chain's first event

This formula differs from v1 in three documented ways:
  1. Custom 0x1F-separator concat (not JCS Compatible Subset)
  2. ISO-8601 string timestamp (not integer unix seconds)
  3. prev_hash links the prior SIGNATURE ONLY, not the full canonical
     envelope including signature

These divergences are why home1h migrated to v1: each is a legitimate
sovereignty improvement (JCS is auditable spec; integer timestamps remove
parsing ambiguity; full-envelope prev_hash gets defense-in-depth tying
signature integrity to chain integrity).

Tests verify that no v0 WRITE path exists in this module — only
verification. A regression that adds emit() here would corrupt the
historical archive.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Iterator

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature


# v0 separator: ASCII Unit Separator. Locked at home1h migration.
_V0_SEP = b"\x1f"
_V0_GENESIS_PREV_HASH = "0" * 64


def _v0_canonical_payload_json(payload: dict) -> str:
    """Reproduce v0's payload canonical form for digest computation.

    v0 used Python's json.dumps with sort_keys=True and compact separators.
    This is NOT JCS-compatible (e.g. JSON serializers may emit ASCII
    escape sequences differently for non-ASCII content), but it's what
    v0 events were signed under, so the verifier must match exactly.
    """
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def _v0_signed_bytes(
    kind: str,
    payload_json: str,
    signer: str,
    prev_hash: str,
    ts: str,
) -> bytes:
    """Reproduce v0's digest formula. NEVER call this for new events."""
    h = hashlib.sha256()
    h.update(kind.encode("ascii"))
    h.update(_V0_SEP)
    h.update(payload_json.encode("utf-8"))
    h.update(_V0_SEP)
    h.update(signer.encode("ascii"))
    h.update(_V0_SEP)
    h.update(prev_hash.encode("ascii"))
    h.update(_V0_SEP)
    h.update(ts.encode("ascii"))
    return h.digest()


def archive_db_path(data_dir: Path) -> Path:
    """Where the v0 archive lives after migration."""
    return data_dir / "logbook_v0_archive.db"


def archive_exists(data_dir: Path) -> bool:
    return archive_db_path(data_dir).exists()


def open_archive(data_dir: Path) -> sqlite3.Connection:
    """Open the v0 archive in read-only mode.

    Returns a sqlite3.Connection opened with mode=ro URI so SQLite itself
    refuses any write. Code-path-discipline + filesystem-level protection.
    """
    p = archive_db_path(data_dir)
    if not p.exists():
        raise FileNotFoundError(f"v0 archive not found at {p}")
    uri = f"file:{p}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def list_archive_events(
    conn: sqlite3.Connection,
    limit: int = 200,
    kind_filter: str | None = None,
    severity_filter: str | None = None,
) -> list[dict]:
    """Read events from the v0 archive. Read-only by SQLite mode flag."""
    q = (
        "SELECT id, ts, kind, signer, severity, anchor_batch_id, payload_json, "
        "signature, prev_hash FROM logbook_events"
    )
    wheres = []
    params: list = []
    if kind_filter:
        wheres.append("kind = ?")
        params.append(kind_filter)
    if severity_filter:
        wheres.append("severity = ?")
        params.append(severity_filter)
    if wheres:
        q += " WHERE " + " AND ".join(wheres)
    q += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    rows = []
    for r in conn.execute(q, params).fetchall():
        rows.append({
            "id": r["id"],
            "ts": r["ts"],
            "kind": r["kind"],
            "signer_short": (r["signer"] or "")[:12],
            "signer": r["signer"],
            "severity": r["severity"],
            "anchor_batch_id": r["anchor_batch_id"],
            "anchored": r["anchor_batch_id"] is not None,
            "payload_preview": (r["payload_json"] or "")[:300],
            "payload_full": r["payload_json"] or "",
            "signature": r["signature"],
            "prev_hash": r["prev_hash"],
        })
    return rows


def archive_stats(conn: sqlite3.Connection) -> dict:
    """Read-only stats from the archive."""
    total = conn.execute("SELECT COUNT(*) FROM logbook_events").fetchone()[0]
    anchored = conn.execute(
        "SELECT COUNT(*) FROM logbook_events WHERE anchor_batch_id IS NOT NULL"
    ).fetchone()[0]
    first_row = conn.execute(
        "SELECT ts FROM logbook_events ORDER BY id ASC LIMIT 1"
    ).fetchone()
    last_row = conn.execute(
        "SELECT ts FROM logbook_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    kinds = [
        r[0] for r in conn.execute(
            "SELECT DISTINCT kind FROM logbook_events ORDER BY kind"
        ).fetchall()
    ]
    return {
        "total_events": total,
        "anchored": anchored,
        "first_ts": first_row[0] if first_row else None,
        "last_ts": last_row[0] if last_row else None,
        "distinct_kinds": kinds,
    }


def verify_event(conn: sqlite3.Connection, event_id: int) -> tuple[bool, str]:
    """Verify a single v0 event's signature under v0 rules."""
    row = conn.execute(
        "SELECT ts, kind, payload_json, signer, prev_hash, signature "
        "FROM logbook_events WHERE id = ?",
        (event_id,),
    ).fetchone()
    if row is None:
        return False, f"event {event_id} not found in v0 archive"

    digest = _v0_signed_bytes(
        row["kind"], row["payload_json"], row["signer"],
        row["prev_hash"], row["ts"],
    )
    try:
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(row["signer"]))
        pub.verify(bytes.fromhex(row["signature"]), digest)
    except InvalidSignature:
        return False, "v0 signature did not verify"
    except Exception as e:
        return False, f"v0 verification error: {e}"
    return True, ""


def verify_chain(conn: sqlite3.Connection) -> tuple[bool, int | None, str]:
    """Walk the v0 archive in id order and verify every event under v0 rules.

    Returns (all_ok, first_bad_event_id, reason).
    """
    last_sig_by_signer: dict[str, str] = {}
    rows = conn.execute(
        "SELECT id, ts, kind, payload_json, signer, prev_hash, signature "
        "FROM logbook_events ORDER BY id ASC"
    ).fetchall()
    for r in rows:
        # Chain link check: prev_hash should equal sha256(prev_sig_for_signer)
        prev_sig = last_sig_by_signer.get(r["signer"])
        expected_prev = (
            _V0_GENESIS_PREV_HASH if prev_sig is None
            else hashlib.sha256(bytes.fromhex(prev_sig)).hexdigest()
        )
        if r["prev_hash"] != expected_prev:
            return False, r["id"], (
                f"prev_hash mismatch at event {r['id']}: "
                f"expected {expected_prev[:16]}..., got {r['prev_hash'][:16]}..."
            )

        # Signature check
        digest = _v0_signed_bytes(
            r["kind"], r["payload_json"], r["signer"],
            r["prev_hash"], r["ts"],
        )
        try:
            pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(r["signer"]))
            pub.verify(bytes.fromhex(r["signature"]), digest)
        except InvalidSignature:
            return False, r["id"], f"signature invalid at event {r['id']}"
        except Exception as e:
            return False, r["id"], f"verify error at event {r['id']}: {e}"

        last_sig_by_signer[r["signer"]] = r["signature"]

    return True, None, ""


# Intentional absence:
#   - No emit() function in this module. v0 events are never written
#     after migration. Tests verify this absence.
#   - No init_db() function. The v0 archive's schema is inherited
#     from logbook.db as it was at migration time.
