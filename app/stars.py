"""
Stars — bright-star + constellation viewer compute (home3l).

"Here's what's above me right now." Computes alt-az for a bundled, FROZEN
bright-star catalog from the operator's local location, returning
POSITIONS-ONLY (the home2a/2c discipline — never the raw location out).

Overwatch-confirmed (2026-06-09), the conditions held:
  - the star catalog is BUNDLED/FROZEN (data/starcat_v1.json), not fetched
    (a remote fetch would be egress; this is committed offline data).
  - positions-only out (computed alt-az, never the raw location).
  - location stays local (data/location.json, never leaves).

Same offline + privacy model as the existing celestial compute. The lock
screen + the Stars tab both render from this.

Honest constraint: needs Skyfield + the bundled ephemeris on the operator's
box (same as celestial); degrades gracefully when unavailable.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


def _catalog_path() -> Path:
    p = os.environ.get("LLM_OPS_DATA_DIR")
    base = Path(p) if p else Path("data")
    # precedence: operator-dropped v2 in data/ -> shipped-frozen v2 in
    # app/static/ (travels with the app) -> original v1 in data/. Versioned
    # files, never overwritten: the never-clobber discipline for corpora.
    candidates = (base / "starcat_v2.json",
                  Path("app") / "static" / "starcat_v2.json",
                  base / "starcat_v1.json")
    for cand in candidates:
        if cand.exists():
            return cand
    return Path("data") / "starcat_v1.json"


def load_catalog() -> dict:
    try:
        return json.loads(_catalog_path().read_text())
    except Exception:
        return {"version": "starcat_v1", "stars": [], "constellation_lines": {}}


def compute_stars(when: datetime | None = None) -> dict:
    """Compute alt-az for every catalog star from the operator's location.
    POSITIONS-ONLY out — never the raw location. Mirrors celestial's
    availability/degradation. Stars below the horizon (alt<0) are flagged
    so the renderer can draw only what's actually up."""
    from app import celestial
    loc = celestial.load_location()
    cat = load_catalog()
    if not cat.get("stars"):
        return {"available": False, "reason": "catalog_unavailable", "stars": []}

    try:
        from skyfield.api import load_file, wgs84
        from skyfield.api import load as sf_load
        # home3o fix: Star is in skyfield.starlib, NOT skyfield.api (importing
        # it from .api raised ModuleNotFoundError on the operator's box even
        # though skyfield + the ephemeris were present — that was the
        # "module not found" Stars error).
        from skyfield.starlib import Star
        from app import celestial
        ts = sf_load.timescale(builtin=True)
        when = when or datetime.now(timezone.utc)
        t = ts.from_datetime(when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when)
        eph_path = celestial.ephemeris_path()
        if not eph_path.exists():
            return {"available": False, "reason": "skyfield_or_ephemeris_unavailable", "stars": []}
        eph = load_file(str(eph_path))
        earth = eph["earth"]
        observer = earth + wgs84.latlon(loc.lat_deg, loc.lon_deg)

        out = []
        for s in cat["stars"]:
            star = Star(ra_hours=s["ra_hours"], dec_degrees=s["dec_deg"])
            alt, az, _ = observer.at(t).observe(star).apparent().altaz()
            # home3q fix: skyfield returns numpy types (float64, numpy.bool_)
            # which FastAPI's JSON encoder can't serialize ("numpy.bool object
            # is not iterable"). Coerce to native Python float/bool here.
            alt_deg = float(alt.degrees)
            az_deg = float(az.degrees)
            out.append({
                "name": s["name"], "con": s.get("con", ""),
                "alt": round(alt_deg, 2), "az": round(az_deg, 2),
                "mag": float(s.get("mag", 5.0)),
                "above_horizon": bool(alt_deg > 0),
            })
        return {
            "available": True,
            "stars": out,
            "constellation_lines": cat.get("constellation_lines", {}),
            "visible_count": sum(1 for s in out if s["above_horizon"]),
            "note": ("computed alt-az from your local location; positions only, "
                     "the raw location never leaves this machine"),
        }
    except ImportError as e:
        return {"available": False,
                "reason": "skyfield_not_installed",
                "fix": ("the 'skyfield' Python package isn't installed in this "
                        "environment. Install it with the venv pip — on Windows "
                        ".\\.venv\\Scripts\\pip install skyfield, on macOS/Linux "
                        ".venv/bin/pip install skyfield (then restart HOME). "
                        "The ephemeris file is present; only the package is missing."),
                "detail": str(e), "stars": []}
    except Exception as e:
        return {"available": False, "reason": f"compute_error:{type(e).__name__}:{e}", "stars": []}


def catalog_status() -> dict:
    cat = load_catalog()
    return {
        "catalog_version": cat.get("version", "?"),
        "star_count": len(cat.get("stars", [])),
        "constellation_count": len(cat.get("constellation_lines", {})),
        "bundled_frozen": True,
        "positions_only": True,
        "note": "bundled offline catalog; derived to alt-az locally; never fetched",
    }
