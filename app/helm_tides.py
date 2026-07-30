"""
helm_tides: offline tidal prediction by harmonic synthesis.

DISPLAY-SIDE ONLY. Tide predictions are forecast-class data and are
NEVER written into batch payloads, seals, or bundles -- Helm's G3
forecast-separation gate treats them exactly like a Layer-02 weather
marker. This module computes tide curves for the nav station UI from
operator-supplied station harmonic constants; nothing here touches
helm.db, the seal spine, or the logbook. A file of constituents in,
a predicted curve out.

Method (standard harmonic prediction, NOAA/IHO convention):

    h(t) = H0 + sum_i  f_i * A_i * cos( w_i * t + (V0+u)_i - g_i )

where for each constituent i:
    A_i        amplitude (metres)         -- from the station table
    g_i        phase lag (degrees)        -- from the station table (epoch)
    w_i        angular speed (deg/hour)   -- known constant per constituent
    f_i        node factor (dimensionless)-- slow lunar-node correction
    (V0+u)_i   equilibrium argument (deg) -- astronomical, per instant
    H0         mean sea level datum offset (metres)

f_i and (V0+u)_i vary only with the 18.6-year lunar node and are
computed here from the classic Schureman node-factor formulae for the
dominant constituents. Speeds w_i are exact. This gives predictions good
to a few centimetres for well-surveyed stations -- the same math a
paper tide table is printed from -- entirely offline.

Station files: data/tides/stations/<id>.json (see stations/README).
No constituents on disk -> no prediction (honest empty), never invented.

Integer discipline: the seal spine forbids floats, but this module is
outside it, so it works in floats internally for accuracy and exposes an
integer-scaled API (millimetres, unix seconds) for anything that might
be logged as an owner's-log NOTE (operator text, not chain telemetry).

ASCII-only. Soli Deo Gloria -- the sea is his, and he made it.
"""
from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta, timezone

STATIONS_DIR = os.environ.get(
    "HOM3_TIDE_STATIONS", os.path.join("data", "tides", "stations"))

DEG = math.pi / 180.0

# Angular speeds (degrees per mean solar hour), IHO/NOAA standard set.
# These are exact constants of the astronomy, not station-specific.
SPEED = {
    "M2": 28.9841042, "S2": 30.0000000, "N2": 28.4397295, "K2": 30.0821373,
    "K1": 15.0410686, "O1": 13.9430356, "P1": 14.9589314, "Q1": 13.3986609,
    "MF": 1.0980331, "MM": 0.5443747, "SSA": 0.0821373,
    "M4": 57.9682084, "MS4": 58.9841042, "MN4": 57.4238337,
    "M6": 86.9523127, "S4": 60.0000000, "2N2": 27.8953548,
    "MU2": 27.9682084, "NU2": 28.5125831, "L2": 29.5284789,
    "T2": 29.9589333, "LAM2": 29.4556253, "S1": 15.0000000,
    "J1": 15.5854433, "M1": 14.4966939, "OO1": 16.1391017,
    "RHO1": 13.4715145, "2Q1": 12.8542862, "SIG1": 12.9271398,
}

# Constituents that carry a strong nodal (node-factor) modulation.
# For the rest we use f=1.0, u=0 -- their nodal terms are negligible for
# a nav-station display (S2, K2 have small ones folded in below).


def _julian_centuries(dt_utc: datetime) -> float:
    # Days since 2000-01-01 12:00 UT (J2000), then Julian centuries.
    j2000 = datetime(2000, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    days = (dt_utc - j2000).total_seconds() / 86400.0
    return days / 36525.0


def _astro(dt_utc: datetime):
    """Mean astronomical longitudes (degrees, mod 360) used for the
    equilibrium argument and node factors: s (moon), h (sun),
    p (lunar perigee), N (ascending node), pp (solar perigee)."""
    T = _julian_centuries(dt_utc)
    s = 218.3164477 + 481267.88123421 * T
    h = 280.4662556 + 36000.76982779 * T
    p = 83.3532465 + 4069.0137287 * T
    N = 125.0445479 - 1934.1362891 * T
    pp = 282.9373409 + 1.7195366 * T
    return tuple(x % 360.0 for x in (s, h, p, N, pp))


def _node_factors(N_deg: float):
    """Node factor f and phase correction u (degrees) for the major
    constituents, Schureman formulae in terms of the ascending node N."""
    N = N_deg * DEG
    cosN, sinN = math.cos(N), math.sin(N)
    cos2N = math.cos(2 * N)
    # O1 / Q1 (and other principal diurnal lunar)
    f_o1 = 1.0089 + 0.1871 * cosN - 0.0147 * cos2N
    u_o1 = (10.80 * sinN - 1.34 * math.sin(2 * N)) if True else 0.0
    # K1
    f_k1 = 1.0060 + 0.1150 * cosN - 0.0088 * cos2N
    u_k1 = -8.86 * sinN + 0.68 * math.sin(2 * N)
    # M2 (and principal semidiurnal lunar N2, 2N2, mu2, nu2 ~ same)
    f_m2 = 1.0004 - 0.0373 * cosN + 0.0002 * cos2N
    u_m2 = -2.14 * sinN
    # K2
    f_k2 = 1.0241 + 0.2863 * cosN + 0.0083 * cos2N
    u_k2 = -17.74 * sinN + 0.68 * math.sin(2 * N)
    # Mf (long period)
    f_mf = 1.0429 + 0.4135 * cosN - 0.0040 * cos2N
    u_mf = -23.74 * sinN + 2.68 * math.sin(2 * N)
    # Mm
    f_mm = 1.0000 - 0.1300 * cosN + 0.0013 * cos2N
    return {
        "M2": (f_m2, u_m2), "N2": (f_m2, u_m2), "2N2": (f_m2, u_m2),
        "MU2": (f_m2, u_m2), "NU2": (f_m2, u_m2), "L2": (f_m2, u_m2),
        "M4": (f_m2 * f_m2, 2 * u_m2), "MN4": (f_m2 * f_m2, 2 * u_m2),
        "MS4": (f_m2, u_m2), "M6": (f_m2 ** 3, 3 * u_m2),
        "O1": (f_o1, u_o1), "Q1": (f_o1, u_o1), "2Q1": (f_o1, u_o1),
        "RHO1": (f_o1, u_o1), "SIG1": (f_o1, u_o1),
        "K1": (f_k1, u_k1), "J1": (f_k1, u_k1), "OO1": (f_k1, u_k1),
        "K2": (f_k2, u_k2), "MF": (f_mf, u_mf), "MM": (f_mm, 0.0),
    }


def _equilibrium_arg(name: str, astro):
    """Equilibrium argument V0 (degrees) at the instant, from the mean
    longitudes, for the supported constituents (Doodson decomposition
    reduced to the common set). Constituents not listed contribute their
    speed-based phase only (V0 approximated by 0 offset) -- acceptable
    for minor terms in a display context."""
    s, h, p, N, pp = astro
    tbl = {
        "M2": 2 * (h - s), "S2": 0.0, "N2": 2 * h - 3 * s + p,
        "K2": 2 * h, "2N2": 2 * h - 4 * s + 2 * p, "MU2": 2 * (h - s) - 2 * s + 2 * h,
        "NU2": 2 * h - 3 * s + p, "L2": 2 * (h - s) - p + 180.0,
        "T2": -h, "S1": 0.0,
        "K1": h + 90.0, "O1": h - 2 * s - 90.0, "P1": -h - 90.0,
        "Q1": h - 3 * s + p - 90.0, "J1": h + s - p + 90.0,
        "M1": h - s + 90.0, "OO1": h + 2 * s + 90.0,
        "M4": 4 * (h - s), "MS4": 2 * (h - s), "MN4": 4 * h - 5 * s + p,
        "M6": 6 * (h - s), "S4": 0.0,
        "MF": 2 * s, "MM": s - p, "SSA": 2 * h,
    }
    return tbl.get(name.upper(), 0.0)


def list_stations():
    """Available station ids (files present), sorted."""
    if not os.path.isdir(STATIONS_DIR):
        return []
    out = []
    for fn in os.listdir(STATIONS_DIR):
        if fn.endswith(".json") and not fn.startswith("_"):
            out.append(fn[:-5])
    return sorted(out)


def load_station(station_id: str):
    """Load a station constituent file. Returns dict or None."""
    p = os.path.join(STATIONS_DIR, str(station_id) + ".json")
    if not os.path.isfile(p):
        return None
    try:
        with open(p, "r", encoding="ascii") as f:
            d = json.load(f)
    except Exception:
        return None
    if not isinstance(d, dict) or "constituents" not in d:
        return None
    return d


def _level_at(station: dict, dt_utc: datetime) -> float:
    """Predicted water level (metres, station datum) at one instant."""
    astro = _astro(dt_utc)
    nf = _node_factors(astro[3])
    T = _julian_centuries(dt_utc)
    # hours since J2000 for the speed*t term
    hours = T * 36525.0 * 24.0
    total = float(station.get("datum_offset_m", 0.0))
    for c in station["constituents"]:
        name = str(c.get("name", "")).upper()
        A = float(c.get("amp_m", 0.0))
        g = float(c.get("phase_deg", 0.0))
        w = SPEED.get(name)
        if w is None or A == 0.0:
            continue
        f, u = nf.get(name, (1.0, 0.0))
        V0 = _equilibrium_arg(name, astro)
        angle = (w * hours + V0 + u - g) * DEG
        total += f * A * math.cos(angle)
    return total


def predict_series(station_id: str, start_utc: datetime, hours: int = 24,
                   step_min: int = 10):
    """Predicted curve: list of (unix_seconds, level_mm_int). Empty list
    if the station is unknown. level in INTEGER millimetres for a clean
    JSON payload; time in integer unix seconds."""
    st = load_station(station_id)
    if st is None:
        return []
    out = []
    steps = int(hours * 60 // step_min) + 1
    for i in range(steps):
        t = start_utc + timedelta(minutes=i * step_min)
        lvl = _level_at(st, t)
        out.append((int(t.timestamp()), int(round(lvl * 1000.0))))
    return out


def extrema(series):
    """High/low waters from a predicted series: list of dicts
    {kind:'H'|'L', ts:int, level_mm:int}. Simple discrete turning-point
    detection on the sampled curve -- adequate at 10-min sampling for a
    nav display; refine step_min for tighter times."""
    out = []
    if len(series) < 3:
        return out
    for i in range(1, len(series) - 1):
        a = series[i - 1][1]
        b = series[i][1]
        c = series[i + 1][1]
        if b >= a and b >= c and not (a == b == c):
            out.append({"kind": "H", "ts": series[i][0], "level_mm": b})
        elif b <= a and b <= c and not (a == b == c):
            out.append({"kind": "L", "ts": series[i][0], "level_mm": b})
    # collapse runs of equal-height plateaus that produced adjacent marks
    dedup = []
    for e in out:
        if dedup and dedup[-1]["kind"] == e["kind"] and \
                e["ts"] - dedup[-1]["ts"] < 3600:
            continue
        dedup.append(e)
    return dedup


def station_meta(station_id: str):
    st = load_station(station_id)
    if st is None:
        return None
    return {
        "id": station_id,
        "name": st.get("name", station_id),
        "lat": st.get("lat"),
        "lon": st.get("lon"),
        "datum": st.get("datum_name", "station datum"),
        "tz": st.get("tz", "UTC"),
        "constituents": len(st.get("constituents", [])),
        "source": st.get("source", "operator-supplied"),
    }
