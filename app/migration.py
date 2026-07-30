"""
home1f: explicit DB migration framework.

Sovereignty principle: schema migrations are operator-attested, not
automatic-on-connect. Auto-migration on connect is convenient but
dangerous — it runs against live data with no chance for the operator
to snapshot first, and a bug in the migration logic (like the source_ref
index ordering bug from home1e) can break the install on upgrade.

Design:
  - Each DB has a SCHEMA_VERSION constant in the module that owns it.
  - On connect, the app reads PRAGMA user_version from the DB.
  - If db_version == code_version → normal operation.
  - If db_version > code_version → refuse to open (fail loud; running
    older code against newer DB risks data corruption or silent loss).
  - If db_version < code_version → app opens read-only and surfaces a
    "migration required" banner. Writes are refused until operator runs
    scripts/migrate.ps1.
  - scripts/migrate.ps1 invokes app.migration.run_migrations() which
    snapshots first, then applies migrations in order, then bumps
    user_version. Idempotent and explicit.

Constellation alignment: First Mate is on the same pattern. PRAGMA
user_version is portable across SQLite versions and survives DB exports.
"""
from __future__ import annotations

import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable


@dataclass
class Migration:
    """A single migration step.

    name:   short identifier, e.g. "library_add_source_ref"
    from_v: current version this migration upgrades FROM
    to_v:   version this migration upgrades TO (typically from_v + 1)
    apply:  callable that takes a sqlite3.Connection and runs the SQL.
            Should be idempotent if possible (CREATE IF NOT EXISTS, etc.)
            The caller commits + bumps user_version after apply returns
            without error.
    """
    name: str
    from_v: int
    to_v: int
    apply: Callable[[sqlite3.Connection], None]


def get_db_version(conn: sqlite3.Connection) -> int:
    """Read PRAGMA user_version. New DBs return 0."""
    return conn.execute("PRAGMA user_version").fetchone()[0]


def set_db_version(conn: sqlite3.Connection, version: int) -> None:
    """Set PRAGMA user_version. Caller must commit."""
    # PRAGMA doesn't accept parameter binding, but version is int-typed
    # via dataclass so this is safe.
    conn.execute(f"PRAGMA user_version = {int(version)}")


def check_version(
    conn: sqlite3.Connection,
    expected_version: int,
    db_name: str,
) -> str:
    """Compare DB user_version to code's expected version.

    Returns:
      "ok"     — versions match, normal operation
      "older"  — DB is older than code, migration required
      "newer"  — DB is newer than code, refuse to open

    Caller decides what to do based on the return value. For "older",
    callers typically log a banner and gate writes. For "newer", callers
    raise to abort startup loudly.
    """
    db_v = get_db_version(conn)
    if db_v == expected_version:
        return "ok"
    if db_v == 0 and expected_version > 0:
        # Fresh DB — let it be initialized at expected version on first init.
        # The init path will set user_version directly.
        return "ok"
    if db_v < expected_version:
        return "older"
    return "newer"


def snapshot_db(db_path: Path, label: str) -> Path:
    """Make a timestamped backup copy of the DB file before migration.

    Returns the snapshot path. Safe to call when the DB file doesn't
    yet exist (returns the would-be path without copying).
    """
    if not db_path.exists():
        return db_path
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    snap_dir = db_path.parent / "backups" / "pre_migration"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_path = snap_dir / f"{db_path.stem}-{label}-{ts}{db_path.suffix}"
    shutil.copy2(db_path, snap_path)
    return snap_path


def run_migrations(
    conn: sqlite3.Connection,
    migrations: list[Migration],
    target_version: int,
    db_path: Path,
    db_name: str,
    snapshot: bool = True,
) -> list[str]:
    """Apply migrations in order from current version up to target_version.

    Each migration is wrapped in a transaction. If any migration fails,
    the transaction is rolled back and the function raises — leaving the
    DB at the last successfully-applied version, not corrupted.

    Returns a list of applied migration names. Empty list = no migrations
    were needed.

    snapshot=True (default) makes a pre-migration backup of the DB file
    before any migration runs.
    """
    current = get_db_version(conn)
    if current == target_version:
        return []
    if current > target_version:
        raise RuntimeError(
            f"{db_name}: DB version {current} is newer than code's "
            f"target {target_version}. Refusing to downgrade. "
            f"Operator must upgrade the code, not migrate the DB."
        )

    # Build the chain of migrations we need
    by_from = {m.from_v: m for m in migrations}
    chain: list[Migration] = []
    v = current
    while v < target_version:
        if v not in by_from:
            raise RuntimeError(
                f"{db_name}: no migration registered from version {v} "
                f"to next step. Cannot reach target {target_version}."
            )
        m = by_from[v]
        if m.to_v <= v:
            raise RuntimeError(
                f"{db_name}: migration {m.name} would not advance version"
            )
        chain.append(m)
        v = m.to_v

    if snapshot:
        snap = snapshot_db(db_path, f"v{current}-to-v{target_version}")
        print(f"  snapshot saved: {snap}")

    applied: list[str] = []
    for m in chain:
        print(f"  applying {m.name} (v{m.from_v} -> v{m.to_v})...")
        try:
            m.apply(conn)
            set_db_version(conn, m.to_v)
            conn.commit()
            applied.append(m.name)
            print(f"    OK")
        except Exception as e:
            conn.rollback()
            raise RuntimeError(
                f"{db_name}: migration {m.name} failed: {e}. "
                f"DB left at version {get_db_version(conn)}."
            )

    return applied
