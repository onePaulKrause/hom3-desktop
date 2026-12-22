"""
The standalone celestial-witness verifier source.

This string is the executable twin of CELESTIAL_WITNESS_VERIFICATION.md.
It embeds into proof-export packages so a recipient can independently
recompute and check the celestial witness on an event WITHOUT any HOME app
code -- only Python 3.10+, the `skyfield` library, and the DE440s ephemeris
(public, physically-determined reference data).

No app imports. The protocol constants (granularity=60s, precision=4,
DE440s) are inlined here, matching app/celestial_witness.py. If the two
ever diverge, the dual-implementation test (verifier reproduces the
witness) fails -- which is the point.
"""

STANDALONE_CELESTIAL_VERIFIER = r'''#!/usr/bin/env python3
"""
Standalone celestial-witness verifier (no HOME app code required).

Recomputes the celestial witness on an event from its claimed timestamp
(+ latitude if the witness is location-bound) and checks it matches. A
match shows the witness agrees with the claimed time. It does not show
when the event was made: whoever signed can compute the sky for any time,
so this is not evidence against backdating (the Bitcoin anchor is).

Requires: Python 3.10+, `skyfield`, and de440s.bsp (JPL ephemeris) in the
same directory or passed via --ephemeris.

Usage:
    python verify_celestial.py --event event.json [--ephemeris de440s.bsp] [--lat 42.36 --lon -71.06]

event.json is a chain event envelope whose payload contains
"_celestial_witness". Exit 0 = match, 1 = mismatch, 2 = cannot verify.
"""
import argparse, json, sys
from datetime import datetime, timezone

GRANULARITY = 60       # protocol: floor to the minute
PRECISION = 4          # protocol: 4 decimals
PLANETS = ("mercury", "venus", "mars", "jupiter barycenter", "saturn barycenter")
PLABEL = {"mercury": "mercury", "venus": "venus", "mars": "mars",
          "jupiter barycenter": "jupiter", "saturn barycenter": "saturn"}

def rnd(v):
    # Mirror of celestial_witness._round — canonical int scaler.
    # Stored values are scaled ints; recomputed floats scale to the same
    # units; ints pass through. Exact integer comparison, no float drift.
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    return int(round(float(v) * (10 ** PRECISION)))
def floor_min(ts): return (int(ts) // GRANULARITY) * GRANULARITY

def compute_global(ts_unix, eph_path):
    from skyfield.api import load_file, load as sf_load
    rt = floor_min(ts_unix)
    ts = sf_load.timescale(builtin=True)
    t = ts.from_datetime(datetime.fromtimestamp(rt, timezone.utc))
    eph = load_file(eph_path)
    e = eph["earth"].at(t)
    sun = e.observe(eph["sun"]).apparent().ecliptic_latlon()[1].degrees
    moon = e.observe(eph["moon"]).apparent().ecliptic_latlon()[1].degrees
    planets = {}
    for pk in PLANETS:
        try:
            planets[PLABEL[pk]] = rnd(e.observe(eph[pk]).apparent().ecliptic_latlon()[1].degrees)
        except Exception:
            pass
    return {"available": True, "rounded_ts": rt, "sun_ecliptic_lon": rnd(sun),
            "moon_ecliptic_lon": rnd(moon),
            "moon_phase_angle": rnd((moon - sun) % 360.0),
            "planets_ecliptic_lon": planets}

def compute_location(ts_unix, lat, lon, eph_path):
    from skyfield.api import load_file, load as sf_load, wgs84
    rt = floor_min(ts_unix)
    ts = sf_load.timescale(builtin=True)
    t = ts.from_datetime(datetime.fromtimestamp(rt, timezone.utc))
    eph = load_file(eph_path)
    obs = eph["earth"] + wgs84.latlon(lat, lon)
    def aa(b):
        alt, az, _ = obs.at(t).observe(eph[b]).apparent().altaz()
        return rnd(alt.degrees), rnd(az.degrees)
    sa, sz = aa("sun"); ma, mz = aa("moon")
    return {"available": True, "rounded_ts": rt, "sun_alt": sa, "sun_az": sz,
            "moon_alt": ma, "moon_az": mz}

def compare(expected, actual):
    m = []
    if not (expected.get("available") and actual.get("available")):
        return False, ["layer unavailable"]
    for k in ("sun_ecliptic_lon", "moon_ecliptic_lon", "moon_phase_angle",
              "sun_alt", "sun_az", "moon_alt", "moon_az"):
        if k in expected or k in actual:
            ev, av = expected.get(k), actual.get(k)
            if ev is None and av is None: continue
            if ev is None or av is None or rnd(ev) != rnd(av):
                m.append(f"{k}: expected {ev}, got {av}")
    ep = expected.get("planets_ecliptic_lon", {}) or {}
    ap = actual.get("planets_ecliptic_lon", {}) or {}
    for name in set(ep) | set(ap):
        ev, av = ep.get(name), ap.get(name)
        if ev is None or av is None or rnd(ev) != rnd(av):
            m.append(f"planet {name}: expected {ev}, got {av}")
    return len(m) == 0, m

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--event", required=True)
    ap.add_argument("--ephemeris", default="de440s.bsp")
    ap.add_argument("--lat", type=float, default=None)
    ap.add_argument("--lon", type=float, default=None)
    a = ap.parse_args()

    ev = json.loads(open(a.event).read())
    payload = ev.get("payload", ev)
    witness = payload.get("_celestial_witness")
    ts = ev.get("timestamp_unix_seconds") or payload.get("timestamp_unix_seconds")
    if witness is None or ts is None:
        print("[FAIL] event has no _celestial_witness or no timestamp"); return 2
    if not witness.get("global", {}).get("available"):
        print("[WARN] witness global layer was unavailable at signing (skyfield absent then)"); return 2

    try:
        g = compute_global(int(ts), a.ephemeris)
    except Exception as e:
        print(f"[FAIL] cannot recompute (need skyfield + de440s): {e}"); return 2

    gmatch, gm = compare(witness["global"], g)
    print(("[OK]" if gmatch else "[FAIL]") + " global/time layer")
    for x in gm: print("   " + x)

    lmatch = True
    if witness.get("location_bound") and witness.get("location"):
        if a.lat is None or a.lon is None:
            print("[WARN] witness is location-bound; pass --lat/--lon to check it"); lmatch = None
        else:
            l = compute_location(int(ts), a.lat, a.lon, a.ephemeris)
            lmatch, lm = compare(witness["location"], l)
            print(("[OK]" if lmatch else "[FAIL]") + " location layer")
            for x in lm: print("   " + x)

    ok = gmatch and (lmatch is not False)
    print()
    print("CELESTIAL WITNESS: " + ("VERIFIED" if ok else "FAILED"))
    return 0 if ok else 1

if __name__ == "__main__":
    sys.exit(main())
'''
