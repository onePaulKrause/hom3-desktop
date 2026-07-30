"""
helm_nav_routes: nav-station endpoints for the Helm dashboard (v3w).

Registered automatically by the v3w wire step (app/helm_nav_wire.py).
Serves the nav panel's JSON and handles anchor-watch, route, station,
and panel-layout settings.

Separation invariant (Helm G3): everything predictive served here --
tide curves, almanac -- is computed on the fly and returned for DISPLAY
only. None of it is written to helm.db, seals, or bundles. The measured
instrument block is read from the latest helm.db sample (whatever the
seal spine already recorded); this module never writes telemetry. The
only state it persists is operator settings -- chosen tide station,
route waypoints, anchor set-point, and panel order -- in a small sidecar
(data/helm_nav.json), which is operator-private and not chain data.

PRIVACY: no route, port, vessel, or station identifiers ship in this
module. The route is empty until the operator sets waypoints (POST
/helm/nav/route or edit the sidecar); stations come from the operator's
files in data/tides/stations/. Keep the sidecar and station files out of
builds and notes.

ASCII-only. No new dependencies.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import helm_nav as nav
from app import helm_tides as tides

router = APIRouter()

NAV_STATE = os.environ.get("HOM3_HELM_NAV", os.path.join("data", "helm_nav.json"))


def _load_sidecar() -> dict:
    try:
        with open(NAV_STATE, "r", encoding="ascii") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_sidecar(d: dict) -> None:
    os.makedirs(os.path.dirname(NAV_STATE) or ".", exist_ok=True)
    tmp = NAV_STATE + ".tmp"
    with open(tmp, "w", encoding="ascii") as f:
        json.dump(d, f, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    os.replace(tmp, NAV_STATE)


def _latest_measured():
    """Latest measured instrument sample from helm.db. Returns a dict of
    display fields, or a safe empty set if Helm has no data yet. Reads
    only; never writes. The exact accessor depends on app.helm's API --
    this tries the documented ones and degrades gracefully."""
    try:
        from app import helm  # type: ignore
        s = None
        for attr in ("latest_sample", "current_sample", "last_sample"):
            fn = getattr(helm, attr, None)
            if callable(fn):
                s = fn()
                break
        if not s:
            return {}, None

        def g(*keys):
            for k in keys:
                if k in s and s[k] is not None:
                    return s[k]
            return None

        def scaled(v, div):
            return round(v / div, 1) if isinstance(v, (int, float)) else None

        lat = g("lat_ud", "lat_udeg")
        lon = g("lon_ud", "lon_udeg")
        pos = None
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            pos = _fmt_pos(lat / 1e6, lon / 1e6)
        out = {
            "sog_kn": scaled(g("sog_ckn", "sog_cknots"), 100),
            "cog_deg": scaled(g("cog_cdeg"), 100),
            "sow_kn": scaled(g("sow_ckn"), 100),
            "depth_m": scaled(g("depth_cm"), 100),
            "wind_kn": scaled(g("wind_ckn"), 100),
            "wind_dir_deg": scaled(g("wind_dir_cdeg"), 100),
            "water_temp_c": scaled(g("water_cdegc"), 100),
            "position": pos,
        }
        ts = g("ts", "t")
        return out, (lat, lon, ts)
    except Exception:
        pass
    from app.helm_nav_db import latest_from_db
    return latest_from_db(_fmt_pos)





def _fmt_pos(lat, lon):
    def one(v, pos, neg):
        h = pos if v >= 0 else neg
        v = abs(v)
        d = int(v)
        m = (v - d) * 60.0
        return "{:02d} {:04.1f}{}".format(d, m, h)
    return one(lat, "N", "S") + " " + one(lon, "E", "W")


def _tz_offset(station_meta):
    """Display offset in hours: station file's utc_offset (int) if given,
    else 0. No regional defaults ship."""
    if station_meta and isinstance(station_meta.get("utc_offset"), int):
        return station_meta["utc_offset"]
    return 0


@router.get("/helm/nav/state")
async def nav_state(request: Request, station: str = ""):
    side = _load_sidecar()
    now = datetime.now(timezone.utc)

    measured, fix = _latest_measured()

    # tide station: query param, else sidecar, else first available
    st_id = station or side.get("station")
    if not st_id:
        avail = tides.list_stations()
        st_id = avail[0] if avail else None
    st_meta = tides.station_meta(st_id) if st_id else None
    series = tides.predict_series(st_id, now.replace(hour=0, minute=0,
                                  second=0, microsecond=0), hours=24,
                                  step_min=10) if st_id else []
    ex = tides.extrema(series) if series else []

    # position for almanac/anchor: measured fix if present, else station,
    # else the null island fallback (0,0) -- purely so the almanac math
    # has a coordinate; it is labeled PREDICTED either way
    if fix and isinstance(fix[0], (int, float)):
        plat, plon = fix[0] / 1e6, fix[1] / 1e6
    elif st_meta and isinstance(st_meta.get("lat"), (int, float)):
        plat, plon = st_meta["lat"], st_meta["lon"]
    else:
        plat, plon = 0.0, 0.0

    alm = nav.almanac(now, plat, plon)

    # route: operator-set only; empty until waypoints are supplied
    route_wps = nav.clean_waypoints(side.get("route") or [])
    sog = measured.get("sog_kn")
    route = nav.route_summary(route_wps, sog_kn=sog if sog else None)

    # anchor watch against measured fix
    anchor = {"set": False}
    a = side.get("anchor")
    if a and fix and isinstance(fix[0], (int, float)):
        aw = nav.anchor_watch(a["lat"], a["lon"], fix[0] / 1e6, fix[1] / 1e6,
                              a.get("radius_m", 50))
        aw["set"] = True
        anchor = aw
    elif a:
        anchor = {"set": True, "distance_m": 0, "radius_m": a.get("radius_m", 50),
                  "dragging": False, "margin_m": a.get("radius_m", 50)}

    return {
        "now_ts": int(now.timestamp()),
        "tz_offset": _tz_offset(st_meta),
        "station": st_id,
        "station_name": (st_meta or {}).get("name") if st_meta else None,
        "stations": tides.list_stations(),
        "instruments": measured,
        "tide_series": series,
        "tide_extrema": ex,
        "almanac": alm,
        "route": route,
        "anchor": anchor,
        "layout": nav.clean_layout(side.get("layout") or []),
    }


@router.post("/helm/nav/anchor/set")
async def anchor_set(request: Request):
    """Set the anchor watch at the current measured fix. Operator setting;
    not chain data."""
    _, fix = _latest_measured()
    if not (fix and isinstance(fix[0], (int, float))):
        return JSONResponse(
            {"ok": False, "error": "no measured fix to set anchor"},
            status_code=400)
    try:
        body = await request.json()
    except Exception:
        body = {}
    radius = int(body.get("radius_m", 50))
    side = _load_sidecar()
    side["anchor"] = {"lat": fix[0] / 1e6, "lon": fix[1] / 1e6,
                      "radius_m": radius, "set_ts": int(datetime.now(
                          timezone.utc).timestamp())}
    _save_sidecar(side)
    return {"ok": True, "anchor": side["anchor"]}


@router.post("/helm/nav/anchor/clear")
async def anchor_clear(request: Request):
    side = _load_sidecar()
    side.pop("anchor", None)
    _save_sidecar(side)
    return {"ok": True}


@router.post("/helm/nav/station")
async def set_station(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    st = str(body.get("station", ""))
    if st and st not in tides.list_stations():
        return JSONResponse({"ok": False, "error": "unknown station"},
                            status_code=400)
    side = _load_sidecar()
    side["station"] = st
    _save_sidecar(side)
    return {"ok": True, "station": st}


@router.post("/helm/nav/route")
async def set_route(request: Request):
    """Set the active route waypoints: {"waypoints":[{name,lat,lon},...]}.
    Operator setting stored in the sidecar; nothing ships pre-filled."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    try:
        wps = nav.clean_waypoints(body.get("waypoints", []), strict=True)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    side = _load_sidecar()
    if wps:
        side["route"] = wps
    else:
        side.pop("route", None)
    _save_sidecar(side)
    return {"ok": True, "waypoints": len(wps)}


@router.post("/helm/nav/layout")
async def set_layout(request: Request):
    """Persist the operator's panel order (movable cards)."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    order = nav.clean_layout(body.get("order", []))
    side = _load_sidecar()
    if order:
        side["layout"] = order
    else:
        side.pop("layout", None)
    _save_sidecar(side)
    return {"ok": True, "order": order}
