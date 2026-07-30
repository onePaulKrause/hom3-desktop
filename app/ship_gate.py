"""
home1f: structural ship gate.

Sovereignty principle: every release zip moved from build holding to the
operator's collection area must be operator-attested. Trust in the build
agent is recoverable but should not be load-bearing. The ship gate makes
each ship explicit and audited.

Design:
  - Build process writes zip to data/ship_holding/llmops_<version>.zip
  - Build process does NOT move it to operator's collection area
  - Operator runs `scripts\\ship.ps1 <version>` to release
  - That script confirms the version, prompts for explicit y/n
  - On y, it:
      a. Emits a ship/v1 Logbook event signed with the operator's PIN
      b. Moves the zip to data/ship_outbox/
      c. Logs the action

The ship/v1 event records:
  - version (e.g. "home1f")
  - build_ts from app/version.py
  - zip sha256 hash (build integrity)
  - operator_attested: true
  - timestamp

Future: a ship/v1 event without a matching pre-build event is detectable
as anomaly. A zip in the outbox without a corresponding ship/v1 chain
event is also anomalous (someone bypassed the gate).
"""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path


def holding_dir() -> Path:
    """Where the build agent writes pre-attestation zips."""
    from app.config import DATA_DIR
    p = DATA_DIR / "ship_holding"
    p.mkdir(parents=True, exist_ok=True)
    return p


def outbox_dir() -> Path:
    """Where attested zips go for operator collection."""
    from app.config import DATA_DIR
    p = DATA_DIR / "ship_outbox"
    p.mkdir(parents=True, exist_ok=True)
    return p


def list_pending() -> list[dict]:
    """List zips currently in holding awaiting attestation.

    Returns dicts with: name, version, size_bytes, sha256, mtime.
    """
    out = []
    for p in sorted(holding_dir().glob("*.zip")):
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        # Infer version from filename. home2f: zips are named
        # 'homeoffice<version>.zip' (no separators) per the operator's
        # convention; legacy 'llmops_<version>.zip' still supported.
        version = _infer_version_from_stem(p.stem)
        out.append({
            "name": p.name,
            "version": version,
            "size_bytes": p.stat().st_size,
            "sha256": sha,
            "mtime": datetime.fromtimestamp(
                p.stat().st_mtime, tz=timezone.utc
            ).isoformat(timespec="seconds"),
        })
    return out


def _infer_version_from_stem(stem: str) -> str:
    """home2f: extract the version string from a zip stem, supporting both
    'homeoffice2f' -> 'home2f' and legacy 'llmops_home1f' -> 'home1f'."""
    if stem.startswith("homeoffice"):
        # homeoffice2f -> home2f ; homeoffice1q -> home1q
        suffix = stem[len("homeoffice"):]
        return f"home{suffix}"
    if "_" in stem:
        return stem.split("_", 1)[1]
    return stem


def attest_and_ship(
    version: str,
    operator_pin: str,
) -> dict:
    """Move the zip for `version` from holding to outbox, emitting a
    signed ship/v1 chain event.

    Requires the operator to type their PIN — that PIN is verified
    against pin_records and used to authorize the chain emit.

    Returns: {
        "ok": bool,
        "moved_to": <outbox path>,
        "sha256": ...,
        "chain_event_id": ...,
        "version": ...,
    }
    Or raises RuntimeError with a clear message on failure.
    """
    # Find the zip. home2f: support 'homeoffice<version>.zip' (current
    # convention, e.g. home2f -> homeoffice2f.zip) + legacy 'llmops_<version>'.
    holding = holding_dir()
    # version like "home2f" -> "homeoffice2f"
    homeoffice_name = None
    if version.startswith("home"):
        homeoffice_name = "homeoffice" + version[len("home"):]
    candidates = []
    if homeoffice_name:
        candidates = list(holding.glob(f"{homeoffice_name}.zip"))
    if not candidates:
        candidates = list(holding.glob(f"llmops_{version}.zip"))
    if not candidates:
        candidates = list(holding.glob(f"*{version}*.zip"))
    if not candidates:
        raise RuntimeError(
            f"no zip found in holding for version '{version}' "
            f"(looked in {holding})"
        )
    if len(candidates) > 1:
        names = ", ".join(c.name for c in candidates)
        raise RuntimeError(
            f"ambiguous version '{version}' — multiple zips match: {names}"
        )

    zip_path = candidates[0]
    sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    size = zip_path.stat().st_size

    # Verify PIN
    from app import db, pin as _pin
    with db.connect() as conn:
        if not _pin.is_set(conn, "room:office"):
            raise RuntimeError(
                "room:office PIN not configured — cannot attest ship"
            )
        try:
            _pin.verify_pin(conn, "room:office", operator_pin)
        except Exception as e:
            raise RuntimeError(f"PIN verification failed: {e}")

    # Emit chain event (best-effort — if chain is locked, ship still proceeds
    # but is recorded as un-anchored)
    chain_event_id = None
    try:
        from app import ops_chain
        if ops_chain.is_unlocked():
            event = ops_chain.emit("ship/v1", {
                "version": version,
                "zip_name": zip_path.name,
                "zip_sha256": sha,
                "zip_size_bytes": size,
                "operator_attested": True,
                "attested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            })
            chain_event_id = event.get("event_id") if isinstance(event, dict) else None
    except Exception:
        pass

    # Move to outbox
    out_path = outbox_dir() / zip_path.name
    if out_path.exists():
        # Don't silently overwrite — operator may not have collected previous
        raise RuntimeError(
            f"outbox already contains {out_path.name}. Collect or remove "
            f"it before re-shipping the same version."
        )
    shutil.move(str(zip_path), str(out_path))

    db.log_event(
        "system", "info",
        f"Ship attested: {version} ({zip_path.name}, sha256 {sha[:12]}..., "
        f"chain_event={chain_event_id})"
    )

    return {
        "ok": True,
        "moved_to": str(out_path),
        "sha256": sha,
        "size_bytes": size,
        "chain_event_id": chain_event_id,
        "version": version,
    }


def write_to_holding(zip_bytes: bytes, version: str) -> Path:
    """Build process calls this to deposit a zip into holding.

    Returns the path where the zip was written. Does NOT emit a chain
    event — that's the operator's job via attest_and_ship().
    """
    holding = holding_dir()
    out = holding / f"llmops_{version}.zip"
    out.write_bytes(zip_bytes)
    return out
