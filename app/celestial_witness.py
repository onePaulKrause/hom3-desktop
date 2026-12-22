"""
Celestial witness compute — first-principles only.

This is the compute + verification math for the sky record that logbook
entries carry. It does NOT emit and does NOT touch the chain; app/logbook.py
calls it when an entry is signed.

The rules:

FIRST-PRINCIPLES FENCE
  Every value is independently recomputable OFFLINE from (timestamp [+ lat
  for the location layer]) using Skyfield + DE440s. NO weather, NO observed
  data, NO fetch. A witness, not a service.

DISCLOSURE DEFAULT (minimal-disclosure, same discipline as the per-record
nonce and the EXIF flag)
  - DEFAULT global/time-binding layer: latitude-INDEPENDENT values for the
    claimed minute, without revealing location -- moon phase angle, sun +
    planet ecliptic longitudes. Recomputable from timestamp ALONE, by
    anyone, the signer included: they show the values agree with the
    claimed time, not when the entry was made.
  - OPT-IN location-binding layer: latitude-SPECIFIC values that bind
    "this happened HERE" and DO disclose latitude -- sun/moon altitude +
    azimuth at the observer. Requires a real latitude; UNAVAILABLE when
    location is unset (never bind against a placeholder).
  Default = global only. Location layer added per-event only when the
  operator wants location-binding and accepts the disclosure.

DETERMINISM (catches A/B/C)
  A. Time granularity: the witness is computed for the timestamp ROUNDED
     DOWN to the minute. Signer and verifier round identically; exact match
     required. (The sky doesn't move appreciably in a minute.) The witness is
     a function of the claimed time, so whoever signs can compute it for any
     time they choose: it is not tamper evidence and it does not catch
     backdating. When an entry existed comes from the hash chain and the
     OTS/Bitcoin anchor.
  B. Value precision: values stored rounded to WITNESS_PRECISION decimals,
     well within cross-Skyfield-version stability; match required at that
     precision. The verification doc states the ephemeris (DE440s) and
     precision needed to reproduce.
  C. Caching: the value is computed at the minute granularity and cached,
     so events within a minute reuse the cached value -- the cached value
     IS the protocol value, so signer and verifier agree by construction
     (and it removes per-event Skyfield latency on the signing path).
"""
from __future__ import annotations

import threading
from typing import Any


# ---- Locked protocol constants (documented decisions; do not drift) ----
WITNESS_TIME_GRANULARITY_SECONDS = 60      # catch A: round down to the minute
WITNESS_PRECISION = 4                       # catch B: decimal places, cross-version-stable
WITNESS_EPHEMERIS = "DE440s"                # named reference data (verification doc)
WITNESS_FORMAT_VERSION = "1"

# Planets in the global layer (ecliptic longitude -- latitude-independent).
_GLOBAL_PLANETS = ("mercury", "venus", "mars", "jupiter barycenter", "saturn barycenter")
_PLANET_LABELS = {
    "mercury": "mercury", "venus": "venus", "mars": "mars",
    "jupiter barycenter": "jupiter", "saturn barycenter": "saturn",
}

# catch C: minute-granularity cache. Keyed by (rounded_ts) for the global
# layer and (rounded_ts, lat_centideg) for the location layer.
_cache_lock = threading.Lock()
_global_cache: dict[int, dict] = {}
_location_cache: dict[tuple, dict] = {}
_CACHE_MAX = 256


def round_timestamp(unix_seconds: int) -> int:
    """catch A: floor the timestamp to the minute. Signer and verifier both
    call this; the witness is computed for the rounded value."""
    return (int(unix_seconds) // WITNESS_TIME_GRANULARITY_SECONDS) * WITNESS_TIME_GRANULARITY_SECONDS


def _round(v) -> int:
    """catch B + canonical form: the Logbook's v0.1 canonical
    encoding forbids floats by design (float bit-drift breaks deterministic
    verification). Angles are therefore stored as SCALED INTEGERS at
    WITNESS_PRECISION decimals (10^4 = tenth-milli-degree units), exactly
    as the encoder's own error message prescribes ("convert to integer at
    the boundary"). This function is the single scaler used by BOTH
    storage and comparison: already-scaled ints pass through unchanged,
    raw float degrees get scaled — so stored-vs-recomputed comparison is
    exact integer equality, and legacy float-bearing events (if any)
    still verify through the same path."""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    return int(round(float(v) * (10 ** WITNESS_PRECISION)))


def _skyfield_available() -> bool:
    try:
        import skyfield  # noqa
        from app import celestial
        return celestial.ephemeris_path().exists()
    except Exception:
        return False


def _load_eph():
    from skyfield.api import load as sf_load
    from app import celestial
    ts = sf_load.timescale(builtin=True)  # Builtin, never download
    eph = celestial.ephemeris()           # Opened once, shared (was opened per call)
    return ts, eph


def compute_global_layer(timestamp_unix: int) -> dict[str, Any]:
    """DEFAULT layer: latitude-INDEPENDENT, time-binding. Recomputable from
    timestamp alone, by anyone: it shows agreement with the claimed time,
    not when the entry was made. Discloses no location.

    Returns {available, ...values} -- values rounded to WITNESS_PRECISION,
    computed for the minute-rounded timestamp.
    """
    rt = round_timestamp(timestamp_unix)
    with _cache_lock:
        if rt in _global_cache:
            return _global_cache[rt]

    if not _skyfield_available():
        return {"available": False, "reason": "skyfield_or_ephemeris_unavailable"}

    try:
        from datetime import datetime, timezone
        ts, eph = _load_eph()
        t = ts.from_datetime(datetime.fromtimestamp(rt, timezone.utc))
        earth = eph["earth"]
        e = earth.at(t)

        sun_lon = e.observe(eph["sun"]).apparent().ecliptic_latlon()[1].degrees
        moon_lon = e.observe(eph["moon"]).apparent().ecliptic_latlon()[1].degrees
        # moon phase angle = elongation moon-sun in ecliptic longitude
        phase_angle = (moon_lon - sun_lon) % 360.0

        planets = {}
        for pk in _GLOBAL_PLANETS:
            try:
                lon = e.observe(eph[pk]).apparent().ecliptic_latlon()[1].degrees
                planets[_PLANET_LABELS[pk]] = _round(lon)
            except Exception:
                continue

        layer = {
            "available": True,
            "rounded_ts": rt,
            "sun_ecliptic_lon": _round(sun_lon),
            "moon_ecliptic_lon": _round(moon_lon),
            "moon_phase_angle": _round(phase_angle),
            "planets_ecliptic_lon": planets,
        }
        with _cache_lock:
            if len(_global_cache) > _CACHE_MAX:
                _global_cache.clear()
            _global_cache[rt] = layer
        return layer
    except Exception as exc:
        return {"available": False, "reason": f"compute_error: {type(exc).__name__}"}


def compute_location_layer(timestamp_unix: int, lat_deg: float, lon_deg: float) -> dict[str, Any]:
    """OPT-IN layer: latitude-SPECIFIC, location-binding. Discloses latitude.
    Requires a real latitude -- callers must NOT pass a placeholder.

    Returns {available, ...values} for the minute-rounded timestamp.
    """
    rt = round_timestamp(timestamp_unix)
    key = (rt, round(lat_deg, 2), round(lon_deg, 2))
    with _cache_lock:
        if key in _location_cache:
            return _location_cache[key]

    if not _skyfield_available():
        return {"available": False, "reason": "skyfield_or_ephemeris_unavailable"}

    try:
        from datetime import datetime, timezone
        from skyfield.api import wgs84
        ts, eph = _load_eph()
        t = ts.from_datetime(datetime.fromtimestamp(rt, timezone.utc))
        observer = eph["earth"] + wgs84.latlon(lat_deg, lon_deg)

        def altaz(body):
            alt, az, _ = observer.at(t).observe(eph[body]).apparent().altaz()
            return _round(alt.degrees), _round(az.degrees)

        sun_alt, sun_az = altaz("sun")
        moon_alt, moon_az = altaz("moon")
        layer = {
            "available": True,
            "rounded_ts": rt,
            "sun_alt": sun_alt, "sun_az": sun_az,
            "moon_alt": moon_alt, "moon_az": moon_az,
        }
        with _cache_lock:
            if len(_location_cache) > _CACHE_MAX:
                _location_cache.clear()
            _location_cache[key] = layer
        return layer
    except Exception as exc:
        return {"available": False, "reason": f"compute_error: {type(exc).__name__}"}


def compute_witness(timestamp_unix: int, *, location_bind: bool = False,
                    lat_deg: float | None = None, lon_deg: float | None = None,
                    is_placeholder: bool = False) -> dict[str, Any]:
    """Assemble the witness signature for an event timestamp.

    Default: global (time-binding) layer only -- no location disclosure.
    location_bind=True adds the location layer, but ONLY if a real latitude
    is supplied and is_placeholder is False. Never binds against a
    placeholder latitude, as if it were real.

    The witness dict is what gets embedded in the event payload
    and recomputed by the verifier.
    """
    witness: dict[str, Any] = {
        "format_version": WITNESS_FORMAT_VERSION,
        "ephemeris": WITNESS_EPHEMERIS,
        "granularity_seconds": WITNESS_TIME_GRANULARITY_SECONDS,
        "precision": WITNESS_PRECISION,
        "rounded_ts": round_timestamp(timestamp_unix),
        "global": compute_global_layer(timestamp_unix),
        "location": None,
        "location_bound": False,
    }
    if location_bind:
        if is_placeholder or lat_deg is None or lon_deg is None:
            witness["location_binding_skipped"] = "no real latitude (placeholder or unset)"
        else:
            loc = compute_location_layer(timestamp_unix, lat_deg, lon_deg)
            if loc.get("available"):
                witness["location"] = loc
                witness["location_bound"] = True
            else:
                witness["location_binding_skipped"] = loc.get("reason", "unavailable")
    return witness


# ---- Verification path (independent recompute + compare at precision) ----

def _compare_layers(expected: dict, actual: dict) -> tuple[bool, list]:
    """Pure comparison of two layer dicts at WITNESS_PRECISION. Returns
    (match, mismatches). Numeric values must match exactly at the stored
    precision (catch B). Testable without Skyfield -- this is the logic
    that makes verification deterministic."""
    mismatches = []
    if not (expected.get("available") and actual.get("available")):
        return False, ["layer unavailable on one side"]
    keys = ("sun_ecliptic_lon", "moon_ecliptic_lon", "moon_phase_angle",
            "sun_alt", "sun_az", "moon_alt", "moon_az")
    for k in keys:
        if k in expected or k in actual:
            ev, av = expected.get(k), actual.get(k)
            if ev is None and av is None:
                continue
            if ev is None or av is None or _round(ev) != _round(av):
                mismatches.append(f"{k}: expected {ev}, got {av}")
    # planets
    ep = expected.get("planets_ecliptic_lon", {}) or {}
    ap = actual.get("planets_ecliptic_lon", {}) or {}
    for name in set(ep) | set(ap):
        ev, av = ep.get(name), ap.get(name)
        if ev is None or av is None or _round(ev) != _round(av):
            mismatches.append(f"planet {name}: expected {ev}, got {av}")
    return (len(mismatches) == 0), mismatches


def verify_witness(witness: dict, claimed_timestamp_unix: int, *,
                   lat_deg: float | None = None, lon_deg: float | None = None) -> dict[str, Any]:
    """Recompute the witness from the CLAIMED timestamp (+ latitude if the
    witness is location-bound) and compare. Match = the witness agrees with
    the claimed time(/place); it does not show the event happened then, as
    the signer can compute it for any time. Mismatch = the time or the
    witness changed after it was computed, or another ephemeris.

    Returns {ok, global_match, location_match, mismatches, reason}.
    The recompute uses the same protocol rounding/precision, so a
    legitimate event matches by construction (catch A/B/C).
    """
    g_expected = witness.get("global", {})
    g_actual = compute_global_layer(claimed_timestamp_unix)
    if not g_actual.get("available"):
        return {"ok": False, "reason": "verifier cannot recompute (skyfield/ephemeris absent)",
                "global_match": None, "location_match": None, "mismatches": []}
    g_match, g_mismatches = _compare_layers(g_expected, g_actual)

    loc_match = None
    loc_mismatches = []
    if witness.get("location_bound") and witness.get("location"):
        if lat_deg is None or lon_deg is None:
            loc_match = None
            loc_mismatches = ["witness is location-bound but no latitude supplied to verify"]
        else:
            l_actual = compute_location_layer(claimed_timestamp_unix, lat_deg, lon_deg)
            loc_match, loc_mismatches = _compare_layers(witness["location"], l_actual)

    ok = g_match and (loc_match is not False)
    return {
        "ok": bool(ok),
        "global_match": g_match,
        "location_match": loc_match,
        "mismatches": g_mismatches + loc_mismatches,
    }


def clear_caches() -> None:
    """Test/maintenance helper -- clear the minute caches."""
    with _cache_lock:
        _global_cache.clear()
        _location_cache.clear()


def corpus_path():
    """Resolve the frozen corpus location. Prefer data/ (which the
    install never overwrites -- it's excluded from ship zips), falling back
    to docs/ (where the generator historically wrote it). This means the
    frozen oracle SURVIVES installs by construction -- no copy ritual.
    A docs/ copy is still honored for back-compat.
    """
    import os
    from pathlib import Path
    data_dir = os.environ.get("LLM_OPS_DATA_DIR")
    base = Path(data_dir) if data_dir else Path("data")
    data_corpus = base / "celestial_corpus_v1.json"
    if data_corpus.exists():
        return data_corpus
    docs_corpus = Path("docs") / "celestial_corpus_v1.json"
    if docs_corpus.exists():
        return docs_corpus
    # default target for generation: data/ (survives installs)
    return data_corpus
