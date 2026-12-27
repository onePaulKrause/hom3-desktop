"""
Backup system for the SQLite ops.db.

Strategy:
  - On every app startup, take an auto-snapshot to data/backups/auto/.
  - Keep last 30 auto-snapshots; older ones get pruned.
  - Manual "BACKUP NOW" snapshots go to data/backups/manual/ and are NEVER pruned.
  - Restore copies the chosen snapshot over data/ops.db (after backing up the
    current DB just-in-case).

SQLite has a built-in safe online backup API. We use it instead of file copy
to avoid corruption when the app has the DB open mid-write.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


DATA_DIR = Path("data")
DB_PATH = DATA_DIR / "ops.db"           # main operational DB
ENV_PATH = Path(".env")                 # master key + config

# Additional DB files attached to ops.db
DB_FILES = {
    "ops":     DATA_DIR / "ops.db",
    "arena":   DATA_DIR / "arena.db",
    "vc":      DATA_DIR / "vc.db",
    "secrets": DATA_DIR / "secrets.db",
    "logbook": DATA_DIR / "logbook.db",
}

BACKUP_ROOT = DATA_DIR / "backups"
AUTO_DIR = BACKUP_ROOT / "auto"
MANUAL_DIR = BACKUP_ROOT / "manual"
PRE_RESTORE_DIR = BACKUP_ROOT / "pre_restore"

AUTO_KEEP = 30  # how many auto-snapshot SETS (each set = the db files + .env) to retain


def _ensure_dirs() -> None:
    AUTO_DIR.mkdir(parents=True, exist_ok=True)
    MANUAL_DIR.mkdir(parents=True, exist_ok=True)
    PRE_RESTORE_DIR.mkdir(parents=True, exist_ok=True)


def _stamp() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y%m%d-%H%M%S")


def _safe_copy(src: Path, dst: Path) -> None:
    """Use SQLite's online backup API to copy a live database safely.
    Falls back to file copy if the source isn't a SQLite DB or the
    online API fails (e.g. fresh DB that doesn't exist yet)."""
    if not src.exists():
        # First boot -- nothing to back up yet. Skip silently.
        return
    try:
        src_conn = sqlite3.connect(str(src))
        dst_conn = sqlite3.connect(str(dst))
        with dst_conn:
            src_conn.backup(dst_conn)
        src_conn.close()
        dst_conn.close()
    except Exception:
        # Fallback: plain file copy (still better than nothing)
        import shutil
        try:
            shutil.copy2(src, dst)
        except Exception:
            pass


def _prune_auto() -> None:
    """Keep only the most recent AUTO_KEEP auto-snapshot directories."""
    if not AUTO_DIR.exists():
        return
    # Snapshots are directories. Older single-file snapshots are left alone.
    snap_dirs = sorted(
        [p for p in AUTO_DIR.iterdir() if p.is_dir() and p.name.startswith("snap-")],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in snap_dirs[AUTO_KEEP:]:
        try:
            import shutil
            shutil.rmtree(old)
        except Exception:
            pass


def _take_snapshot_to(target_dir: Path) -> dict:
    """Snapshot the DB files + .env into a single timestamped dir.
    Returns summary dict."""
    target_dir.mkdir(parents=True, exist_ok=True)
    files_copied = []
    bytes_total = 0
    for name, src_path in DB_FILES.items():
        if not src_path.exists():
            continue
        dst = target_dir / src_path.name
        _safe_copy(src_path, dst)
        if dst.exists():
            files_copied.append(dst.name)
            bytes_total += dst.stat().st_size
    # .env alongside
    if ENV_PATH.exists():
        try:
            import shutil
            env_dst = target_dir / ".env"
            shutil.copy2(ENV_PATH, env_dst)
            files_copied.append(".env")
            bytes_total += env_dst.stat().st_size
        except Exception:
            pass
    return {
        "dir": str(target_dir),
        "files": files_copied,
        "bytes": bytes_total,
    }


def take_auto_snapshot() -> str | None:
    """Called at app startup AND every 24h while running."""
    _ensure_dirs()
    if not DB_PATH.exists():
        return None
    snap_dir = AUTO_DIR / f"snap-{_stamp()}"
    result = _take_snapshot_to(snap_dir)
    _prune_auto()
    if result["files"]:
        # snapshot/v1: emit signed Logbook event.
        # ops_chain.emit is best-effort; never raises.
        try:
            from app import ops_chain
            ops_chain.emit("snapshot/v1", {
                "trigger": "auto",
                "dir": result["dir"],
                "files": len(result["files"]),
                "bytes": result["bytes"],
            })
        except Exception:
            pass
        return result["dir"]
    return None


def take_manual_snapshot(label: str = "") -> dict:
    """User clicked 'BACKUP NOW'. Manual snapshots never auto-pruned."""
    _ensure_dirs()
    if not DB_PATH.exists():
        return {"ok": False, "error": "no databases to back up yet"}
    safe_label = "".join(c for c in label if c.isalnum() or c in "-_")[:40]
    suffix = f"-{safe_label}" if safe_label else ""
    snap_dir = MANUAL_DIR / f"snap-{_stamp()}{suffix}"
    result = _take_snapshot_to(snap_dir)
    if not result["files"]:
        return {"ok": False, "error": "snapshot copy failed"}
    # snapshot/v1: emit signed Logbook event.
    try:
        from app import ops_chain
        ops_chain.emit("snapshot/v1", {
            "trigger": "manual",
            "label": safe_label or None,
            "dir": str(snap_dir),
            "files": len(result["files"]),
            "bytes": result["bytes"],
        })
    except Exception:
        pass
    return {
        "ok": True,
        "filename": snap_dir.name,
        "path": str(snap_dir),
        "size": result["bytes"],
        "files_count": len(result["files"]),
    }


def mirror_to_external(external_path: str) -> dict:
    """Copy all manual snapshots to an external path (e.g. external HDD).
    The user clicks 'MIRROR TO EXTERNAL' on the dashboard with their drive
    plugged in. Idempotent: skips snapshots already present at destination."""
    if not external_path or not external_path.strip():
        return {"ok": False, "error": "external path is empty"}
    ext = Path(external_path.strip())
    try:
        ext.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        return {"ok": False, "error": f"cannot create destination: {exc}"}
    if not ext.exists() or not ext.is_dir():
        return {"ok": False, "error": f"external path not accessible: {ext}"}

    _ensure_dirs()
    src_dirs = sorted(
        [p for p in MANUAL_DIR.iterdir() if p.is_dir() and p.name.startswith("snap-")],
        key=lambda p: p.stat().st_mtime,
    )
    if not src_dirs:
        return {"ok": False, "error": "no manual snapshots to mirror -- click BACKUP NOW first"}

    import shutil
    copied = 0
    skipped = 0
    bytes_total = 0
    for src in src_dirs:
        dst = ext / src.name
        if dst.exists():
            skipped += 1
            continue
        try:
            shutil.copytree(src, dst)
            copied += 1
            for f in dst.iterdir():
                if f.is_file():
                    bytes_total += f.stat().st_size
        except Exception as exc:
            return {
                "ok": False,
                "error": f"copy failed at {src.name}: {exc}",
                "copied": copied, "skipped": skipped,
            }
    return {
        "ok": True,
        "copied": copied,
        "skipped": skipped,
        "bytes": bytes_total,
        "destination": str(ext),
    }


def list_backups() -> dict[str, list[dict]]:
    """Return all available backups grouped by tier, newest first.
    Snapshots are directories (snap-*); also lists older single .db files."""
    _ensure_dirs()
    out = {"manual": [], "auto": [], "pre_restore": []}
    for tier, folder in (
        ("manual", MANUAL_DIR),
        ("auto", AUTO_DIR),
        ("pre_restore", PRE_RESTORE_DIR),
    ):
        if not folder.exists():
            continue
        # Snapshot directories
        for d in folder.iterdir():
            if d.is_dir() and d.name.startswith("snap-"):
                stat = d.stat()
                size = sum(f.stat().st_size for f in d.iterdir() if f.is_file())
                out[tier].append({
                    "filename": d.name,
                    "tier": tier,
                    "kind": "v15_snapshot",
                    "size": size,
                    "size_kb": round(size / 1024, 1),
                    "modified": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
                                .isoformat(timespec="seconds"),
                    "modified_unix": stat.st_mtime,
                })
            elif d.is_file() and d.name.startswith("ops-") and d.suffix == ".db":
                # Older single-file backups
                stat = d.stat()
                out[tier].append({
                    "filename": d.name,
                    "tier": tier,
                    "kind": "v14_legacy",
                    "size": stat.st_size,
                    "size_kb": round(stat.st_size / 1024, 1),
                    "modified": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
                                .isoformat(timespec="seconds"),
                    "modified_unix": stat.st_mtime,
                })
        out[tier].sort(key=lambda x: x["modified_unix"], reverse=True)
    return out


def restore_from(filename: str, tier: str) -> dict:
    """Restore a chosen backup. Snapshots the current state to pre_restore/ first.
    Handles both snapshot directories and older single-file backups."""
    _ensure_dirs()
    if tier not in ("manual", "auto", "pre_restore"):
        return {"ok": False, "error": f"unknown tier: {tier}"}
    if ".." in filename or "/" in filename or "\\" in filename:
        return {"ok": False, "error": "invalid filename"}
    folder = {"manual": MANUAL_DIR, "auto": AUTO_DIR, "pre_restore": PRE_RESTORE_DIR}[tier]
    src = folder / filename
    if not src.exists():
        return {"ok": False, "error": f"backup not found: {filename}"}

    # Snapshot current state to pre_restore/ for reversibility
    save_dir = PRE_RESTORE_DIR / f"snap-{_stamp()}-before-restore"
    _take_snapshot_to(save_dir)

    if src.is_dir():
        # Snapshot directory: restore each .db file + .env
        try:
            for name, db_path in DB_FILES.items():
                src_file = src / db_path.name
                if src_file.exists():
                    src_conn = sqlite3.connect(str(src_file))
                    dst_conn = sqlite3.connect(str(db_path))
                    with dst_conn:
                        src_conn.backup(dst_conn)
                    src_conn.close()
                    dst_conn.close()
            # restore .env if present
            env_src = src / ".env"
            if env_src.exists():
                import shutil
                shutil.copy2(env_src, ENV_PATH)
        except Exception as exc:
            return {"ok": False, "error": f"restore failed: {exc}"}
    else:
        # Older single-file restore (only ops.db)
        try:
            src_conn = sqlite3.connect(str(src))
            dst_conn = sqlite3.connect(str(DB_PATH))
            with dst_conn:
                src_conn.backup(dst_conn)
            src_conn.close()
            dst_conn.close()
            # legacy .env sibling
            env_sibling = src.with_suffix(".env")
            if env_sibling.exists():
                import shutil
                shutil.copy2(env_sibling, ENV_PATH)
        except Exception as exc:
            return {"ok": False, "error": f"legacy restore failed: {exc}"}

    return {
        "ok": True,
        "restored_from": filename,
        "pre_restore_snapshot": save_dir.name,
        "note": "Restart the app to ensure all code re-reads from the restored DBs.",
    }


def delete_backup(filename: str, tier: str) -> dict:
    """Allow deleting old manual backups (auto are auto-pruned).
    Handles both snapshot directories and older single-file backups."""
    if tier not in ("manual", "auto", "pre_restore"):
        return {"ok": False, "error": f"unknown tier: {tier}"}
    if ".." in filename or "/" in filename or "\\" in filename:
        return {"ok": False, "error": "invalid filename"}
    folder = {"manual": MANUAL_DIR, "auto": AUTO_DIR, "pre_restore": PRE_RESTORE_DIR}[tier]
    target = folder / filename
    if not target.exists():
        return {"ok": False, "error": "not found"}
    try:
        if target.is_dir():
            import shutil
            shutil.rmtree(target)
        else:
            target.unlink()
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def mirror_path() -> str:
    """The folder MIRROR TO EXTERNAL copies to: the one saved on the
    Dashboard, else BACKUP_MIRROR_PATH from .env, else none."""
    from app import db
    from app.secrets_vault import _get_env_var
    try:
        with db.connect() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key='backup_mirror_path'").fetchone()
        if row and row[0]:
            return row[0]
    except sqlite3.OperationalError:
        pass                                   # nothing saved on this install yet
    return _get_env_var("BACKUP_MIRROR_PATH") or ""


def set_mirror_path(path: str) -> None:
    from app import db
    with db.connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES "
                     "('backup_mirror_path', ?)", (path,))


def status() -> dict:
    """Summary stats for the dashboard."""
    _ensure_dirs()
    backups = list_backups()
    # Total bytes across all 4 DB files
    sizes = {}
    total = 0
    for name, p in DB_FILES.items():
        if p.exists():
            sz = p.stat().st_size
            sizes[name] = sz
            total += sz
    return {
        "db_size_kb": round(total / 1024, 1),
        "db_files": {k: round(v / 1024, 1) for k, v in sizes.items()},
        "auto_count": len(backups["auto"]),
        "manual_count": len(backups["manual"]),
        "latest_auto": backups["auto"][0] if backups["auto"] else None,
        "latest_manual": backups["manual"][0] if backups["manual"] else None,
        "mirror_path": mirror_path(),
    }
