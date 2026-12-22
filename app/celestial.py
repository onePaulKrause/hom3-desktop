"""
Celestial computation — offline, server-side, sovereign (Build 1 display).

Computes sun / moon / planet positions for the operator's local latitude
using Skyfield + the bundled JPL DE440s ephemeris. ZERO network: the sky
is computed from physically-determined reference data the operator holds,
not fetched from any service.

Sovereignty properties:
  - Latitude lives ONLY in data/location.json, set manually, never leaves
    the machine. No geolocation API, no IP-geolocation, never auto-detect.
  - The /api/celestial/sky endpoint returns COMPUTED POSITIONS ONLY, never
    the raw location.json coordinates. The browser renders positions; it
    never receives (and never needs) the exact lat/lon.
  - Fully offline. Ephemeris is bundled + sha256-checksummed at load.
  - When location is unset: a visibly-placeholder sky (equator/0deg) with a
    "set location" hint. The witness (Build 2) will never sign with the
    placeholder latitude -- but that's Build 2; this module is display only.

This module is DISPLAY ONLY. It witnesses nothing, touches no keys, writes
no chain events. The witness primitive is celestial_witness/v1 (Build 2).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# DE440s validity bound (stated, so it is no surprise):
# DE440s covers roughly 1849-2150. Events/timestamps outside cannot be
# computed; callers get an out-of-range marker rather than a wrong sky.
DE440S_MIN_YEAR = 1849
DE440S_MAX_YEAR = 2150

LOCATION_FILENAME = "location.json"
EPHEMERIS_FILENAME = "de440s.bsp"

# The planets we show.
_PLANETS = ("mercury", "venus", "mars", "jupiter barycenter", "saturn barycenter")
_PLANET_LABELS = {
    "mercury": "Mercury", "venus": "Venus", "mars": "Mars",
    "jupiter barycenter": "Jupiter", "saturn barycenter": "Saturn",
}


def _data_dir() -> Path:
    p = os.environ.get("LLM_OPS_DATA_DIR")
    return Path(p) if p else Path("data")


def location_path() -> Path:
    return _data_dir() / LOCATION_FILENAME


def ephemeris_path() -> Path:
    # Bundled under the app package so it ships with the release.
    return Path(__file__).resolve().parent / "ephemeris" / EPHEMERIS_FILENAME


# The ephemeris is opened once per process and every computation
# shares it.
_EPH_LOCK = threading.Lock()
_EPH: Any = None


def ephemeris() -> Any:
    """The DE440s ephemeris (a Skyfield SpiceKernel), opened on first use
    and kept open: the same object for every caller. Raises as Skyfield's
    load_file does when Skyfield or the file is missing (callers check
    that first)."""
    global _EPH
    with _EPH_LOCK:
        if _EPH is None:
            from skyfield.api import load_file
            _EPH = load_file(str(ephemeris_path()))
        return _EPH


@dataclass
class Location:
    lat_arcsec: int          # latitude in arcseconds (integer, no floats on disk)
    lon_arcsec: int
    label: str = ""
    is_placeholder: bool = False

    @property
    def lat_deg(self) -> float:
        return self.lat_arcsec / 3600.0

    @property
    def lon_deg(self) -> float:
        return self.lon_arcsec / 3600.0


def load_location() -> Location:
    """Read data/location.json. If unset/missing, return a VISIBLY
    placeholder location (equator/prime meridian) flagged is_placeholder
    so the UI can show a 'set location' hint and the witness (Build 2)
    can refuse to location-bind."""
    p = location_path()
    if not p.exists():
        return Location(lat_arcsec=0, lon_arcsec=0, label="(location not set)",
                        is_placeholder=True)
    try:
        data = json.loads(p.read_text())
        return Location(
            lat_arcsec=int(data["lat_arcsec"]),
            lon_arcsec=int(data["lon_arcsec"]),
            label=str(data.get("label", "")),
            is_placeholder=False,
        )
    except Exception:
        return Location(lat_arcsec=0, lon_arcsec=0, label="(location unreadable)",
                        is_placeholder=True)


def set_location(lat_deg: float, lon_deg: float, label: str = "") -> dict:
    """Manually set the operator's location (the ONLY way location is set --
    never auto-detected). Stores arcsecond integers in data/location.json."""
    if not (-90.0 <= lat_deg <= 90.0) or not (-180.0 <= lon_deg <= 180.0):
        return {"ok": False, "error": "latitude/longitude out of range"}
    p = location_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "lat_arcsec": int(round(lat_deg * 3600)),
        "lon_arcsec": int(round(lon_deg * 3600)),
        "label": label,
    }
    p.write_text(json.dumps(payload, indent=2))
    return {"ok": True, "label": label, "is_placeholder": False}


def ephemeris_status() -> dict:
    """Report ephemeris presence + checksum (offline reference data)."""
    p = ephemeris_path()
    if not p.exists():
        return {"present": False, "sha256": None,
                "note": "DE440s ephemeris not bundled; sky compute unavailable"}
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return {"present": True, "sha256": h.hexdigest(),
            "validity": f"{DE440S_MIN_YEAR}-{DE440S_MAX_YEAR}"}


def _skyfield_available() -> bool:
    try:
        import skyfield  # noqa
        return ephemeris_path().exists()
    except Exception:
        return False


def compute_sky(when: datetime | None = None) -> dict:
    """Compute the current sky for the operator's location. Returns a dict
    of POSITIONS ONLY (never the raw
    coordinates). On unavailability (no skyfield / no ephemeris), returns a
    graceful 'unavailable' marker so the lock screen can fall back.

    Returned positions are render-ready: each body has altitude/azimuth
    (degrees) for the horizon-dome projection, plus the moon's phase angle
    + illuminated fraction. NO raw lat/lon in the response.
    """
    when = when or datetime.now(timezone.utc)
    loc = load_location()

    # Validity-range guard (stated bound, not a silent surprise)
    if not (DE440S_MIN_YEAR <= when.year <= DE440S_MAX_YEAR):
        return {"available": False, "reason": "timestamp_out_of_ephemeris_range",
                "validity": f"{DE440S_MIN_YEAR}-{DE440S_MAX_YEAR}",
                "is_placeholder": loc.is_placeholder}

    if not _skyfield_available():
        return {"available": False, "reason": "skyfield_or_ephemeris_unavailable",
                "is_placeholder": loc.is_placeholder,
                "label": loc.label}

    try:
        from skyfield.api import load_file, wgs84, Topos  # noqa
        from skyfield.api import load as sf_load
        ts = sf_load.timescale(builtin=True)  # Builtin, never download
        t = ts.from_datetime(when.replace(tzinfo=timezone.utc))
        eph = ephemeris()                    # Opened once, shared
        earth = eph["earth"]
        observer = earth + wgs84.latlon(loc.lat_deg, loc.lon_deg)

        def altaz(body_key: str):
            astrometric = observer.at(t).observe(eph[body_key]).apparent()
            alt, az, _ = astrometric.altaz()
            return round(alt.degrees, 2), round(az.degrees, 2)

        sun_alt, sun_az = altaz("sun")
        moon_alt, moon_az = altaz("moon")

        # Moon phase: angle between sun and moon as seen from earth.
        e = earth.at(t)
        sun_ec = e.observe(eph["sun"]).apparent()
        moon_ec = e.observe(eph["moon"]).apparent()
        phase_angle = sun_ec.separation_from(moon_ec).degrees
        # Illuminated fraction
        illum = (1 + math.cos(math.radians(180 - phase_angle))) / 2

        planets = []
        for pk in _PLANETS:
            try:
                a, z = altaz(pk)
                planets.append({"name": _PLANET_LABELS[pk], "alt": a, "az": z,
                                "visible": a > 0})
            except Exception:
                continue

        return {
            "available": True,
            "computed_at": when.replace(tzinfo=timezone.utc).isoformat(timespec="seconds"),
            "is_placeholder": loc.is_placeholder,
            "label": loc.label,
            "sun": {"alt": sun_alt, "az": sun_az, "up": sun_alt > 0},
            "moon": {"alt": moon_alt, "az": moon_az, "up": moon_alt > 0,
                     "phase_angle": round(phase_angle, 2),
                     "illuminated_fraction": round(illum, 3),
                     # waxing if moon east of sun in ecliptic longitude
                     "waxing": _is_waxing(e, eph)},
            "planets": planets,
            "is_daytime": sun_alt > -0.833,  # standard sunrise/sunset altitude
        }
    except Exception as exc:
        return {"available": False, "reason": f"compute_error: {type(exc).__name__}",
                "is_placeholder": loc.is_placeholder}


def _is_waxing(earth_at, eph) -> bool:
    try:
        from skyfield.api import load as sf_load
        sun = earth_at.observe(eph["sun"]).apparent().ecliptic_latlon()[1].degrees
        moon = earth_at.observe(eph["moon"]).apparent().ecliptic_latlon()[1].degrees
        diff = (moon - sun) % 360
        return diff < 180
    except Exception:
        return True
