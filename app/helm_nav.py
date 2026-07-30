"""
helm_nav: nav-station computations for the Helm dashboard.

DISPLAY-SIDE. Reads measured position/instrument samples (from helm.db
via app.helm) and computes derived navigation quantities for the UI:
bearings/distances, cross-track error, route legs, ETA, anchor-watch
drag geometry, and an offline solar/lunar almanac (sunrise/sunset,
twilight, moon phase). None of it is forecast telemetry -- it is either
arithmetic on MEASURED data or standard astronomy -- and none of it is
written to seals or bundles. Predictions that ARE forecast-class
(tides, weather) live in helm_tides and stay off-chain by the same G3
rule.

All angles in degrees on the public API; distances in metres (integer)
and nautical miles (for display). Astronomy uses low-precision NOAA
sunrise/sunset formulae -- good to ~1 minute, entirely offline, no
ephemeris fetch required (the celestial WITNESS still uses DE440s; this
is a nav convenience, kept separate).

ASCII-only. Soli Deo Gloria.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

R_EARTH_M = 6371000.0
M_PER_NM = 1852.0
DEG = math.pi / 180.0


# --------------------------------------------------------------------
# Sailings: distance and bearing
# --------------------------------------------------------------------

def great_circle(lat1, lon1, lat2, lon2):
    """Returns (distance_m, initial_bearing_deg) along the great circle."""
    p1, p2 = lat1 * DEG, lat2 * DEG
    dl = (lon2 - lon1) * DEG
    a = (math.sin((p2 - p1) / 2) ** 2 +
         math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    d = 2 * R_EARTH_M * math.asin(min(1.0, math.sqrt(a)))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    brg = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
    return d, brg


def rhumb_line(lat1, lon1, lat2, lon2):
    """Returns (distance_m, constant_bearing_deg) along the rhumb line --
    the course you actually steer with a fixed heading."""
    p1, p2 = lat1 * DEG, lat2 * DEG
    dphi = p2 - p1
    dlon = (lon2 - lon1) * DEG
    dpsi = math.log(math.tan(math.pi / 4 + p2 / 2) /
                    math.tan(math.pi / 4 + p1 / 2)) if p2 != p1 else 0.0
    q = dphi / dpsi if abs(dpsi) > 1e-12 else math.cos(p1)
    if abs(dlon) > math.pi:
        dlon = dlon - math.copysign(2 * math.pi, dlon)
    d = math.hypot(dphi, q * dlon) * R_EARTH_M
    brg = (math.degrees(math.atan2(dlon, dpsi)) + 360.0) % 360.0
    return d, brg


def cross_track(lat, lon, lat1, lon1, lat2, lon2):
    """Cross-track distance (metres, signed: + right of track) of a point
    from the great-circle path start->end, plus along-track distance."""
    d13, b13 = great_circle(lat1, lon1, lat, lon)
    _, b12 = great_circle(lat1, lon1, lat2, lon2)
    dr = d13 / R_EARTH_M
    xt = math.asin(math.sin(dr) * math.sin((b13 - b12) * DEG)) * R_EARTH_M
    at = math.acos(max(-1.0, min(1.0, math.cos(dr) /
                   math.cos(xt / R_EARTH_M)))) * R_EARTH_M
    return xt, at


def to_nm(metres):
    return metres / M_PER_NM


def fmt_bearing(brg):
    return "{:03.0f}T".format(brg % 360.0)


# --------------------------------------------------------------------
# Route: ordered waypoints -> legs with bearings, distances, ETA
# --------------------------------------------------------------------

def route_legs(waypoints, sog_kn=None):
    """waypoints: list of {name?, lat, lon}. Returns list of leg dicts
    with rhumb bearing/distance (what you steer) and great-circle
    distance (shortest), plus cumulative distance and optional ETA
    minutes if sog_kn (speed over ground, knots) is given."""
    legs = []
    cum_m = 0.0
    for i in range(len(waypoints) - 1):
        a, b = waypoints[i], waypoints[i + 1]
        d_rl, brg_rl = rhumb_line(a["lat"], a["lon"], b["lat"], b["lon"])
        d_gc, _ = great_circle(a["lat"], a["lon"], b["lat"], b["lon"])
        cum_m += d_rl
        leg = {
            "from": a.get("name", "WP{}".format(i + 1)),
            "to": b.get("name", "WP{}".format(i + 2)),
            "bearing_deg": round(brg_rl, 1),
            "dist_nm": round(to_nm(d_rl), 2),
            "gc_dist_nm": round(to_nm(d_gc), 2),
            "cum_nm": round(to_nm(cum_m), 2),
        }
        if sog_kn and sog_kn > 0:
            leg["eta_min"] = int(round(to_nm(d_rl) / sog_kn * 60.0))
        legs.append(leg)
    return legs


def route_summary(waypoints, sog_kn=None):
    legs = route_legs(waypoints, sog_kn)
    total_nm = round(sum(l["dist_nm"] for l in legs), 2)
    out = {"legs": legs, "total_nm": total_nm, "waypoints": len(waypoints)}
    if sog_kn and sog_kn > 0:
        out["eta_total_min"] = int(round(total_nm / sog_kn * 60.0))
    return out


# --------------------------------------------------------------------
# Anchor watch: has the boat dragged beyond a set swing radius?
# --------------------------------------------------------------------

def anchor_watch(anchor_lat, anchor_lon, fix_lat, fix_lon, radius_m):
    """Distance from the anchor set-point and an alarm flag. Measured
    fix in, verdict out -- the operator sets the radius; nothing is
    predicted or sealed."""
    d, brg = great_circle(anchor_lat, anchor_lon, fix_lat, fix_lon)
    return {
        "distance_m": int(round(d)),
        "bearing_deg": round(brg, 1),
        "radius_m": int(radius_m),
        "dragging": d > radius_m,
        "margin_m": int(round(radius_m - d)),
    }


# --------------------------------------------------------------------
# Operator-setting validators (pure; used by the nav routes)
# --------------------------------------------------------------------

VALID_CARDS = ("tide", "instruments", "compass", "almanac", "route",
               "anchor")


def clean_layout(order):
    """Filter a panel-order list to known card ids, de-duplicated,
    preserving the operator's order. Unknown ids are dropped."""
    out = []
    if not isinstance(order, (list, tuple)):
        return out
    for item in order:
        s = str(item)
        if s in VALID_CARDS and s not in out:
            out.append(s)
    return out


def clean_waypoints(wps, strict=False):
    """Validate operator waypoints: list of {name?, lat, lon}. Returns a
    clean list (max 50). In strict mode, raises ValueError on any bad
    entry instead of silently dropping it. No waypoints ship by default;
    the route is empty until the operator supplies these."""
    out = []
    if not isinstance(wps, (list, tuple)):
        if strict and wps:
            raise ValueError("waypoints must be a list")
        return out
    for i, w in enumerate(list(wps)[:50]):
        try:
            lat = float(w["lat"])
            lon = float(w["lon"])
        except Exception:
            if strict:
                raise ValueError("waypoint %d missing lat/lon" % (i + 1))
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            if strict:
                raise ValueError("waypoint %d out of bounds" % (i + 1))
            continue
        name = str(w.get("name", "WP%d" % (i + 1)))[:32]
        out.append({"name": name, "lat": lat, "lon": lon})
    return out


# --------------------------------------------------------------------
# Offline solar/lunar almanac (low-precision NOAA method, ~1 min)
# --------------------------------------------------------------------

def _sun_times(date_utc, lat, lon, zenith_deg):
    """UTC datetimes (rise, set) for a given solar zenith at a location,
    or (None, None) if the sun doesn't cross that altitude that day
    (polar cases / twilight that doesn't end)."""
    N = date_utc.timetuple().tm_yday
    lng_hour = lon / 15.0
    results = []
    for rising in (True, False):
        t = N + ((6 - lng_hour) / 24.0 if rising else (18 - lng_hour) / 24.0)
        M = (0.9856 * t) - 3.289
        L = (M + 1.916 * math.sin(M * DEG) +
             0.020 * math.sin(2 * M * DEG) + 282.634) % 360.0
        RA = (math.degrees(math.atan(0.91764 * math.tan(L * DEG)))) % 360.0
        Lq = (math.floor(L / 90.0)) * 90.0
        RAq = (math.floor(RA / 90.0)) * 90.0
        RA = (RA + (Lq - RAq)) / 15.0
        sinDec = 0.39782 * math.sin(L * DEG)
        cosDec = math.cos(math.asin(sinDec))
        cosH = ((math.cos(zenith_deg * DEG) - sinDec * math.sin(lat * DEG)) /
                (cosDec * math.cos(lat * DEG)))
        if cosH > 1 or cosH < -1:
            results.append(None)
            continue
        H = (360.0 - math.degrees(math.acos(cosH))) if rising \
            else math.degrees(math.acos(cosH))
        H /= 15.0
        T = H + RA - (0.06571 * t) - 6.622
        UT = (T - lng_hour) % 24.0
        hh = int(UT)
        mm = int(round((UT - hh) * 60.0))
        base = datetime(date_utc.year, date_utc.month, date_utc.day,
                        tzinfo=timezone.utc)
        if mm == 60:
            hh, mm = (hh + 1) % 24, 0
        results.append(base + timedelta(hours=hh, minutes=mm))
    return results[0], results[1]


def almanac(date_utc, lat, lon):
    """Sun/moon almanac for a date + position, all offline. Returns
    sunrise/sunset, civil/nautical twilight, and moon phase/illumination.
    Times are unix seconds (int) or None."""
    def _ts(dt):
        return int(dt.timestamp()) if dt else None

    rise, set_ = _sun_times(date_utc, lat, lon, 90.833)      # geometric+refr
    civ_dawn, civ_dusk = _sun_times(date_utc, lat, lon, 96.0)
    naut_dawn, naut_dusk = _sun_times(date_utc, lat, lon, 102.0)

    # Moon phase from synodic age since a known new moon (2000-01-06 18:14 UT)
    known_new = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)
    synodic = 29.530588853
    days = (date_utc.replace(tzinfo=timezone.utc) - known_new).total_seconds() / 86400.0
    age = days % synodic
    frac = age / synodic
    illum = int(round((1 - math.cos(2 * math.pi * frac)) / 2 * 100))
    names = ["New", "Waxing crescent", "First quarter", "Waxing gibbous",
             "Full", "Waning gibbous", "Last quarter", "Waning crescent"]
    phase_name = names[int((frac * 8 + 0.5)) % 8]

    return {
        "date": date_utc.strftime("%Y-%m-%d"),
        "lat": lat, "lon": lon,
        "sunrise": _ts(rise), "sunset": _ts(set_),
        "civil_dawn": _ts(civ_dawn), "civil_dusk": _ts(civ_dusk),
        "nautical_dawn": _ts(naut_dawn), "nautical_dusk": _ts(naut_dusk),
        "moon_age_days": round(age, 1),
        "moon_phase": phase_name,
        "moon_illum_pct": illum,
    }
