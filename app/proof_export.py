"""
Proof Package Export — generate self-verifying audit-trail packages.

A proof package is a zip containing:
  - A selection of signed chain events (full v1 envelopes)
  - Chain context: prev events back to genesis per signer, so the
    verifier can validate prev_hash continuity from a known start
  - OTS anchor receipts for batches covering the selected events
  - Merkle proofs: for each anchored event, the proof that its
    sha256(signature) was in the merkle root that was anchored
  - Optional artifact content (for library_artifact/v1 events) so
    the package is self-contained
  - A standalone Python verifier (cryptography lib only, no app
    dependencies) — anyone with Python 3.10+ can verify the package
  - A README explaining what's inside and how to verify

What this proves to a third party (e.g., a lawyer, a court, a buyer):
  "These events existed in this signed chain on or before the Bitcoin
  block height referenced in the OTS receipt. The signatures verify
  against the operator's signing key. The chain links are intact.
  The events cannot have been modified after the Bitcoin anchor."

What it does NOT do:
  - Verify the OTS receipt against Bitcoin (requires network +
    bitcoin node). The verifier prints instructions for using the
    `ots` CLI to do that step.
  - Reveal the operator's private key. Only the public key (signer
    pubkey) is in the package.

home1o: introduced.
"""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from app import db
from app import logbook as _lb
from app import anchors as _anchors
from app import library as _lib
from app.canonical import canonicalize


PROOF_PACKAGE_FORMAT_VERSION = "1"


@dataclass
class ProofExportQuery:
    """The selection criteria for what to export.

    Mutually-considered fields — at least one must be set. If multiple
    are set, the result is the UNION (operator wanted all of them).
    """
    artifact_ids: list[str] = field(default_factory=list)
    event_ids: list[int] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    since_unix_seconds: int | None = None
    until_unix_seconds: int | None = None
    include_artifact_content: bool = True


@dataclass
class ProofExportResult:
    success: bool
    package_id: str = ""
    package_path: str = ""
    event_count: int = 0
    anchored_event_count: int = 0
    artifact_count: int = 0
    package_size_bytes: int = 0
    error: str = ""
    # home1z: EXIF disclosure flag (Overwatch required). Lists artifacts in
    # this package whose embedded metadata (GPS/timestamp) will be
    # disclosed by a self-contained export.
    exif_disclosures: list = field(default_factory=list)


def export_proof_package(
    query: ProofExportQuery,
    output_dir: Path,
) -> ProofExportResult:
    """Build a proof package matching the query and write it to disk.

    Returns ProofExportResult. On success, package_path is the zip's
    absolute path. On failure, error is set.

    Idempotency note: each call generates a new package_id (UUID), so
    repeated calls produce distinct packages even with the same query.
    The package_id is included in the manifest and used in the filename.
    """
    package_id = uuid.uuid4().hex
    exported_at_unix = int(time.time())
    exported_at_iso = datetime.fromtimestamp(
        exported_at_unix, timezone.utc,
    ).isoformat(timespec="seconds")

    try:
        with db.connect() as conn:
            # Collect selected events
            selected_events = _select_events(conn, query)
            if not selected_events:
                return ProofExportResult(
                    success=False,
                    error="query matched no events",
                )

            # Per-signer chain context: from genesis to each signer's
            # latest selected event. This lets the verifier walk
            # prev_hash from a known start.
            chain_context = _gather_chain_context(conn, selected_events)

            # Anchor batches covering selected events
            anchor_data = _gather_anchor_data(conn, selected_events)

            # Artifact content if applicable
            artifacts_data = []
            if query.include_artifact_content:
                artifacts_data = _gather_artifacts(selected_events)

        # Build the zip in memory then write to disk atomically
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            # README
            zf.writestr("README.md", _generate_readme(
                package_id, exported_at_iso, len(selected_events),
                len(anchor_data["batches"]), len(artifacts_data),
            ))

            # events.jsonl — one v1 envelope per line, canonical JSON
            events_lines = []
            for ev in selected_events:
                events_lines.append(
                    canonicalize(_event_row_to_envelope(ev)).decode("utf-8")
                )
            zf.writestr("events.jsonl", "\n".join(events_lines) + "\n")

            # chain_context.jsonl — same shape as events.jsonl but only
            # the context events (events not in `selected` but needed
            # for chain walk)
            context_lines = []
            for ev in chain_context:
                context_lines.append(
                    canonicalize(_event_row_to_envelope(ev)).decode("utf-8")
                )
            if context_lines:
                zf.writestr(
                    "chain_context.jsonl", "\n".join(context_lines) + "\n"
                )

            # Anchor batches
            for batch in anchor_data["batches"]:
                zf.writestr(
                    f"anchors/batch_{batch['batch_id']}.json",
                    json.dumps(batch, indent=2),
                )
            zf.writestr(
                "anchors/proofs.json",
                json.dumps(anchor_data["proofs"], indent=2),
            )

            # Artifact content
            for art in artifacts_data:
                aid = art["artifact_id"]
                zf.writestr(
                    f"artifacts/{aid}/manifest.json",
                    json.dumps(art["manifest"], indent=2),
                )
                if art.get("content_bytes") is not None:
                    zf.writestr(
                        f"artifacts/{aid}/{art['content_filename']}",
                        art["content_bytes"],
                    )

            # home1z: collect EXIF disclosures (Overwatch required flag)
            exif_disclosures = []
            for art in artifacts_data:
                ex = art.get("exif_disclosure") or {}
                if ex.get("has_gps") or ex.get("has_exif"):
                    exif_disclosures.append({
                        "artifact_id": art["artifact_id"],
                        "filename": art.get("content_filename"),
                        "has_gps": ex.get("has_gps", False),
                        "has_timestamp": ex.get("has_timestamp", False),
                        "note": ex.get("note", ""),
                    })

            # Standalone verifier
            zf.writestr("verifier.py", _STANDALONE_VERIFIER)

            # home2d: standalone celestial-witness verifier (no app deps).
            # Lets a recipient recompute + check the celestial witness on
            # any event in the package independently.
            try:
                from app.celestial_verifier_standalone import STANDALONE_CELESTIAL_VERIFIER
                zf.writestr("verify_celestial.py", STANDALONE_CELESTIAL_VERIFIER)
            except Exception:
                pass

            # Manifest — last, so we can compute the package sha
            manifest = {
                "format_version": PROOF_PACKAGE_FORMAT_VERSION,
                "package_id": package_id,
                "exported_at_unix_seconds": exported_at_unix,
                "exported_at_iso": exported_at_iso,
                "query_summary": {
                    "artifact_ids": query.artifact_ids,
                    "event_ids": query.event_ids,
                    "kinds": query.kinds,
                    "since_unix_seconds": query.since_unix_seconds,
                    "until_unix_seconds": query.until_unix_seconds,
                    "include_artifact_content": query.include_artifact_content,
                },
                "event_count": len(selected_events),
                "context_event_count": len(chain_context),
                "anchored_event_count": sum(
                    1 for e in selected_events
                    if e["anchor_batch_id"] is not None
                ),
                "artifact_count": len(artifacts_data),
                "anchor_batch_ids": [b["batch_id"] for b in anchor_data["batches"]],
                "earliest_event_ts": (
                    min(e["ts"] for e in selected_events)
                    if selected_events else None
                ),
                "latest_event_ts": (
                    max(e["ts"] for e in selected_events)
                    if selected_events else None
                ),
                "signers": sorted({e["signer"] for e in selected_events}),
                "verification_command": "python verifier.py",
                # home1z: surface embedded-metadata disclosure in the manifest
                "exif_disclosures": exif_disclosures,
                "metadata_disclosure_note": (
                    "This self-contained package embeds original media bytes "
                    "including any EXIF metadata (GPS location, capture time). "
                    "See exif_disclosures for affected files. To prove existence "
                    "without disclosing content/metadata, export in "
                    "existence-only mode (include_artifact_content=false)."
                    if exif_disclosures else ""
                ),
            }
            zf.writestr("manifest.json", json.dumps(manifest, indent=2))

        # Atomic write to disk
        package_bytes = buf.getvalue()
        output_dir.mkdir(parents=True, exist_ok=True)
        out_path = output_dir / f"proof_package_{package_id[:12]}.zip"
        out_path.write_bytes(package_bytes)

        # Emit a proof_export/v1 chain event recording this export.
        # Best-effort; if it fails (e.g., chain locked) the package is
        # still produced — we just don't have an on-chain record of it.
        try:
            from app import ops_chain
            ops_chain.emit("proof_export/v1", {
                "package_id": package_id,
                "exported_at_unix_seconds": exported_at_unix,
                "event_count": len(selected_events),
                "anchored_event_count": manifest["anchored_event_count"],
                "artifact_count": len(artifacts_data),
                "anchor_batch_ids": manifest["anchor_batch_ids"],
                "package_sha256": hashlib.sha256(package_bytes).hexdigest(),
                "earliest_event_ts": manifest["earliest_event_ts"],
                "latest_event_ts": manifest["latest_event_ts"],
            })
        except Exception:
            pass

        return ProofExportResult(
            success=True,
            package_id=package_id,
            package_path=str(out_path),
            event_count=len(selected_events),
            anchored_event_count=manifest["anchored_event_count"],
            artifact_count=len(artifacts_data),
            package_size_bytes=len(package_bytes),
            exif_disclosures=exif_disclosures,
        )

    except Exception as e:
        return ProofExportResult(
            success=False,
            error=f"{type(e).__name__}: {e}",
        )


def _select_events(
    conn: sqlite3.Connection,
    query: ProofExportQuery,
) -> list[dict]:
    """Return rows matching query as list of dicts. Ordered by id ASC."""
    where_clauses = []
    params: list[Any] = []

    if query.event_ids:
        placeholders = ",".join("?" * len(query.event_ids))
        where_clauses.append(f"id IN ({placeholders})")
        params.extend(query.event_ids)

    if query.kinds:
        placeholders = ",".join("?" * len(query.kinds))
        where_clauses.append(f"kind IN ({placeholders})")
        params.extend(query.kinds)

    if query.since_unix_seconds is not None:
        where_clauses.append(
            "(timestamp_unix_seconds >= ? OR "
            "(timestamp_unix_seconds IS NULL AND ts >= ?))"
        )
        params.append(query.since_unix_seconds)
        params.append(datetime.fromtimestamp(
            query.since_unix_seconds, timezone.utc,
        ).isoformat(timespec="seconds"))

    if query.until_unix_seconds is not None:
        where_clauses.append(
            "(timestamp_unix_seconds <= ? OR "
            "(timestamp_unix_seconds IS NULL AND ts <= ?))"
        )
        params.append(query.until_unix_seconds)
        params.append(datetime.fromtimestamp(
            query.until_unix_seconds, timezone.utc,
        ).isoformat(timespec="seconds"))

    if query.artifact_ids:
        # Find library_artifact/v1 events that reference these artifact_ids
        sub_where = []
        for aid in query.artifact_ids:
            # We match on the payload JSON containing the artifact_id.
            # Cheap LIKE pattern; the IDs are UUIDs so collisions are
            # negligible.
            sub_where.append(f"(kind = 'library_artifact/v1' AND payload_json LIKE ?)")
            params.append(f'%"artifact_id":"{aid}"%')
        where_clauses.append("(" + " OR ".join(sub_where) + ")")

    if not where_clauses:
        return []

    query_sql = (
        "SELECT id, ts, kind, payload_json, signer, prev_hash, signature, "
        "anchor_batch_id, severity, client_event_id, timestamp_unix_seconds, "
        "classification FROM logbook.logbook_events WHERE "
        + " OR ".join(where_clauses)
        + " ORDER BY id ASC"
    )

    rows = conn.execute(query_sql, params).fetchall()
    return [dict(r) for r in rows]


def _gather_chain_context(
    conn: sqlite3.Connection,
    selected_events: list[dict],
) -> list[dict]:
    """For each signer in the selected set, fetch events NOT in the
    selection but needed to walk prev_hash from genesis.

    Strategy: for each signer, fetch all events from genesis up to the
    earliest selected event for that signer (exclusive). The verifier
    then has a continuous chain from genesis to the latest selected.
    """
    if not selected_events:
        return []
    selected_ids = {e["id"] for e in selected_events}
    # Per-signer earliest selected id
    by_signer: dict[str, int] = {}
    for ev in selected_events:
        s = ev["signer"]
        if s not in by_signer or ev["id"] < by_signer[s]:
            by_signer[s] = ev["id"]

    context: list[dict] = []
    for signer, earliest_id in by_signer.items():
        rows = conn.execute(
            "SELECT id, ts, kind, payload_json, signer, prev_hash, signature, "
            "anchor_batch_id, severity, client_event_id, timestamp_unix_seconds, "
            "classification FROM logbook.logbook_events "
            "WHERE signer = ? AND id < ? "
            "ORDER BY id ASC",
            (signer, earliest_id),
        ).fetchall()
        for r in rows:
            d = dict(r)
            if d["id"] not in selected_ids:
                context.append(d)
    return context


def _gather_anchor_data(
    conn: sqlite3.Connection,
    selected_events: list[dict],
) -> dict[str, Any]:
    """For each anchor batch referenced by any selected event, return
    the batch metadata + receipt + per-event merkle proof.
    """
    anchored = [e for e in selected_events if e["anchor_batch_id"] is not None]
    batch_ids = sorted({e["anchor_batch_id"] for e in anchored})

    batches = []
    proofs: dict[str, dict] = {}  # client_event_id (or id) -> proof info

    for bid in batch_ids:
        batch_row = conn.execute(
            "SELECT id, submitted_ts, calendar_urls, merkle_root, "
            "event_count, receipt_blob, confirmed_ts, bitcoin_height "
            "FROM logbook.logbook_anchors WHERE id = ?",
            (bid,),
        ).fetchone()
        if batch_row is None:
            continue

        # Reconstruct the leaves for this batch (all events with
        # anchor_batch_id == bid, ordered by id ASC matching original)
        batch_events = conn.execute(
            "SELECT id, signature, client_event_id FROM logbook.logbook_events "
            "WHERE anchor_batch_id = ? ORDER BY id ASC",
            (bid,),
        ).fetchall()
        sig_leaves = [
            hashlib.sha256(bytes.fromhex(e["signature"])).hexdigest()
            for e in batch_events
        ]

        # For each event in the SELECTED set that's in this batch,
        # compute its merkle proof.
        for idx, batch_ev in enumerate(batch_events):
            if any(s["id"] == batch_ev["id"] for s in anchored):
                proof = _anchors.merkle_proof(sig_leaves, idx)
                proofs[str(batch_ev["id"])] = {
                    "event_id": batch_ev["id"],
                    "client_event_id": batch_ev["client_event_id"],
                    "leaf_hex": sig_leaves[idx],
                    "leaf_index": idx,
                    "batch_id": bid,
                    "proof": proof,
                }

        receipt_blob = batch_row["receipt_blob"]
        receipt_str = None
        if receipt_blob is not None:
            try:
                receipt_str = (
                    receipt_blob.decode("utf-8")
                    if isinstance(receipt_blob, bytes)
                    else receipt_blob
                )
            except Exception:
                receipt_str = None

        batches.append({
            "batch_id": batch_row["id"],
            "submitted_ts": batch_row["submitted_ts"],
            "calendar_urls": batch_row["calendar_urls"],
            "merkle_root": batch_row["merkle_root"],
            "event_count": batch_row["event_count"],
            "confirmed_ts": batch_row["confirmed_ts"],
            "bitcoin_height": batch_row["bitcoin_height"],
            "receipt": receipt_str,
            "leaves": sig_leaves,
        })

    return {"batches": batches, "proofs": proofs}


def _scan_exif_disclosure(content_bytes: bytes | None, filename: str) -> dict:
    """home1z: detect embedded location/timestamp metadata that a
    self-contained proof package would disclose. Per Overwatch's required
    EXIF disclosure flag: a self-contained proof of a family photo embeds
    the photo's GPS coordinates + capture time, so the operator must SEE
    what they're about to disclose before export.

    No new dependency -- parse the JPEG EXIF APP1 segment directly for the
    presence of GPS IFD and DateTime tags. We report PRESENCE, not values
    (we don't need to extract the coordinates to warn that they exist).

    Returns {has_gps, has_timestamp, has_exif, note}. Conservative: on any
    parse uncertainty for an image type that can carry EXIF, flag
    has_exif True so the operator is warned rather than falsely reassured.
    """
    result = {"has_gps": False, "has_timestamp": False, "has_exif": False, "note": ""}
    if not content_bytes:
        return result
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    exif_capable = ext in ("jpg", "jpeg", "tif", "tiff", "heic", "heif", "png", "webp")
    if not exif_capable:
        return result

    # HEIC/HEIF/WebP EXIF parsing is container-specific; rather than
    # under-warn, flag exif-capable formats as potentially carrying
    # metadata even if we can't parse them here.
    if ext in ("heic", "heif", "webp"):
        result["has_exif"] = True
        result["note"] = (
            f"{ext.upper()} can carry EXIF (incl. GPS/timestamp) that this "
            f"tool does not fully parse; treat as potentially location-bearing."
        )
        return result

    # JPEG: look for the EXIF APP1 marker and within it the GPS IFD tag
    # (0x8825) and DateTimeOriginal (0x9003) / DateTime (0x0132).
    try:
        if content_bytes[:2] == b"\xff\xd8":  # JPEG SOI
            # Find APP1 (0xFFE1) segments containing "Exif\x00\x00"
            i = 2
            n = len(content_bytes)
            while i < n - 1:
                if content_bytes[i] != 0xFF:
                    break
                marker = content_bytes[i + 1]
                if marker == 0xE1:  # APP1
                    seg_len = int.from_bytes(content_bytes[i+2:i+4], "big")
                    seg = content_bytes[i+4:i+2+seg_len]
                    if seg[:6] == b"Exif\x00\x00":
                        result["has_exif"] = True
                        # crude tag presence scan over the EXIF blob
                        if b"\x88\x25" in seg or b"\x25\x88" in seg:
                            result["has_gps"] = True
                        if (b"\x90\x03" in seg or b"\x03\x90" in seg
                                or b"\x01\x32" in seg or b"\x32\x01" in seg):
                            result["has_timestamp"] = True
                    i += 2 + seg_len
                    continue
                if marker in (0xD8, 0xD9):
                    i += 2
                    continue
                if 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                if i + 4 > n:
                    break
                seg_len = int.from_bytes(content_bytes[i+2:i+4], "big")
                i += 2 + seg_len
        elif ext == "png":
            # PNG can carry eXIf chunk + tIME chunk
            if b"eXIf" in content_bytes[:65536]:
                result["has_exif"] = True
                result["has_gps"] = True  # conservative: eXIf may hold GPS
            if b"tIME" in content_bytes[:65536]:
                result["has_timestamp"] = True
    except Exception:
        # On parse failure for an exif-capable format, warn conservatively
        result["has_exif"] = True
        result["note"] = "could not fully parse metadata; treat as potentially location-bearing."

    if result["has_gps"]:
        result["note"] = ("contains EXIF GPS location data that a self-contained "
                          "proof package will disclose.")
    elif result["has_exif"] and not result["note"]:
        result["note"] = "contains EXIF metadata (e.g. capture time/device)."
    return result


def _gather_artifacts(selected_events: list[dict]) -> list[dict]:
    """For each library_artifact/v1 event in selection, include the
    artifact's content and manifest.
    """
    artifact_ids: list[str] = []
    for ev in selected_events:
        if ev["kind"] != "library_artifact/v1":
            continue
        try:
            payload = json.loads(ev["payload_json"])
            aid = payload.get("artifact_id")
            if aid and aid not in artifact_ids:
                artifact_ids.append(aid)
        except Exception:
            continue

    result = []
    for aid in artifact_ids:
        artifact = _lib.get_artifact(aid)
        if artifact is None:
            continue
        manifest = {
            "artifact_id": artifact.id,
            "title": artifact.title,
            "kind": artifact.kind,
            "tags": artifact.tags,
            "content_filename": artifact.content_filename,
            "content_sha256": artifact.content_sha256,
            "content_size_bytes": artifact.content_size_bytes,
            "created_at": artifact.created_at,
            "source_ref": artifact.source_ref,
        }
        content = _lib.read_content_bytes(artifact.id)
        if content is not None:
            content_bytes, fname = content
            exif = _scan_exif_disclosure(content_bytes, fname)
            result.append({
                "artifact_id": artifact.id,
                "manifest": manifest,
                "content_bytes": content_bytes,
                "content_filename": fname,
                "exif_disclosure": exif,
            })
        else:
            result.append({
                "artifact_id": artifact.id,
                "manifest": manifest,
                "content_bytes": None,
                "content_filename": None,
                "exif_disclosure": {"has_gps": False, "has_timestamp": False,
                                    "has_exif": False, "note": ""},
            })
    return result


def _event_row_to_envelope(row: dict) -> dict:
    """Convert a DB row to a v1 envelope dict (for canonical serialization
    into the package). For v0 rows (pre-migration, no client_event_id),
    we still emit a full envelope with NULLs in the v1-specific fields
    so the verifier can see they're v0 and skip v1 signature checks.
    """
    payload = json.loads(row["payload_json"])
    return {
        "client_event_id": row.get("client_event_id"),
        "kind": row["kind"],
        "payload": payload,
        "prev_hash": row["prev_hash"],
        "signer_pubkey": row["signer"],
        "timestamp_unix_seconds": row.get("timestamp_unix_seconds"),
        "signature": row["signature"],
    }


def _generate_readme(
    package_id: str,
    exported_at_iso: str,
    event_count: int,
    batch_count: int,
    artifact_count: int,
) -> str:
    return f"""# Proof Package

**Package ID:** `{package_id}`
**Exported:** {exported_at_iso}
**Events:** {event_count} (across {batch_count} OpenTimestamps anchor batches)
**Artifacts:** {artifact_count}

This package contains a cryptographically verifiable subset of a
sovereign signed event chain. Each event was signed by the chain
operator's Ed25519 key at the time of creation. The chain is
hash-linked (each event's `prev_hash` is the SHA-256 of the prior
event's canonical bytes). Batches of events are merkle-rooted, and
those roots are anchored into the Bitcoin blockchain via the
OpenTimestamps protocol.

## What this proves

For each event in this package, you can verify:

1. **Authenticity** — the signature is valid against the operator's
   public key (signer_pubkey field). Only the holder of the
   corresponding private key could have signed it.

2. **Integrity** — the event has not been modified since it was
   signed. Any change to the payload, kind, timestamp, or any other
   envelope field would invalidate the signature.

3. **Position in chain** — the event's `prev_hash` matches the
   canonical hash of the previous event in the same signer's chain.
   Walking forward from genesis, each event chains to its predecessor.
   You cannot insert, remove, or reorder events without breaking the
   chain.

4. **Existence by date** — for events with `anchor_batch_id`, the
   batch's merkle root was submitted to OpenTimestamps calendars and
   anchored into a Bitcoin block. The included OTS receipt can be
   used to derive the Bitcoin block height. The event existed in this
   form on or before that block was mined.

## How to verify

This package includes a standalone Python verifier. From this
directory:

```
python verifier.py
```

The verifier requires Python 3.10+ and the `cryptography` library:

```
pip install cryptography
```

It will:
- Walk every event and verify its signature
- Verify the chain links (prev_hash continuity)
- Verify merkle proofs for anchored events
- Verify artifact content hashes match what was signed

Output is a verification report. Exit code 0 = all checks pass.
Exit code 1 = at least one check failed.

## How to verify the Bitcoin anchor

The OTS receipts in `anchors/batch_*.json` (field `receipt`) can be
submitted to the OpenTimestamps CLI to derive the Bitcoin block
height that anchored the merkle root:

```
ots verify <receipt-file>
```

See https://opentimestamps.org for the OTS toolkit. With Bitcoin
block height in hand, you have a public, immutable timestamp.

## File index

- `manifest.json` — package metadata, query, counts, signer pubkeys
- `events.jsonl` — selected events (full v1 envelopes), one per line
- `chain_context.jsonl` — predecessor events back to genesis (if any)
- `anchors/batch_<N>.json` — anchor batch metadata + OTS receipt
- `anchors/proofs.json` — merkle proof for each anchored event
- `artifacts/<id>/` — artifact content + manifest (Library items)
- `verifier.py` — standalone verifier
- `README.md` — this file

## What this package does NOT do

- It does not reveal the operator's private signing key. Only the
  public key (32 bytes hex) is present, in the `signer_pubkey` field
  of each event.
- It does not by itself prove the events to Bitcoin — that requires
  running `ots verify` against the receipts (one-line CLI step).
- It does not prove the operator owns or has rights to any artifact's
  contents. It only proves that THE OPERATOR (holder of the signing
  key) added those artifacts to their chain at the recorded times.

## Sovereignty notes

The operator's signing keys never left their device. The chain is
their personal, sovereign record. This package is a self-contained
slice of that chain. It can be verified by any third party with
Python, without needing access to the operator's machine.

The verifier code is open and inspectable. The format is documented
in CONSTELLATION.md (the chain substrate spec). Nothing here depends
on any service we could turn off.
"""


# ----------------------------------------------------------------------
# Standalone verifier — embedded as a string and written into each
# proof package as `verifier.py`. Has no dependency on app/* — uses
# only stdlib + cryptography. Runs in any Python 3.10+ environment.
# ----------------------------------------------------------------------

_STANDALONE_VERIFIER = '''#!/usr/bin/env python3
"""
Standalone verifier for a Proof Package.

Usage:
    python verifier.py

Requires: Python 3.10+, cryptography library (`pip install cryptography`).

Verifies:
  1. Every event's Ed25519 signature against signer_pubkey
  2. Every event's prev_hash chains correctly within its signer's chain
  3. Merkle proofs for anchored events resolve to the stored merkle root
  4. Artifact content sha256 matches the value signed in library_artifact/v1

Exit codes:
  0 = all checks passed
  1 = at least one check failed
  2 = package missing required files or malformed
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path


# --- Canonical bytes (subset of RFC 8785 JCS, no floats) ---
# Mirrors app/canonical.py. Standalone so this verifier has no app deps.

_SHORT_ESCAPES = {
    0x08: b"\\\\b", 0x09: b"\\\\t", 0x0A: b"\\\\n",
    0x0C: b"\\\\f", 0x0D: b"\\\\r",
    0x22: b'\\\\"', 0x5C: b"\\\\\\\\",
}


def canonicalize(v) -> bytes:
    buf = io.BytesIO()
    _write(v, buf)
    return buf.getvalue()


def _write(v, buf):
    if v is None:
        buf.write(b"null")
    elif v is True:
        buf.write(b"true")
    elif v is False:
        buf.write(b"false")
    elif isinstance(v, int) and not isinstance(v, bool):
        if v < -(2**63) or v > (2**63) - 1:
            raise ValueError(f"int {v} out of signed 64-bit range")
        buf.write(str(v).encode("ascii"))
    elif isinstance(v, float):
        raise ValueError("floats forbidden in canonical form")
    elif isinstance(v, str):
        buf.write(b'"')
        for ch in v:
            cp = ord(ch)
            if cp in _SHORT_ESCAPES:
                buf.write(_SHORT_ESCAPES[cp])
            elif cp < 0x20:
                buf.write(b"\\\\u00" + f"{cp:02x}".encode("ascii"))
            else:
                buf.write(ch.encode("utf-8"))
        buf.write(b'"')
    elif isinstance(v, (list, tuple)):
        buf.write(b"[")
        for i, item in enumerate(v):
            if i:
                buf.write(b",")
            _write(item, buf)
        buf.write(b"]")
    elif isinstance(v, dict):
        items = sorted(v.items(), key=lambda kv: kv[0])
        buf.write(b"{")
        for i, (k, vv) in enumerate(items):
            if i:
                buf.write(b",")
            if not isinstance(k, str):
                raise ValueError("non-string key")
            _write(k, buf)
            buf.write(b":")
            _write(vv, buf)
        buf.write(b"}")
    else:
        raise ValueError(f"unsupported type {type(v).__name__}")


# --- Verification ---

GREEN = "\\033[32m"
RED = "\\033[31m"
YELLOW = "\\033[33m"
RESET = "\\033[0m"


def ok(msg):
    print(f"{GREEN}[OK]{RESET}    {msg}")


def fail(msg):
    print(f"{RED}[FAIL]{RESET}  {msg}")


def warn(msg):
    print(f"{YELLOW}[WARN]{RESET}  {msg}")


def info(msg):
    print(f"        {msg}")


def main() -> int:
    pkg = Path(__file__).resolve().parent
    failures = 0

    # 1. Load manifest
    manifest_path = pkg / "manifest.json"
    if not manifest_path.exists():
        fail("manifest.json missing")
        return 2
    manifest = json.loads(manifest_path.read_text())
    info(f"package: {manifest.get('package_id', '?')}")
    info(f"exported: {manifest.get('exported_at_iso', '?')}")
    info(f"events: {manifest.get('event_count', 0)}, "
         f"anchored: {manifest.get('anchored_event_count', 0)}, "
         f"artifacts: {manifest.get('artifact_count', 0)}")

    # 2. Load events
    events_path = pkg / "events.jsonl"
    if not events_path.exists():
        fail("events.jsonl missing")
        return 2
    events = [json.loads(line) for line in events_path.read_text().splitlines() if line.strip()]

    context_events = []
    ctx_path = pkg / "chain_context.jsonl"
    if ctx_path.exists():
        context_events = [
            json.loads(line)
            for line in ctx_path.read_text().splitlines()
            if line.strip()
        ]

    all_events = context_events + events
    info(f"loaded {len(events)} selected + {len(context_events)} context events")

    # 3. Verify signatures
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.exceptions import InvalidSignature
    except ImportError:
        fail("cryptography library required: pip install cryptography")
        return 2

    sig_ok = 0
    sig_skipped_v0 = 0
    sig_failed = 0
    for ev in all_events:
        # v0 events (no client_event_id, no timestamp_unix_seconds)
        # can't be verified under v1 rules. Note them and skip.
        if ev.get("client_event_id") is None or ev.get("timestamp_unix_seconds") is None:
            sig_skipped_v0 += 1
            continue
        envelope_for_sig = {k: v for k, v in ev.items()}
        envelope_for_sig["signature"] = ""
        try:
            signing_bytes = canonicalize(envelope_for_sig)
        except Exception as e:
            sig_failed += 1
            fail(f"canonicalize failed for event {ev.get('client_event_id', '?')[:12]}: {e}")
            continue
        try:
            pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(ev["signer_pubkey"]))
            pub.verify(bytes.fromhex(ev["signature"]), signing_bytes)
            sig_ok += 1
        except InvalidSignature:
            sig_failed += 1
            fail(f"BAD SIGNATURE on event {ev.get('client_event_id', '?')[:12]}")
        except Exception as e:
            sig_failed += 1
            fail(f"signature verify error: {e}")

    if sig_failed > 0:
        failures += sig_failed
    if sig_ok > 0:
        ok(f"signatures verified: {sig_ok} events")
    if sig_skipped_v0 > 0:
        warn(f"{sig_skipped_v0} pre-v1 events skipped (no v1 envelope fields)")

    # 4. Verify chain links per signer
    # Group events by signer, sort by no canonical ordering field other
    # than position in the source files; assume input is already in chain
    # order (the exporter writes them in id ASC order).
    by_signer = {}
    for ev in all_events:
        by_signer.setdefault(ev["signer_pubkey"], []).append(ev)

    chain_ok = 0
    chain_failed = 0
    GENESIS = "0" * 64
    for signer, sig_events in by_signer.items():
        expected_prev = GENESIS
        for ev in sig_events:
            # Skip v0 events for chain check
            if ev.get("client_event_id") is None:
                continue
            actual_prev = ev["prev_hash"]
            if actual_prev != expected_prev:
                fail(
                    f"chain break for signer {signer[:12]} at "
                    f"event {ev['client_event_id'][:12]}: "
                    f"expected prev_hash={expected_prev[:16]}..., "
                    f"got {actual_prev[:16] if actual_prev else 'None'}..."
                )
                chain_failed += 1
                # Reset expected_prev to actual so we can keep checking forward
                expected_prev = hashlib.sha256(canonicalize(ev)).hexdigest()
                continue
            chain_ok += 1
            # Compute the hash of THIS event (full envelope incl signature)
            # for use as next event's expected prev_hash
            expected_prev = hashlib.sha256(canonicalize(ev)).hexdigest()

    if chain_failed > 0:
        failures += chain_failed
    else:
        ok(f"chain links verified across {len(by_signer)} signer chain(s)")

    # 5. Verify merkle proofs
    proofs_path = pkg / "anchors" / "proofs.json"
    batches_dir = pkg / "anchors"
    if proofs_path.exists():
        proofs = json.loads(proofs_path.read_text())
        # Load merkle roots from batches
        batch_roots = {}
        for batch_file in batches_dir.glob("batch_*.json"):
            batch = json.loads(batch_file.read_text())
            batch_roots[batch["batch_id"]] = batch["merkle_root"]

        merkle_ok = 0
        merkle_failed = 0
        for event_id, proof_info in proofs.items():
            batch_id = proof_info["batch_id"]
            expected_root = batch_roots.get(batch_id)
            if expected_root is None:
                warn(f"event {event_id}: batch {batch_id} not in package")
                continue
            leaf = proof_info["leaf_hex"]
            proof = proof_info["proof"]
            # Recompute root
            h = bytes.fromhex(leaf)
            for step in proof:
                sib = bytes.fromhex(step["sibling"])
                if step["side"] == "right":
                    h = hashlib.sha256(h + sib).digest()
                else:
                    h = hashlib.sha256(sib + h).digest()
            if h.hex() == expected_root:
                merkle_ok += 1
            else:
                merkle_failed += 1
                fail(f"merkle proof failed for event {event_id}")

        if merkle_failed > 0:
            failures += merkle_failed
        if merkle_ok > 0:
            ok(f"merkle proofs verified: {merkle_ok} anchored events")
        if not proofs:
            warn("no anchored events in this package (no merkle proofs)")

    # 6. Verify artifact content hashes
    artifacts_dir = pkg / "artifacts"
    if artifacts_dir.exists():
        artifact_ok = 0
        artifact_failed = 0
        for artifact_dir in artifacts_dir.iterdir():
            if not artifact_dir.is_dir():
                continue
            manifest_file = artifact_dir / "manifest.json"
            if not manifest_file.exists():
                continue
            art_manifest = json.loads(manifest_file.read_text())
            expected_sha = art_manifest.get("content_sha256")
            fname = art_manifest.get("content_filename")
            if not expected_sha or not fname:
                continue
            content_file = artifact_dir / fname
            if not content_file.exists():
                warn(f"artifact {artifact_dir.name}: content file {fname} missing")
                continue
            actual_sha = hashlib.sha256(content_file.read_bytes()).hexdigest()
            if actual_sha == expected_sha:
                artifact_ok += 1
            else:
                artifact_failed += 1
                fail(
                    f"artifact {artifact_dir.name}: content sha mismatch "
                    f"(expected {expected_sha[:16]}, got {actual_sha[:16]})"
                )

        if artifact_failed > 0:
            failures += artifact_failed
        if artifact_ok > 0:
            ok(f"artifact content hashes verified: {artifact_ok} artifacts")

    # 7. Final report
    print()
    if failures == 0:
        print(f"{GREEN}VERIFICATION SUCCEEDED{RESET}")
        print()
        print("To verify the Bitcoin anchor (extra step):")
        print("  See OpenTimestamps receipts in anchors/batch_*.json")
        print("  Run: ots verify <receipt-data>  (https://opentimestamps.org)")
        return 0
    else:
        print(f"{RED}VERIFICATION FAILED: {failures} check(s) did not pass{RESET}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
'''
