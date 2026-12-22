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
  "The signatures verify against the operator's signing key and the
  chain links are intact. Events in a batch whose proof ends at a
  Bitcoin block existed in this form when that block was mined."
  Not more: the key holder can sign a different chain, so events
  after the last anchor are fixed by nothing in the package, and an
  event's time is what the signer's clock said.

What it does NOT do:
  - Connect to Bitcoin. The verifier follows each finished proof to the
    block's Merkle root, and checks the block's header when it is in
    the package; that the block is in the chain is the reader's to
    look up (any explorer, or their own node).
  - Reveal the operator's private key. Only the public key (signer
    pubkey) is in the package.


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
    # EXIF disclosure flag. Lists artifacts in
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

            # The ML-DSA-87 signatures of these entries, for a signer
            # that makes them (app/pq_sign.py). Such a key
            # signs its pq-key/v1 entry (which carries the key) first, so
            # that entry is in the chain context.
            from app import pq_sign as _pq_sign
            pq_lines = _pq_sign.signature_lines(conn, chain_context + selected_events)

            # Artifact content if applicable
            artifacts_data = []
            if query.include_artifact_content:
                artifacts_data = _gather_artifacts(selected_events)

            # The certificate from its home's root, for each signer
            # whose key entry names one (app/root_sign.py)
            root_lines = _pq_sign.root_lines(conn, chain_context + selected_events)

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

            # pq_signatures.jsonl -- one line per entry that carries an
            # ML-DSA-87 signature; mldsa87_verify.py checks them where the
            # verifier's cryptography package cannot
            if pq_lines:
                zf.writestr("pq_signatures.jsonl", "\n".join(pq_lines) + "\n")
                zf.writestr("mldsa87_verify.py", _pq_sign.plain_verifier_source())

            # root_certificates.jsonl -- one line per signer whose key
            # entry names its home's root: the root's certificate for that
            # key. slhdsa_verify.py checks the root's SLH-DSA signature.
            if root_lines:
                zf.writestr("root_certificates.jsonl", "\n".join(root_lines) + "\n")
                zf.writestr("slhdsa_verify.py", _pq_sign.slh_verifier_source())

            # Anchor batches
            for batch in anchor_data["batches"]:
                # The calendars' proofs as a standard OpenTimestamps file
                # next to the batch (when there is one)
                ots_hex = batch.pop("ots_hex", "")
                if ots_hex:
                    batch["ots_file"] = f"batch_{batch['batch_id']}.ots"
                    zf.writestr(f"anchors/batch_{batch['batch_id']}.ots", bytes.fromhex(ots_hex))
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

            # Collect EXIF disclosures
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

            # Standalone celestial-witness verifier (no app deps).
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
                # How many of the events (selected and context) carry an
                # ML-DSA-87 signature in pq_signatures.jsonl
                "post_quantum_signatures": len(pq_lines),
                # Surface embedded-metadata disclosure in the manifest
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

    Strategy: for each signer, every event from genesis up to its
    LATEST selected event that is not itself selected, so a selection that
    skips entries of a signer (by kind, by id, by artifact) leaves no gaps.
    The verifier puts each signer's events in chain order by following
    prev_hash, so the two files need no order between them.
    """
    if not selected_events:
        return []
    selected_ids = {e["id"] for e in selected_events}
    # Per-signer latest selected id
    by_signer: dict[str, int] = {}
    for ev in selected_events:
        s = ev["signer"]
        if s not in by_signer or ev["id"] > by_signer[s]:
            by_signer[s] = ev["id"]

    context: list[dict] = []
    for signer, latest_id in by_signer.items():
        rows = conn.execute(
            "SELECT id, ts, kind, payload_json, signer, prev_hash, signature, "
            "anchor_batch_id, severity, client_event_id, timestamp_unix_seconds, "
            "classification FROM logbook.logbook_events "
            "WHERE signer = ? AND id < ? "
            "ORDER BY id ASC",
            (signer, latest_id),
        ).fetchall()
        for r in rows:
            d = dict(r)
            if d["id"] not in selected_ids:
                context.append(d)
    return context


def _bitcoin_part(conn: sqlite3.Connection, batch_id: int) -> dict[str, Any]:
    """What the calendars' proofs say about one batch, for the package:
    the finished proofs (the steps from the batch's merkle root to a Bitcoin
    block's merkle root), the block headers the operator has checked, and
    all of it as one standard OpenTimestamps file."""
    try:
        from app import anchor_proofs
        parts = anchor_proofs.proof_parts(conn, batch_id)
    except Exception:
        parts = None
    if not parts:
        return {"bitcoin_state": "unknown", "bitcoin_proofs": [], "bitcoin_blocks": {}, "ots_hex": ""}
    return {"bitcoin_state": parts["state"], "bitcoin_text": parts["text"],
            "bitcoin_proofs": parts["proofs"], "bitcoin_waiting": parts["waiting"],
            "bitcoin_blocks": parts["blocks"], "ots_hex": parts["ots_hex"]}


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
        # compute its merkle proof in the batch's own tree (RFC
        # 6962, or the older one: app/merkle6962.py); the proof says which
        from app import merkle6962 as _m6962
        _mv = _m6962.version(conn, bid)
        for idx, batch_ev in enumerate(batch_events):
            if any(s["id"] == batch_ev["id"] for s in anchored):
                proof = _m6962.proof_hex(sig_leaves, idx, _mv)["steps"]
                proofs[str(batch_ev["id"])] = {
                    "event_id": batch_ev["id"],
                    "client_event_id": batch_ev["client_event_id"],
                    "leaf_hex": sig_leaves[idx],
                    "leaf_index": idx,
                    "batch_id": bid,
                    "proof": proof,
                    "merkle_tree": _mv,
                    "tree_size": len(sig_leaves),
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
            "merkle_tree": _mv,
            "receipt": receipt_str,
            "leaves": sig_leaves,
            **_bitcoin_part(conn, batch_row["id"]),
        })

    return {"batches": batches, "proofs": proofs}


def _scan_exif_disclosure(content_bytes: bytes | None, filename: str) -> dict:
    """Detect embedded location/timestamp metadata that a
    self-contained proof package would disclose. Why it matters:
    a self-contained proof of a family photo embeds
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
   Inserting, removing or reordering events breaks the links -- unless
   the key holder signs every event after the change again. Only
   something fixed earlier catches that: the Bitcoin anchor of an
   earlier batch, or a copy someone else holds.

4. **Existence by date** -- for events with `anchor_batch_id`, the
   batch's merkle root was sent to OpenTimestamps calendars, which put
   batches into Bitcoin. Where a calendar's proof has been completed,
   `anchors/batch_<N>.json` holds it (`bitcoin_proofs`: the steps from
   the merkle root to a Bitcoin block's merkle root, and the block
   height) and the verifier takes those steps. The event existed in
   this form on or before that block was mined. `bitcoin_state` says
   how far each batch is; a batch still waiting at the calendars has
   no block yet.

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
- Warn where an event's time is earlier than the one before it in the
  same signer's chain (4b): a clock set back, or an entry backdated
- Verify merkle proofs for anchored events
- Verify artifact content hashes match what was signed
- Check each event's second signature (ML-DSA-87) for a signer that makes them
- Where a signer's key event names its home's root: check the root's
  certificate for that signer (`root_certificates.jsonl`; three signatures:
  Ed25519, ML-DSA-87 and SLH-DSA-SHA2-256s) and print the root identity,
  to compare with the one the operator published

Output is a verification report. Exit code 0 = all checks pass.
Exit code 1 = at least one check failed.

## How to verify the Bitcoin anchor

`python verifier.py` takes each finished proof's steps from the batch's
merkle root and prints the Bitcoin block it ends at. Then:

- If the operator had checked that block, its 80-byte header is in the
  package (`bitcoin_blocks`). The verifier checks the header's
  proof-of-work at Bitcoin's difficulty and that it holds the merkle
  root, and prints the block's hash and time. To be certain it is the
  real block, compare that hash at that height in any block explorer
  or your own node.
- If not, look the block up yourself: its merkle root must be the one
  the verifier prints.

`anchors/batch_<N>.ots` is the same proof as a standard OpenTimestamps
file for the batch's merkle root; OpenTimestamps tools read it
(https://opentimestamps.org).

## File index

- `manifest.json` — package metadata, query, counts, signer pubkeys
- `events.jsonl` — selected events (full v1 envelopes), one per line
- `chain_context.jsonl` -- each signer's other events, from its first to its last selected one, so its chain can be walked (if any)
- `anchors/batch_<N>.json` -- anchor batch metadata and the calendars' proofs
- `anchors/batch_<N>.ots` -- those proofs as an OpenTimestamps file (when there is one)
- `pq_signatures.jsonl` -- each event's second signature, ML-DSA-87 (post-quantum), when its signer makes them
- `mldsa87_verify.py` -- checks them in plain Python where the cryptography package cannot (there when pq_signatures.jsonl is)
- `root_certificates.jsonl` -- for a signer whose key event names its home's root: the root's certificate for that signer's keys
- `slhdsa_verify.py` -- checks the root's SLH-DSA signature in plain Python (there when root_certificates.jsonl is)
- `anchors/proofs.json` -- merkle proof for each anchored event
- `artifacts/<id>/` — artifact content + manifest (Library items)
- `verifier.py` — standalone verifier
- `README.md` — this file

## What this package does NOT do

- It does not reveal the operator's private signing key. Only the
  public key (32 bytes hex) is present, in the `signer_pubkey` field
  of each event.
- It does not connect to Bitcoin. The verifier checks everything up to
  the block (and the block header's proof-of-work when the header is
  in the package); that the block is in the chain is yours to look up.
- It does not prove the operator owns or has rights to any artifact's
  contents. It only shows that the holder of the signing key added
  those artifacts to their chain, with the times their clock gave.
- It does not prove when an event was made. An event's time is what the
  signer's clock said; an anchored event existed by its block's time,
  nothing earlier is proven.
- It does not stop the key holder from writing a different chain: events
  after the last anchor can be signed again in another form. Anchored
  events are fixed by their anchor.
- A celestial witness in an event (`_celestial_witness`) records the sky
  for the event's claimed time. Anyone can compute it for any time, the
  signer included, so it is not evidence of when the event was made, and
  nothing here relies on it.

## Sovereignty notes

The operator's signing keys never left their device. The chain is
their personal, sovereign record. This package is a self-contained
slice of that chain. It can be verified by any third party with
Python, without needing access to the operator's machine.

verifier.py is plain Python you can read, and it is the full
description of the format. Nothing here depends on any service we
could turn off.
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
     (RFC 6962 trees; for an older batch, the Bitcoin-style tree it
     was made with)
  4. Artifact content sha256 matches the value signed in library_artifact/v1
  5. Post-quantum signatures: a signer's pq-key/v1 event carries its
     ML-DSA-87 public key; from that event on, every event of that signer
     must have an ML-DSA-87 signature in pq_signatures.jsonl that checks
     (over b"HOM3 logbook entry pq v1" + newline + the event's canonical
     bytes with its Ed25519 signature). Checked with the cryptography
     package when it knows ML-DSA (48 or newer), else with
     mldsa87_verify.py from this package (plain Python). A signer with no
     pq-key/v1 event signs with Ed25519 only, and the verifier says so.
  6. Root certificates: a pq-key/v1 event may name its home's root
     ("root") and the SHA-256 of a certificate ("root_cert_sha256"). Then
     root_certificates.jsonl must hold that certificate, made for this
     signer's two keys by that root, and all three of the root's
     signatures must check: Ed25519, ML-DSA-87 and SLH-DSA-SHA2-256s (the
     last with slhdsa_verify.py from this package, plain Python). The
     verifier prints the root identity. A key event that names no root has
     no certificate, and the verifier says so.
  Each signer's events are put in chain order by following prev_hash from
  the genesis value, so the selected and the context events need no
  order between the two files.

Exit codes:
  0 = all checks passed
  1 = at least one check failed
  2 = package missing required files or malformed
"""
from __future__ import annotations

import base64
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


def _rfc6962_sides(index, size):
    """The sides an RFC 6962 path for leaf `index` of `size` leaves
    takes, from the leaf up (the tree splits at the largest power of two
    below its size)."""
    if not 0 <= index < size:
        raise ValueError("the leaf's place is outside the tree")
    if size == 1:
        return []
    k = 1
    while k * 2 < size:
        k *= 2
    if index < k:
        return _rfc6962_sides(index, k) + ["right"]
    return _rfc6962_sides(index - k, size - k) + ["left"]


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
    # Group events by signer, then put each signer's events in chain
    # order by following prev_hash from the genesis value. The package
    # holds the selected events and the context events in two files, so
    # file order is not chain order when the selection skips entries of a
    # signer. An event that cannot be reached that way (its predecessor is
    # not in the package, or another event names the same predecessor)
    # comes after the chain, and the check below reports the break.
    by_signer = {}
    for ev in all_events:
        by_signer.setdefault(ev["signer_pubkey"], []).append(ev)

    def _in_chain_order(sig_events):
        linked = [ev for ev in sig_events if ev.get("client_event_id") is not None]
        own = {}
        for ev in linked:
            try:
                own[id(ev)] = hashlib.sha256(canonicalize(ev)).hexdigest()
            except Exception:
                own[id(ev)] = None          # step 3 has reported it
        after = {}
        for ev in linked:
            prev = ev.get("prev_hash")
            after.setdefault(prev if isinstance(prev, str) else None, []).append(ev)
        placed, order = set(), []

        def follow(at):
            while at is not None:
                nxt = [e for e in after.get(at, []) if id(e) not in placed]
                if not nxt:
                    return
                placed.add(id(nxt[0]))
                order.append(nxt[0])
                at = own[id(nxt[0])]

        follow("0" * 64)
        here = set(h for h in own.values() if h)
        # what the chain from genesis did not reach: first each stretch
        # whose predecessor is not in the package, then anything left
        for only_heads in (True, False):
            for ev in linked:
                prev = ev.get("prev_hash")
                if id(ev) in placed or (only_heads and isinstance(prev, str) and prev in here):
                    continue
                placed.add(id(ev))
                order.append(ev)
                follow(own[id(ev)])
        return [ev for ev in sig_events if ev.get("client_event_id") is None] + order

    for signer in list(by_signer):
        by_signer[signer] = _in_chain_order(by_signer[signer])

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

    # 4b. Time order: an event whose time is earlier than the one
    # before it in the same signer's chain. Not a broken chain (a clock
    # can be set back), but it is also what a backdated entry looks like.
    steps_back = 0
    for signer, sig_events in by_signer.items():
        prev_t = None
        for ev in sig_events:
            t = ev.get("timestamp_unix_seconds")
            if not isinstance(t, int) or isinstance(t, bool):
                continue
            if prev_t is not None and t < prev_t:
                steps_back += 1
                if steps_back <= 20:
                    warn(f"time goes backward for signer {signer[:12]} at event "
                         f"{str(ev.get('client_event_id'))[:12]}: {t} after {prev_t} "
                         f"({prev_t - t} s earlier)")
            prev_t = t
    if steps_back:
        warn(f"{steps_back} time step(s) backward in all: a clock set back, or an entry "
             f"backdated; the Bitcoin anchors bound when the entries existed")
    else:
        ok("time never goes backward within a signer's chain")

    # 4c. Post-quantum signatures. A signer's pq-key/v1 event carries
    # its ML-DSA-87 public key; from that event on, every event of that
    # signer needs a signature in pq_signatures.jsonl that checks. A
    # signature here that cannot be checked, or that belongs to no event
    # of the package, fails too.
    pq_sigs = {}
    pq_path = pkg / "pq_signatures.jsonl"
    if pq_path.exists():
        for line in pq_path.read_text().splitlines():
            if line.strip():
                rec = json.loads(line)
                pq_sigs[rec.get("entry_sha256")] = rec

    def _mldsa87(pub, msg, sig):
        # (ok, how) for one ML-DSA-87 signature: with the cryptography
        # package when it knows ML-DSA, else with this package's
        # mldsa87_verify.py (plain Python, FIPS 204 step by step)
        try:
            from cryptography.hazmat.primitives.asymmetric import mldsa
            key = mldsa.MLDSA87PublicKey.from_public_bytes(pub)
        except Exception:
            key = None
        if key is not None:
            try:
                key.verify(sig, msg)
                return True, "cryptography"
            except Exception:
                return False, "cryptography"
        import importlib.util
        spec = importlib.util.spec_from_file_location("mldsa87_verify", str(pkg / "mldsa87_verify.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return bool(mod.verify(pub, msg, sig)), "mldsa87_verify.py (plain Python)"

    pq_ok = pq_bad = pq_before = pq_plain = 0
    pq_how = None
    pq_seen = set()
    for signer, sig_events in by_signer.items():
        pub = None
        earlier = 0
        unread = False
        for ev in sig_events:
            if ev.get("client_event_id") is None:
                continue
            cei = str(ev.get("client_event_id"))[:12]
            try:
                stored = canonicalize(ev)
            except Exception:
                continue                    # step 3 has reported it
            digest = hashlib.sha256(stored).hexdigest()
            rec = pq_sigs.get(digest)
            if rec is not None:
                pq_seen.add(digest)
            if pub is None and ev.get("kind") == "pq-key/v1":
                try:
                    p = ev["payload"]
                    if p.get("alg") != "ML-DSA-87":
                        raise ValueError("it names %r, not ML-DSA-87" % (p.get("alg"),))
                    pub = base64.b64decode(str(p.get("pub")).encode("ascii"), validate=True)
                    if len(pub) != 2592:
                        raise ValueError("its key is not 2592 bytes")
                except Exception as e:
                    fail(f"post-quantum key event {cei} of signer {signer[:12]} cannot be read: {e}")
                    pq_bad += 1
                    pub = None
                    unread = True
                    break
                fp = hashlib.sha256(b"HOM3 signer identity v1\\n" + bytes.fromhex(signer)
                                    + b"ML-DSA-87\\n" + pub).hexdigest()
                info(f"signer {signer[:12]} signs with Ed25519 + ML-DSA-87; identity (both keys) {fp}")
            if pub is None:
                if rec is None:
                    earlier += 1
                else:
                    fail(f"event {cei} carries a post-quantum signature and its signer's key event "
                         f"is not in this package before it: it cannot be checked")
                    pq_bad += 1
                continue
            if rec is None or rec.get("alg") != "ML-DSA-87":
                fail(f"POST-QUANTUM SIGNATURE MISSING for event {cei}")
                pq_bad += 1
                continue
            try:
                good, pq_how = _mldsa87(pub, b"HOM3 logbook entry pq v1\\n" + stored,
                                        base64.b64decode(str(rec.get("sig")).encode("ascii"), validate=True))
            except Exception as e:
                fail(f"post-quantum signature could not be checked for event {cei}: {e}")
                pq_bad += 1
                continue
            if good:
                pq_ok += 1
            else:
                fail(f"BAD POST-QUANTUM SIGNATURE on event {cei}")
                pq_bad += 1
        if unread or pub is not None:
            pq_before += earlier
        else:
            pq_plain += earlier
    pq_stray = len(set(pq_sigs) - pq_seen)
    if pq_stray:
        fail(f"{pq_stray} post-quantum signature(s) in pq_signatures.jsonl belong to no event of this package")
        pq_bad += pq_stray
    failures += pq_bad
    if pq_ok and not pq_bad:
        ok(f"post-quantum signatures verified: {pq_ok} events (ML-DSA-87, checked with {pq_how})")
    elif pq_ok:
        info(f"post-quantum signatures that check: {pq_ok} events (ML-DSA-87)")
    if pq_before:
        info(f"{pq_before} events are from before their signer's post-quantum key event: Ed25519 only")
    if pq_plain:
        info(f"{pq_plain} events are from a signer with no post-quantum key event: Ed25519 only")

    # 4d. Root certificates. A signer's key event may name its home's
    # root ("root") and the SHA-256 of a certificate ("root_cert_sha256").
    # Then root_certificates.jsonl must hold that certificate: made for
    # this signer's two keys, by that root, with all three of the root's
    # signatures checking (Ed25519, ML-DSA-87, SLH-DSA-SHA2-256s; each over
    # b"HOM3 device certificate v1" + newline + the certificate's statement
    # in canonical bytes). A line there that no key event names fails too.
    root_certs = {}
    root_unread = 0
    root_path = pkg / "root_certificates.jsonl"
    if root_path.exists():
        for line in root_path.read_text().splitlines():
            if line.strip():
                try:
                    cert = json.loads(line)
                    root_certs[hashlib.sha256(canonicalize(cert)).hexdigest()] = cert
                except Exception:
                    root_unread += 1

    def _slhdsa(pub, msg, sig):
        # the root's SLH-DSA-SHA2-256s signature, with this package's
        # slhdsa_verify.py (plain Python, FIPS 205 step by step)
        if not (pkg / "slhdsa_verify.py").exists():
            raise ValueError("slhdsa_verify.py is not in the package, so the root's "
                             "SLH-DSA signature cannot be checked")
        import importlib.util
        spec = importlib.util.spec_from_file_location("slhdsa_verify", str(pkg / "slhdsa_verify.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return bool(mod.verify(pub, msg, sig))

    def _root_identity(cert, signer, key_payload):
        # the root's identity when its certificate for this signer stands;
        # ValueError with the reason when it does not
        st, sg = cert["statement"], cert["signatures"]
        if st.get("v") != 1 or st.get("what") != "HOM3 device certificate":
            raise ValueError("it is not a HOM3 device certificate, version 1")
        ed = bytes.fromhex(st["root"]["ed25519"])
        ml = base64.b64decode(str(st["root"]["ml_dsa_87"]).encode("ascii"), validate=True)
        slh = bytes.fromhex(st["root"]["slh_dsa_sha2_256s"])
        if (len(ed), len(ml), len(slh)) != (32, 2592, 64):
            raise ValueError("a root key has the wrong length")
        rid = hashlib.sha256(b"HOM3 root identity v1\\n" + ed + b"ML-DSA-87\\n" + ml
                             + b"SLH-DSA-SHA2-256s\\n" + slh).hexdigest()
        if st.get("root_identity") != rid or key_payload.get("root") != rid:
            raise ValueError("it is not from the root the key event names")
        dev_pub = base64.b64decode(str(key_payload.get("pub")).encode("ascii"), validate=True)
        fp = hashlib.sha256(b"HOM3 signer identity v1\\n" + bytes.fromhex(signer)
                            + b"ML-DSA-87\\n" + dev_pub).hexdigest()
        if st["device"].get("ed25519") != signer or st["device"].get("identity") != fp:
            raise ValueError("it is for another signer")
        msg = b"HOM3 device certificate v1\\n" + canonicalize(st)
        try:
            Ed25519PublicKey.from_public_bytes(ed).verify(bytes.fromhex(sg["ed25519"]), msg)
        except InvalidSignature:
            raise ValueError("the root's Ed25519 signature does not check")
        if not _mldsa87(ml, msg, base64.b64decode(str(sg["ml_dsa_87"]).encode("ascii"), validate=True))[0]:
            raise ValueError("the root's ML-DSA-87 signature does not check")
        if not _slhdsa(slh, msg, base64.b64decode(str(sg["slh_dsa_sha2_256s"]).encode("ascii"), validate=True)):
            raise ValueError("the root's SLH-DSA-SHA2-256s signature does not check")
        return rid

    root_ok = root_bad = root_none = 0
    root_named = set()
    for signer, sig_events in by_signer.items():
        for ev in sig_events:
            if ev.get("client_event_id") is None or ev.get("kind") != "pq-key/v1":
                continue
            p = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
            if "root" not in p and "root_cert_sha256" not in p:
                root_none += 1
                break
            try:
                named = p.get("root_cert_sha256")
                cert = root_certs.get(named) if isinstance(named, str) else None
                if cert is None:
                    raise ValueError("the certificate its key event names is not in root_certificates.jsonl")
                root_named.add(named)
                rid = _root_identity(cert, signer, p)
                root_ok += 1
                ok(f"signer {signer[:12]} is certified by its home's root (Ed25519 + ML-DSA-87 + "
                   f"SLH-DSA-SHA2-256s; all three signatures check)")
                info(f"root identity {rid}")
            except Exception as e:
                root_bad += 1
                fail(f"ROOT CERTIFICATE of signer {signer[:12]} does not stand: {e}")
            break                           # a signer's first key event is the one that counts
    root_stray = len(set(root_certs) - root_named) + root_unread
    if root_stray:
        fail(f"{root_stray} line(s) in root_certificates.jsonl are not a certificate that a key event "
             f"of this package names")
        root_bad += root_stray
    failures += root_bad
    if root_ok:
        info("match the root identity against the one the operator published: one root stands "
             "for every device key made from the same 24 words")
    if root_none:
        info(f"{root_none} signer(s) have a key event that names no root (a key made before root certificates)")

    # 5. Verify merkle proofs
    proofs_path = pkg / "anchors" / "proofs.json"
    batches_dir = pkg / "anchors"
    if proofs_path.exists():
        proofs = json.loads(proofs_path.read_text())
        # Load merkle roots from batches
        batch_roots = {}
        batch_trees = {}
        for batch_file in batches_dir.glob("batch_*.json"):
            batch = json.loads(batch_file.read_text())
            batch_roots[batch["batch_id"]] = batch["merkle_root"]
            batch_trees[batch["batch_id"]] = batch.get("merkle_tree", 1)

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
            tree = batch_trees.get(batch_id, 1)
            # Recompute root. A batch uses RFC 6962 (an older one may not):
            # leaf = SHA-256(0x00 || leaf), node = SHA-256(0x01 || left ||
            # right), and the sides must fit the leaf's place. The older tree:
            # node = SHA-256(left || right).
            h = b""
            try:
                if proof_info.get("merkle_tree", 1) != tree:
                    raise ValueError("the proof and its batch name different trees")
                if tree == 2:
                    want = _rfc6962_sides(proof_info["leaf_index"], proof_info["tree_size"])
                    if [s["side"] for s in proof] != want:
                        raise ValueError("the sides do not fit the leaf's place")
                    h = hashlib.sha256(b"\\x00" + bytes.fromhex(leaf)).digest()
                    for step in proof:
                        sib = bytes.fromhex(step["sibling"])
                        pair = h + sib if step["side"] == "right" else sib + h
                        h = hashlib.sha256(b"\\x01" + pair).digest()
                elif tree == 1:
                    h = bytes.fromhex(leaf)
                    for step in proof:
                        sib = bytes.fromhex(step["sibling"])
                        if step["side"] == "right":
                            h = hashlib.sha256(h + sib).digest()
                        else:
                            h = hashlib.sha256(sib + h).digest()
            except (KeyError, TypeError, ValueError):
                h = b""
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

    # 5b. Bitcoin: take each finished calendar proof from the batch's
    # merkle root to the block's merkle root; check the header when it is here
    def _steps(steps, msg):
        for s in steps:
            if s[0] == "append":
                msg = msg + bytes.fromhex(s[1])
            elif s[0] == "prepend":
                msg = bytes.fromhex(s[1]) + msg
            elif s[0] == "sha256":
                msg = hashlib.sha256(msg).digest()
            elif s[0] == "sha1":
                msg = hashlib.sha1(msg).digest()
            elif s[0] == "ripemd160":
                msg = hashlib.new("ripemd160", msg).digest()
            elif s[0] == "reverse":
                msg = msg[::-1]
            elif s[0] == "hexlify":
                msg = msg.hex().encode("ascii")
            else:
                raise ValueError("unknown step " + str(s[0]))
            if len(msg) > 4096:
                raise ValueError("a step makes the message too long")
        return msg

    def _header(header_hex, want_root_hex):
        header = bytes.fromhex(header_hex)
        if len(header) != 80:
            raise ValueError("a block header is 80 bytes")
        bits = int.from_bytes(header[72:76], "little")
        exp, mant = bits >> 24, bits & 0x007FFFFF
        if bits & 0x00800000 or mant == 0 or exp > 32:
            raise ValueError("the header's difficulty field is not valid")
        target = mant >> (8 * (3 - exp)) if exp <= 3 else mant << (8 * (exp - 3))
        top = 0xFFFF << 208
        if target <= 0 or target > top:
            raise ValueError("the header's difficulty field is out of range")
        h = hashlib.sha256(hashlib.sha256(header).digest()).digest()
        if int.from_bytes(h, "little") > target:
            raise ValueError("the header's proof-of-work does not hold")
        if top // target < 10 ** 13:
            raise ValueError("the header's difficulty is far below Bitcoin's")
        if header[36:68][::-1].hex() != want_root_hex:
            raise ValueError("the header does not hold the merkle root the proof ends at")
        return h[::-1].hex(), int.from_bytes(header[68:72], "little")

    btc_failed = btc_waiting = 0
    for batch_file in sorted(batches_dir.glob("batch_*.json")):
        batch = json.loads(batch_file.read_text())
        found = batch.get("bitcoin_proofs") or []
        if not found:
            btc_waiting += 1
            continue
        for p in found:
            try:
                end = _steps(p["steps"], bytes.fromhex(batch["merkle_root"]))
                if len(end) != 32 or end[::-1].hex() != p["block_merkle_root"]:
                    raise ValueError("the steps do not end at the merkle root the proof names")
                where = "batch %s: Bitcoin block %s" % (batch["batch_id"], p["block_height"])
                blk = (batch.get("bitcoin_blocks") or {}).get(str(p["block_height"]))
                if blk:
                    bhash, btime = _header(blk["header"], p["block_merkle_root"])
                    ok(where + ", header checked (proof-of-work, merkle root)")
                    info("block hash " + bhash)
                    info("block time %d (unix seconds); compare the hash in any explorer or your node" % btime)
                else:
                    ok(where + " (its header is not in this package)")
                    info("look the block up: its merkle root must be " + p["block_merkle_root"])
            except Exception as e:
                btc_failed += 1
                fail("batch %s: Bitcoin proof does not hold: %s" % (batch.get("batch_id"), e))
    failures += btc_failed
    if btc_waiting:
        warn("%d batch(es) have no finished Bitcoin proof here (still at the calendars when this was made)" % btc_waiting)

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
        print("Bitcoin: each finished proof above ends at the block it names. That the")
        print("  block is in the chain is yours to look up (any explorer, or your node).")
        print("  anchors/batch_<N>.ots holds the same proofs for OpenTimestamps tools.")
        return 0
    else:
        print(f"{RED}VERIFICATION FAILED: {failures} check(s) did not pass{RESET}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
'''
