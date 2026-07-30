"""
Health — machine-readable status of a running HOME install.

Used by:
  - GET /api/health      JSON shape consumed by Overwatch / monitoring
  - scripts/doctor.ps1   operator pre-flight CLI
  - The Logbook Shelf    surfaces a subset on the dashboard

The check shape is intentionally flat so it diffs cleanly across builds:

  {
    "version": "home0b",
    "build_id": "home0b (2026-05-22T03:50:00+00:00)",
    "ts": "2026-05-22T03:50:00+00:00",
    "checks": {
       "<name>": {
         "ok": true|false,
         "value": <number or string>,
         "detail": "human-readable explanation",
         "severity": "ok" | "info" | "warn" | "error"
       },
       ...
    },
    "ok": true|false,         # AND of all checks' ok
    "highest_severity": "..."
  }
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.version import VERSION, BUILD_TS, build_id


SEVERITY_ORDER = {"ok": 0, "info": 1, "warn": 2, "error": 3}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_ok(name: str, value: Any, detail: str = "") -> dict[str, Any]:
    return {"ok": True, "value": value, "detail": detail, "severity": "ok"}


def _check_info(name: str, value: Any, detail: str = "") -> dict[str, Any]:
    return {"ok": True, "value": value, "detail": detail, "severity": "info"}


def _check_warn(name: str, value: Any, detail: str = "") -> dict[str, Any]:
    return {"ok": True, "value": value, "detail": detail, "severity": "warn"}


def _check_error(name: str, value: Any, detail: str = "") -> dict[str, Any]:
    return {"ok": False, "value": value, "detail": detail, "severity": "error"}


def gather(conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Run every check.  Returns the flat dict shape documented above.

    Safe to call without a DB connection — checks that need one will
    report 'no_conn' instead of raising.
    """
    checks: dict[str, dict[str, Any]] = {}

    # --- version (always ok, present so /api/health is the canonical source) -
    checks["version"] = _check_ok("version", VERSION, build_id())

    # --- session unlock state ------------------------------------------------
    try:
        from app import ops_chain
        st = ops_chain.status()
        if st.get("ready"):
            checks["session"] = _check_ok(
                "session", "unlocked",
                f"signer {st.get('signer_pubkey', '')[:12]}…",
            )
        else:
            checks["session"] = _check_warn(
                "session", "locked",
                st.get("reason", "session not yet unlocked"),
            )
    except Exception as exc:
        checks["session"] = _check_error("session", "unknown", str(exc)[:200])

    # --- key file on disk ---------------------------------------------------
    try:
        from app import keys as keys_mod, keystore as keystore_mod
        ks = keystore_mod.get_keystore()
        ks_name = keys_mod.ks_name_for_device(
            device_index=0, purpose=keys_mod.PURPOSE_SIGNING
        )
        if ks.exists(ks_name):
            checks["key_provisioned"] = _check_ok(
                "key_provisioned", True, "device sub-key is on disk"
            )
        else:
            checks["key_provisioned"] = _check_warn(
                "key_provisioned", False,
                "no device sub-key — run scripts/setup_keys.py",
            )
    except Exception as exc:
        checks["key_provisioned"] = _check_error(
            "key_provisioned", "unknown", str(exc)[:200]
        )

    # --- chain integrity (a quick verify; if too slow, callers can skip) ----
    if conn is not None:
        try:
            from app import logbook as _lb
            ok, bad_id, reason = _lb.verify_chain(conn)
            if ok:
                # Count events for context
                count = conn.execute(
                    "SELECT COUNT(*) FROM logbook.logbook_events"
                ).fetchone()[0]
                checks["chain"] = _check_ok(
                    "chain", count, f"{count} events, all verified"
                )
            else:
                checks["chain"] = _check_error(
                    "chain", bad_id, f"verify failed: {reason}"
                )
        except Exception as exc:
            checks["chain"] = _check_error("chain", "unknown", str(exc)[:200])
    else:
        checks["chain"] = _check_info("chain", "unknown", "no DB connection")

    # --- anchor backlog -----------------------------------------------------
    if conn is not None:
        try:
            from app import anchors as _anchors
            st = _anchors.anchor_status(conn)
            pending = st.get("pending_events", 0)
            last = st.get("last_batch")
            if pending > 50:
                checks["anchor_backlog"] = _check_warn(
                    "anchor_backlog", pending,
                    f"{pending} events pending anchor (>50)",
                )
            else:
                detail = f"{pending} pending"
                if last:
                    detail += f", last batch #{last.get('id')} "
                    detail += f"({last.get('event_count', 0)} events)"
                checks["anchor_backlog"] = _check_ok(
                    "anchor_backlog", pending, detail
                )
        except Exception as exc:
            checks["anchor_backlog"] = _check_error(
                "anchor_backlog", "unknown", str(exc)[:200]
            )

    # --- disk space on data/ ------------------------------------------------
    try:
        data_path = Path("data")
        if data_path.exists():
            import shutil as _sh
            usage = _sh.disk_usage(str(data_path))
            free_mb = usage.free // (1024 * 1024)
            total_mb = usage.total // (1024 * 1024)
            pct_free = (usage.free / usage.total) * 100
            detail = f"{free_mb} MB free of {total_mb} MB ({pct_free:.1f}%)"
            if free_mb < 100:
                checks["disk"] = _check_error("disk", free_mb, detail)
            elif free_mb < 500:
                checks["disk"] = _check_warn("disk", free_mb, detail)
            else:
                checks["disk"] = _check_ok("disk", free_mb, detail)
        else:
            checks["disk"] = _check_warn("disk", 0, "data/ does not exist")
    except Exception as exc:
        checks["disk"] = _check_error("disk", "unknown", str(exc)[:200])

    # --- backup recency -----------------------------------------------------
    try:
        backup_dir = Path("data") / "backups"
        if backup_dir.exists():
            all_snaps = sorted(backup_dir.rglob("snap-*"), reverse=True)
            if all_snaps:
                newest = all_snaps[0]
                mtime = datetime.fromtimestamp(
                    newest.stat().st_mtime, tz=timezone.utc
                )
                age_hours = (datetime.now(timezone.utc) - mtime).total_seconds() / 3600
                detail = f"newest: {newest.name} ({age_hours:.1f}h ago)"
                if age_hours > 168:  # > 1 week
                    checks["backup"] = _check_warn("backup", age_hours, detail)
                else:
                    checks["backup"] = _check_ok("backup", age_hours, detail)
            else:
                checks["backup"] = _check_warn("backup", 0, "no snapshots found")
        else:
            checks["backup"] = _check_info("backup", 0, "no backups/ dir yet")
    except Exception as exc:
        checks["backup"] = _check_error("backup", "unknown", str(exc)[:200])

    # --- aggregate ----------------------------------------------------------
    highest = "ok"
    for c in checks.values():
        if SEVERITY_ORDER.get(c["severity"], 0) > SEVERITY_ORDER.get(highest, 0):
            highest = c["severity"]
    overall_ok = all(c["ok"] for c in checks.values())

    return {
        "version": VERSION,
        "build_id": build_id(),
        "ts": _now_iso(),
        "checks": checks,
        "ok": overall_ok,
        "highest_severity": highest,
    }
