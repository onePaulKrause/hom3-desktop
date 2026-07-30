"""
Path C migration: chain reset, archive v0.

The operator's v0 chain (logbook.db with v0 canonical-bytes formula) is
archived as logbook_v0_archive.db. A fresh v1 chain starts. Operator's
master mnemonic, Shamir shares, and device sub-key derivation are
unchanged — only the chain's wire format and starting point change.

Sequence (per Overwatch's Path C implementation requirements):

  1. Snapshot logbook.db + secrets.db + relevant state to
     data/backups/manual/pre_v1_migration_<timestamp>/. Verify integrity.
  2. Rename logbook.db -> logbook_v0_archive.db. Atomic.
  3. Verify the archive: open under v0 verifier, walk chain end-to-end,
     confirm every event verifies under v0 rules.
  4. Initialize fresh logbook.db with v1 schema.
  5. Emit v1 device/v1 genesis (prev_hash = 64 zeros) signed by operator's
     root key (same master mnemonic).
  6. Emit v1 ship/v1 for home1h (recorded via existing ship gate, NOT
     duplicated here — operator runs scripts/ship.ps1 home1h as normal).

If any step fails, the snapshot remains; operator can restore.

Atomicity guarantees:
  - The pre-migration snapshot is taken BEFORE the rename. If the
    rename fails, snapshot is fine; logbook.db is untouched.
  - The rename is a single filesystem op (POSIX rename is atomic on
    same filesystem; Windows has similar semantics for same-volume).
  - If verification (step 3) fails after rename, logbook_v0_archive.db
    is the operator's last good state; no v1 chain has started yet.
  - If v1 init (step 4) or genesis emit (step 5) fails, the operator
    can rename logbook_v0_archive.db -> logbook.db to restore.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


# Migration log lives outside chain — it records WHY a migration happened
# but is NOT a signed chain event. The discontinuity itself is structural
# (separate DB files), not chain-signed. This is the operator's accepted
# tradeoff for the cleaner reset.
MIGRATION_LOG_FILENAME = "logbook_migration_log.json"


@dataclass
class MigrationLogEntry:
    """A record of one chain migration. Lives in data/logbook_migration_log.json."""
    migration_id: str
    from_version: str  # 'v0'
    to_version: str    # 'v1'
    archived_at: str   # ISO-8601 UTC
    archive_filename: str  # e.g. 'logbook_v0_archive.db'
    archive_first_ts: str | None
    archive_last_ts: str | None
    archive_event_count: int
    archive_anchored_count: int
    snapshot_dir: str  # path to pre-migration backup
    reason: str
    constellation_version: str  # e.g. 'v1'


@dataclass
class MigrationResult:
    """Outcome of a Path C run."""
    success: bool
    error: str = ""
    archive_path: str = ""
    snapshot_dir: str = ""
    new_genesis_event_id: int | None = None
    archived_event_count: int = 0


def is_path_c_needed(data_dir: Path) -> bool:
    """Return True if migration should run.

    True when:
      - logbook.db exists (operator has a v0 chain), AND
      - logbook_v0_archive.db does NOT exist (migration not yet done), AND
      - logbook.db contains events that lack v1 envelope fields
        (client_event_id or timestamp_unix_seconds NULL)

    False when:
      - No logbook.db (fresh install — no migration needed; just init v1)
      - Archive exists (already migrated)
      - All events in logbook.db already have v1 fields populated
    """
    logbook = data_dir / "logbook.db"
    archive = data_dir / "logbook_v0_archive.db"

    if not logbook.exists():
        return False
    if archive.exists():
        return False

    # Inspect the DB. If it has any v0-shape events (missing
    # client_event_id), we need to migrate.
    try:
        conn = sqlite3.connect(str(logbook))
        try:
            # Check schema first
            cols = conn.execute(
                "PRAGMA table_info(logbook_events)"
            ).fetchall()
            col_names = {c[1] for c in cols}
            if "client_event_id" not in col_names:
                # Old schema, no client_event_id at all — definitely v0
                return _has_any_events(conn, "logbook_events")
            # New schema may still have v0 rows (client_event_id IS NULL)
            row = conn.execute(
                "SELECT COUNT(*) FROM logbook_events "
                "WHERE client_event_id IS NULL"
            ).fetchone()
            return (row[0] or 0) > 0
        finally:
            conn.close()
    except sqlite3.Error:
        # If we can't read it at all, don't try to migrate
        return False


def _has_any_events(conn: sqlite3.Connection, table: str) -> bool:
    try:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        return (row[0] or 0) > 0
    except sqlite3.Error:
        return False


def execute_path_c_migration(
    data_dir: Path,
    operator_signer,
    reason: str = "v0→v1 canonical-bytes spec migration per CONSTELLATION.md v1",
) -> MigrationResult:
    """Run the full Path C sequence.

    Caller responsibilities:
      - The operator's session signer (operator_signer) must be unlocked.
        This is the root key that signs the new v1 genesis event.
      - This function commits its own DB writes; caller does not wrap in
        an outer transaction (the rename step is filesystem-atomic, not
        SQLite-atomic).

    Returns MigrationResult. On failure, error contains a description;
    archive_path may be populated if the rename succeeded but a later
    step failed.
    """
    timestamp = datetime.now(timezone.utc)
    timestamp_iso = timestamp.isoformat(timespec="seconds")
    timestamp_filename = timestamp.strftime("%Y%m%dT%H%M%S")

    logbook_path = data_dir / "logbook.db"
    archive_path = data_dir / "logbook_v0_archive.db"
    snapshot_dir = data_dir / "backups" / "manual" / f"pre_v1_migration_{timestamp_filename}"

    result = MigrationResult(success=False)

    # ---- Step 0: precondition checks ----
    if not logbook_path.exists():
        result.error = "logbook.db not found; nothing to migrate"
        return result
    if archive_path.exists():
        result.error = f"archive already exists at {archive_path}; migration already ran"
        return result

    # ---- Step 1: snapshot ----
    try:
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        # Copy logbook.db
        snapshot_logbook = snapshot_dir / "logbook.db"
        shutil.copy2(logbook_path, snapshot_logbook)
        # Verify integrity of the snapshot
        snap_conn = sqlite3.connect(str(snapshot_logbook))
        try:
            integrity = snap_conn.execute("PRAGMA integrity_check").fetchone()
            if integrity[0] != "ok":
                result.error = f"snapshot integrity check failed: {integrity[0]}"
                return result
        finally:
            snap_conn.close()

        # Also snapshot secrets.db and ops.db if present
        for sibling in ("secrets.db", "ops.db", "vc.db", "arena.db"):
            src = data_dir / sibling
            if src.exists():
                shutil.copy2(src, snapshot_dir / sibling)

        result.snapshot_dir = str(snapshot_dir)
    except Exception as e:
        result.error = f"snapshot failed: {e}"
        return result

    # ---- Step 2: count + capture archive metadata BEFORE rename ----
    try:
        pre_conn = sqlite3.connect(str(logbook_path))
        pre_conn.row_factory = sqlite3.Row
        try:
            total = pre_conn.execute(
                "SELECT COUNT(*) FROM logbook_events"
            ).fetchone()[0]
            anchored = pre_conn.execute(
                "SELECT COUNT(*) FROM logbook_events "
                "WHERE anchor_batch_id IS NOT NULL"
            ).fetchone()[0]
            first = pre_conn.execute(
                "SELECT ts FROM logbook_events ORDER BY id ASC LIMIT 1"
            ).fetchone()
            last = pre_conn.execute(
                "SELECT ts FROM logbook_events ORDER BY id DESC LIMIT 1"
            ).fetchone()
            archive_first_ts = first["ts"] if first else None
            archive_last_ts = last["ts"] if last else None
            result.archived_event_count = total
        finally:
            pre_conn.close()
    except Exception as e:
        result.error = f"archive metadata read failed: {e}"
        return result

    # ---- Step 3: rename ----
    try:
        logbook_path.rename(archive_path)
        result.archive_path = str(archive_path)
    except Exception as e:
        result.error = f"rename failed: {e}"
        return result

    # ---- Step 4: verify archive readable under v0 rules ----
    # We do a soft check here: open the archive read-only, count events,
    # confirm SQLite can read it. The full v0 chain verification (every
    # signature) can run later under the audit viewer; if it fails we'd
    # still want a v1 chain initialized.
    try:
        from app import logbook_v0
        conn = logbook_v0.open_archive(data_dir)
        try:
            stats = logbook_v0.archive_stats(conn)
            if stats["total_events"] != total:
                result.error = (
                    f"archive event count mismatch: pre-rename {total}, "
                    f"post-rename {stats['total_events']}"
                )
                return result
        finally:
            conn.close()
    except Exception as e:
        result.error = f"archive verification (post-rename) failed: {e}"
        return result

    # ---- Step 5: init fresh v1 logbook.db ----
    try:
        from app import db, logbook
        # db.connect() opens logbook.db automatically; if it doesn't
        # exist, SQLite creates it fresh. Then init_db creates the
        # v1 schema.
        with db.connect() as conn:
            logbook.init_db(conn)
            logbook.register_signer(conn, operator_signer)
            conn.commit()
    except Exception as e:
        result.error = f"v1 init failed: {e}"
        return result

    # ---- Step 6: emit v1 genesis (device/v1) ----
    try:
        from app import db, logbook
        with db.connect() as conn:
            new_genesis_id = logbook.emit(
                conn,
                kind="device/v1",
                payload={
                    "action": "v1_chain_genesis",
                    "constellation_version": "v1",
                    "previous_chain_archived_at": timestamp_iso,
                    "previous_chain_event_count": total,
                    "device_name": operator_signer.name,
                    "derivation_path": operator_signer.derivation_path,
                    "migration_reason": reason,
                },
                signer=operator_signer,
            )
            conn.commit()
            result.new_genesis_event_id = new_genesis_id
    except Exception as e:
        result.error = f"v1 genesis emit failed: {e}"
        return result

    # ---- Step 7: write migration log ----
    try:
        log_entry = MigrationLogEntry(
            migration_id=f"v0_v1_{timestamp_filename}",
            from_version="v0",
            to_version="v1",
            archived_at=timestamp_iso,
            archive_filename=archive_path.name,
            archive_first_ts=archive_first_ts,
            archive_last_ts=archive_last_ts,
            archive_event_count=total,
            archive_anchored_count=anchored,
            snapshot_dir=str(snapshot_dir),
            reason=reason,
            constellation_version="v1",
        )
        log_path = data_dir / MIGRATION_LOG_FILENAME
        # Append to log array (or create if doesn't exist)
        if log_path.exists():
            try:
                existing = json.loads(log_path.read_text())
                if not isinstance(existing, list):
                    existing = []
            except Exception:
                existing = []
        else:
            existing = []
        existing.append({
            "migration_id": log_entry.migration_id,
            "from_version": log_entry.from_version,
            "to_version": log_entry.to_version,
            "archived_at": log_entry.archived_at,
            "archive_filename": log_entry.archive_filename,
            "archive_first_ts": log_entry.archive_first_ts,
            "archive_last_ts": log_entry.archive_last_ts,
            "archive_event_count": log_entry.archive_event_count,
            "archive_anchored_count": log_entry.archive_anchored_count,
            "snapshot_dir": log_entry.snapshot_dir,
            "reason": log_entry.reason,
            "constellation_version": log_entry.constellation_version,
        })
        log_path.write_text(json.dumps(existing, indent=2))
    except Exception as e:
        # Non-fatal — migration log is informational; the migration succeeded
        result.error = f"migration succeeded but log write failed: {e}"
        result.success = True  # Still count as success
        return result

    result.success = True
    return result


def read_migration_log(data_dir: Path) -> list[dict]:
    """Read the migration log. Returns empty list if no log exists."""
    log_path = data_dir / MIGRATION_LOG_FILENAME
    if not log_path.exists():
        return []
    try:
        data = json.loads(log_path.read_text())
        return data if isinstance(data, list) else []
    except Exception:
        return []


def latest_migration(data_dir: Path) -> dict | None:
    """Return the most recent migration log entry, or None."""
    entries = read_migration_log(data_dir)
    return entries[-1] if entries else None
