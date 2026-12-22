"""
helm: the ship's log and nav-station dashboard. The logbook goes to sea.

A voyage IS a chain of signed segment seals: minute-batched telemetry is
content-addressed in a sidecar store, each segment commits a Merkle root
of its batches onto the operator's Ed25519 logbook chain, and each seal
carries a POSITION-BOUND celestial witness (the sky over the claimed fix
at the claimed time). Seals chain seal-to-seal so a voyage survives
extraction: the bundle is self-verifying without the database.

Three winds, architecturally separate (AZ.MRV+ discipline):
  Layer 01 FUEL     - vessel-measured wind. Sealed. In the bundle.
  Layer 02 ROUTING  - forecast wind. helm_forecast table ONLY, marker-
                      tagged FORECAST-LAYER02; the standalone verifier
                      scans every bundle byte and FAILS if it appears.
  Layer 03 ARCHIVE  - corridor climatology. Accumulates from seals.

v1 is the reference-implementation harness: a deterministic synthetic
replay of the PORT-A -> PORT-B corridor leg (structured test
scenario, declared as such in the manifest -- never passed off as an
operational artifact). It reads no live instruments; the batches and
seals do not depend on where the readings come from.

Claims discipline: tamper-evident, not tamper-proof. The ZeroFF verdict
is OPERATOR-COMPUTED and verifier-adjudicated. ASCII-only.
Soli Deo Gloria -- He made the sea, and His hands formed the dry land.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import time
import zipfile
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants / scaling (chain payloads are INT-ONLY per canonical v0.1)
# ---------------------------------------------------------------------------

KIND_VOYAGE = "voyage/v1"          # ev=open|close
KIND_SEAL = "voyage_seal/v1"       # system-emitted segment seal
KIND_LOG = "helm_log/v1"           # owner's log entry (manual + auto)
KIND_CARGO = "cargo/v1"            # ev=bind
KIND_BREAK = "chain_break/v1"      # ev=open|clear
HELM_KINDS = (KIND_VOYAGE, KIND_SEAL, KIND_LOG, KIND_CARGO, KIND_BREAK)

E6 = 1_000_000    # degrees -> microdegrees
E2 = 100          # knots/degC/volts -> centi
E1 = 10           # coarse angles/baro -> deci
BP = 10_000       # ratios -> basis points

GENESIS_SEAL = "0" * 64
FORECAST_MARKER = "FORECAST-LAYER02"   # must NEVER appear in a bundle

SEAL_MAX_MINUTES = 60                  # seal at least hourly underway
BATT_WH = 28_800                       # 48V 600Ah house bank

# Corridor: PORT-A (BGI) -> PORT-B (DOM). ~165 nm rhumb-ish.
BGI = (13_098_000, -59_616_000)        # microdegrees
DOM = (15_301_000, -61_387_000)
ROUTE_NM_E1 = 1_650                    # deci-nautical-miles

SCENARIOS = ("trade_run", "squall_break", "low_wind")

# Commodity-class envelopes (centi-degC). Tolerance values are HARNESS
# PLACEHOLDERS for the test scenarios -- production values are sourced
# from the food-control counterpart, never invented here.
ENVELOPES: dict[str, dict[str, int]] = {
    "ambient": {"lo_c_e2": 0,    "hi_c_e2": 3500, "max_excursion_min": 240,
                "budget_cdeg_min": 60_000},
    "cool":    {"lo_c_e2": 800,  "hi_c_e2": 1400, "max_excursion_min": 90,
                "budget_cdeg_min": 18_000},
    "cold":    {"lo_c_e2": 0,    "hi_c_e2": 500,  "max_excursion_min": 45,
                "budget_cdeg_min": 9_000},
}

DEMO_PALLETS = (
    ("PLT-AMB1", "breadfruit", "ambient"),
    ("PLT-COOL1", "mangoes", "cool"),
    ("PLT-COLD1", "fresh fish", "cold"),
)


class HelmError(Exception):
    pass


# ---------------------------------------------------------------------------
# Sidecar store (data/helm.db) -- raw batches, seals index, replay cursor
# ---------------------------------------------------------------------------

def _db_path() -> Path:
    from app.config import DATA_DIR
    return DATA_DIR / "helm.db"


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(str(_db_path()), check_same_thread=False, timeout=15.0)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=15000")
    _init(c)
    return c


def _init(c: sqlite3.Connection) -> None:
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS helm_voyages(
            id TEXT PRIMARY KEY, name TEXT, scenario TEXT, seed INTEGER,
            opened_unix INTEGER, closed_unix INTEGER, status TEXT,
            open_eid INTEGER, close_eid INTEGER, totals_json TEXT);
        CREATE TABLE IF NOT EXISTS helm_batches(
            id INTEGER PRIMARY KEY AUTOINCREMENT, voyage TEXT, source TEXT,
            t INTEGER, body TEXT, sha TEXT);
        CREATE INDEX IF NOT EXISTS ix_hb_vt ON helm_batches(voyage, t);
        CREATE TABLE IF NOT EXISTS helm_seals(
            id INTEGER PRIMARY KEY AUTOINCREMENT, voyage TEXT, seq INTEGER,
            t0 INTEGER, t1 INTEGER, state TEXT, lat_e6 INTEGER, lon_e6 INTEGER,
            merkle_root TEXT, prev_seal_hash TEXT, seal_hash TEXT,
            n_batches INTEGER, eid INTEGER, witness_bound INTEGER);
        CREATE TABLE IF NOT EXISTS helm_pallets(
            pid TEXT, voyage TEXT, commodity TEXT, klass TEXT,
            phyto_sha TEXT, bind_eid INTEGER, status TEXT,
            excursion_min INTEGER DEFAULT 0, budget_used INTEGER DEFAULT 0,
            PRIMARY KEY (pid, voyage));
        CREATE TABLE IF NOT EXISTS helm_breaks(
            id INTEGER PRIMARY KEY AUTOINCREMENT, voyage TEXT, pid TEXT,
            opened_t INTEGER, cleared_t INTEGER, worst_c_e2 INTEGER,
            open_eid INTEGER, clear_eid INTEGER);
        CREATE TABLE IF NOT EXISTS helm_logents(
            id INTEGER PRIMARY KEY AUTOINCREMENT, voyage TEXT, t INTEGER,
            author TEXT, category TEXT, body TEXT, auto INTEGER, eid INTEGER);
        CREATE TABLE IF NOT EXISTS helm_forecast(
            id INTEGER PRIMARY KEY AUTOINCREMENT, voyage TEXT, t INTEGER,
            wind_kn_e2 INTEGER, dir_e1 INTEGER, src TEXT);
        CREATE TABLE IF NOT EXISTS helm_replay(
            voyage TEXT PRIMARY KEY, sim_t INTEGER, running INTEGER,
            speed INTEGER, last_wall REAL, dist_e1 INTEGER, phase TEXT,
            pause_reason TEXT);
        """
    )
    c.commit()


# ---------------------------------------------------------------------------
# Chain emit (int-only guard + hard-fail on locked office)
# ---------------------------------------------------------------------------

def _ints_only(v: Any, path: str = "$") -> None:
    if isinstance(v, bool) or v is None or isinstance(v, (int, str)):
        return
    if isinstance(v, float):
        raise HelmError("float in chain payload at " + path)
    if isinstance(v, dict):
        for k, x in v.items():
            _ints_only(x, path + "." + str(k))
        return
    if isinstance(v, (list, tuple)):
        for i, x in enumerate(v):
            _ints_only(x, path + "[" + str(i) + "]")
        return
    raise HelmError("non-canonical type in chain payload at " + path)


def _emit(kind: str, payload: dict[str, Any]) -> int:
    _ints_only(payload)
    from app import ops_chain
    eid = ops_chain.emit(kind, payload)
    if eid is None:
        raise HelmError("chain emit skipped (office locked or db error)")
    return eid


# ---------------------------------------------------------------------------
# Deterministic scenario engine (structured test data, declared as such)
# ---------------------------------------------------------------------------

def _rng(seed: int, t_min: int, salt: int) -> int:
    """Deterministic 0..9999 noise from (seed, minute, salt)."""
    h = hashlib.sha256(("%d|%d|%d" % (seed, t_min, salt)).encode()).digest()
    return int.from_bytes(h[:4], "big") % 10_000


def _wind_kn_e2(scn: str, seed: int, m: int) -> int:
    base = 1_600 + ((_rng(seed, m // 30, 1) - 5_000) // 12)   # trades ~16kn
    swing = ((m % 240) - 120)                                  # slow 4h swing
    w = base + swing
    if scn == "squall_break" and 300 <= m <= 360:
        w += 1_400 + (_rng(seed, m, 2) // 25)                  # gusts to ~32kn
    if scn == "low_wind" and 200 <= m <= 500:
        w -= 900
    return max(300, w)


def _wind_dir_e1(seed: int, m: int) -> int:
    return (700 + ((_rng(seed, m // 60, 3) - 5_000) // 250)) % 3_600  # ~070T


def _sog_kn_e2(scn: str, seed: int, m: int, wind_e2: int) -> int:
    s = min(950, (wind_e2 * 45) // 100) + ((_rng(seed, m, 4) - 5_000) // 40)
    return max(150, s)


def _solar_w(m: int) -> int:
    # depart 06:00 local; crude daylight curve, peak 900 W midday
    hour_frac = ((m + 360) % 1440) / 1440.0
    import math
    v = math.sin(hour_frac * math.pi * 2 - math.pi / 2)
    return max(0, int(v * 900))


def _pallet_temp_e2(klass: str, scn: str, seed: int, m: int) -> int:
    env = ENVELOPES[klass]
    mid = (env["lo_c_e2"] + env["hi_c_e2"]) // 2
    n = (_rng(seed, m, 7) - 5_000) // 60
    t = mid + n
    if klass == "ambient":
        t = 2_800 + n  # tropical hold
    if scn == "squall_break" and klass == "cold" and 305 <= m <= 380:
        t = 500 + min(650, (m - 305) * 18)  # reefer trips in the squall
    return t


def _fix_at(dist_e1: int) -> tuple[int, int]:
    f = min(1.0, dist_e1 / ROUTE_NM_E1)
    lat = int(BGI[0] + (DOM[0] - BGI[0]) * f)
    lon = int(BGI[1] + (DOM[1] - BGI[1]) * f)
    return lat, lon


# ---------------------------------------------------------------------------
# Voyage lifecycle
# ---------------------------------------------------------------------------

def open_voyage(name: str, scenario: str = "trade_run") -> dict[str, Any]:
    from app import ops_chain
    if not ops_chain.is_unlocked():
        raise HelmError("unlock the office to open a voyage")
    if scenario not in SCENARIOS:
        raise HelmError("unknown scenario")
    name = (name or "").strip()[:48] or "reference passage"
    c = _conn()
    try:
        live = c.execute(
            "SELECT id FROM helm_voyages WHERE status='open'").fetchone()
        if live:
            raise HelmError("a voyage is already open: " + live["id"])
        vid = "vyg-" + os.urandom(4).hex()
        seed = int.from_bytes(hashlib.sha256(vid.encode()).digest()[:4], "big")
        now = int(time.time())
        eid = _emit(KIND_VOYAGE, {
            "ev": "open", "voyage": vid, "name": name, "scenario": scenario,
            "vessel": "SCHOONER VESSEL (reference harness)",
            "input": "structured-test-scenario synthetic replay",
            "origin": "PORT-A BGI", "dest": "PORT-B DOM",
            "route_nm_e1": ROUTE_NM_E1, "opened_unix": now,
        })
        c.execute(
            "INSERT INTO helm_voyages(id,name,scenario,seed,opened_unix,"
            "status,open_eid) VALUES(?,?,?,?,?,?,?)",
            (vid, name, scenario, seed, now, "open", eid))
        c.execute(
            "INSERT INTO helm_replay(voyage,sim_t,running,speed,last_wall,"
            "dist_e1,phase,pause_reason) VALUES(?,?,?,?,?,?,?,?)",
            (vid, 0, 0, 60, time.time(), 0, "moored", ""))
        _seed_forecast(c, vid, seed)
        c.commit()
        _bind_demo_pallets(c, vid, now)
        _log(c, vid, now, "system", "voyage",
             "Voyage opened at PORT-A. Scenario: " + scenario +
             " (synthetic replay -- structured test data).", auto=True)
        c.commit()
        return {"voyage": vid, "eid": eid}
    finally:
        c.close()


def _seed_forecast(c: sqlite3.Connection, vid: str, seed: int) -> None:
    """Layer-02 routing forecast. NEVER sealed; marker-tagged so the
    verifier can prove absence from bundles at the byte level."""
    for h in range(48):
        c.execute(
            "INSERT INTO helm_forecast(voyage,t,wind_kn_e2,dir_e1,src)"
            " VALUES(?,?,?,?,?)",
            (vid, h * 3600,
             1_500 + ((_rng(seed, h, 91) - 5_000) // 8),
             (650 + (_rng(seed, h, 92) % 200)) % 3600,
             FORECAST_MARKER))


def _bind_demo_pallets(c: sqlite3.Connection, vid: str, now: int) -> None:
    for pid, commodity, klass in DEMO_PALLETS:
        phyto = _phyto_doc(vid, pid, commodity)
        sha = hashlib.sha256(phyto).hexdigest()
        eid = _emit(KIND_CARGO, {
            "ev": "bind", "voyage": vid, "pallet": pid,
            "commodity": commodity, "klass": klass,
            "envelope": ENVELOPES[klass], "phyto_sha256": sha,
            "phyto_issuer": "NPPO test workflow (simulated packing-shed)",
            "t": now,
        })
        c.execute(
            "INSERT OR REPLACE INTO helm_pallets(pid,voyage,commodity,klass,"
            "phyto_sha,bind_eid,status) VALUES(?,?,?,?,?,?,?)",
            (pid, vid, commodity, klass, sha, eid, "in_envelope"))
        _blob_write(vid, "phyto_" + pid + ".txt", phyto)


def _phyto_doc(vid: str, pid: str, commodity: str) -> bytes:
    return (
        "PHYTOSANITARY CERTIFICATE (STRUCTURED TEST DOCUMENT)\n"
        "issuing workflow: NPPO inspector, simulated packing-shed\n"
        "consignment: " + pid + " (" + commodity + ")\nvoyage: " + vid + "\n"
        "This is harness test data for the reference implementation.\n"
    ).encode()


def close_voyage() -> dict[str, Any]:
    c = _conn()
    try:
        v = _live(c)
        if not v:
            raise HelmError("no open voyage")
        vid = v["id"]
        _tick(c, force_seal=True)
        tot = _energy_totals(c, vid)
        breaks = c.execute(
            "SELECT COUNT(*) n FROM helm_breaks WHERE voyage=?",
            (vid,)).fetchone()["n"]
        zeroff = 1 if (tot["fossil_wh"] == 0) else 0
        now = int(time.time())
        payload = {
            "ev": "close", "voyage": vid, "closed_unix": now,
            "dist_nm_e1": _replay(c, vid)["dist_e1"],
            "wh_gen": tot["gen_wh"], "wh_load": tot["load_wh"],
            "wh_solar": tot["solar_wh"], "wh_regen": tot["regen_wh"],
            "wh_fossil": tot["fossil_wh"], "chain_breaks": breaks,
            "zeroff_operator_computed": zeroff,
            "verdict_note": "operator-computed; verifier-adjudicated",
        }
        eid = _emit(KIND_VOYAGE, payload)
        c.execute(
            "UPDATE helm_voyages SET status='closed', closed_unix=?, "
            "close_eid=?, totals_json=? WHERE id=?",
            (now, eid, json.dumps(payload), vid))
        c.execute("UPDATE helm_replay SET running=0 WHERE voyage=?", (vid,))
        _log(c, vid, now, "system", "voyage",
             "Voyage closed. " + ("%.1f" % (payload["dist_nm_e1"] / 10)) +
             " nm. Energy " + str(tot["gen_wh"]) + " Wh generated / " +
             str(tot["load_wh"]) + " Wh consumed. ZeroFF (operator-computed): "
             + ("YES" if zeroff else "NO") + ". Chain breaks: " +
             str(breaks) + ".", auto=True)
        c.commit()
        return {"voyage": vid, "eid": eid, "zeroff": bool(zeroff)}
    finally:
        c.close()


def _live(c: sqlite3.Connection) -> sqlite3.Row | None:
    return c.execute(
        "SELECT * FROM helm_voyages WHERE status='open' "
        "ORDER BY opened_unix DESC LIMIT 1").fetchone()


def _replay(c: sqlite3.Connection, vid: str) -> sqlite3.Row:
    return c.execute(
        "SELECT * FROM helm_replay WHERE voyage=?", (vid,)).fetchone()


# ---------------------------------------------------------------------------
# Replay tick: advance simulated minutes, write batches, seal segments
# ---------------------------------------------------------------------------

def set_running(run: bool, speed: int = 60) -> dict[str, Any]:
    c = _conn()
    try:
        v = _live(c)
        if not v:
            raise HelmError("no open voyage")
        speed = max(1, min(600, int(speed)))
        c.execute(
            "UPDATE helm_replay SET running=?, speed=?, last_wall=?, "
            "pause_reason='' WHERE voyage=?",
            (1 if run else 0, speed, time.time(), v["id"]))
        c.commit()
        return {"running": bool(run), "speed": speed}
    finally:
        c.close()


def advance(minutes: int) -> dict[str, Any]:
    c = _conn()
    try:
        v = _live(c)
        if not v:
            raise HelmError("no open voyage")
        out = _advance_minutes(c, v, int(minutes))
        c.commit()
        return out
    finally:
        c.close()


def _tick(c: sqlite3.Connection, force_seal: bool = False) -> None:
    """Wall-clock driven advance for the live dashboard poll."""
    v = _live(c)
    if not v:
        return
    r = _replay(c, v["id"])
    if r["running"]:
        wall = time.time()
        mins = int((wall - (r["last_wall"] or wall)) * r["speed"] / 60.0)
        mins = max(0, min(240, mins))
        if mins:
            try:
                _advance_minutes(c, v, mins)
            except HelmError as exc:
                c.execute(
                    "UPDATE helm_replay SET running=0, pause_reason=? "
                    "WHERE voyage=?", (str(exc)[:120], v["id"]))
        c.execute("UPDATE helm_replay SET last_wall=? WHERE voyage=?",
                  (wall, v["id"]))
    if force_seal:
        _seal_pending(c, v, reason="close")


def _advance_minutes(c: sqlite3.Connection, v: sqlite3.Row,
                     minutes: int) -> dict[str, Any]:
    vid, scn, seed = v["id"], v["scenario"], v["seed"]
    r = _replay(c, vid)
    sim_t, dist_e1, phase = r["sim_t"], r["dist_e1"], r["phase"]
    open_ts = v["opened_unix"]
    sealed = 0
    for _ in range(max(0, minutes)):
        m = sim_t // 60
        # --- phase transitions ------------------------------------------
        if phase == "moored" and m >= 45 and dist_e1 == 0:
            _seal_now(c, v, sim_t, phase, dist_e1)
            sealed += 1
            phase = "underway_sail"
            _log(c, vid, open_ts + sim_t, "system", "watch",
                 "Departed PORT-A under sail. Fair winds.", auto=True)
        if phase == "underway_sail" and dist_e1 >= ROUTE_NM_E1:
            _seal_now(c, v, sim_t, phase, dist_e1)
            sealed += 1
            phase = "moored_arrived"
            _log(c, vid, open_ts + sim_t, "system", "watch",
                 "Made fast alongside, PORT-B. Passage complete.", auto=True)
        # --- per-minute batches ------------------------------------------
        t_abs = open_ts + sim_t
        wind = _wind_kn_e2(scn, seed, m)
        wdir = _wind_dir_e1(seed, m)
        sog = _sog_kn_e2(scn, seed, m, wind) if phase == "underway_sail" else 0
        if phase == "underway_sail":
            dist_e1 += max(0, sog) // 600  # kn_e2 per minute -> nm_e1
        lat, lon = _fix_at(dist_e1)
        solar = _solar_w(m)
        regen = max(0, (sog - 600) * 18 // 100) if phase == "underway_sail" else 0
        load = 350 + (250 if (m % 10) < 4 else 60)   # house + reefer duty
        _batch(c, vid, "gnss", t_abs,
               {"lat_e6": lat, "lon_e6": lon, "sog_kn_e2": sog,
                "cog_e1": 3_150})
        _batch(c, vid, "wind", t_abs,
               {"tws_kn_e2": wind, "twd_e1": wdir})
        _batch(c, vid, "bms", t_abs,
               {"v_e2": 5_120, "load_w": load, "solar_w": solar,
                "regen_w": regen, "fossil_w": 0,
                "soc_bp": _soc_bp(c, vid, solar + regen - load)})
        _batch(c, vid, "env", t_abs,
               {"air_c_e2": 2_950 + ((_rng(seed, m, 8) - 5000) // 50),
                "hum_bp": 7_400, "baro_e1": 10_142})
        if phase == "underway_sail":
            _batch(c, vid, "stw", t_abs, {"stw_kn_e2": max(0, sog - 40)})
        for pid, _, klass in DEMO_PALLETS:
            temp = _pallet_temp_e2(klass, scn, seed, m)
            _batch(c, vid, "pallet:" + pid, t_abs,
                   {"temp_c_e2": temp, "klass": klass})
            _envelope_check(c, v, pid, klass, temp, t_abs)
        # hourly traditional log line while underway
        if phase == "underway_sail" and m % 60 == 0 and m > 0:
            _log(c, vid, t_abs, "system", "position",
                 _pos_line(lat, lon, sog, wind, wdir), auto=True)
        sim_t += 60
        # hourly seal underway / 4-hourly moored
        span = SEAL_MAX_MINUTES if phase == "underway_sail" else 240
        if (sim_t - _last_seal_t1_rel(c, v)) >= span * 60:
            _seal_now(c, v, sim_t, phase, dist_e1)
            sealed += 1
    c.execute(
        "UPDATE helm_replay SET sim_t=?, dist_e1=?, phase=? WHERE voyage=?",
        (sim_t, dist_e1, phase, vid))
    return {"sim_t": sim_t, "dist_e1": dist_e1, "phase": phase,
            "sealed": sealed}


def _pos_line(lat: int, lon: int, sog: int, wind: int, wdir: int) -> str:
    return ("%0.3fN %0.3fW -- SOG %.1f kn, wind %.0f kn @ %03dT. All well."
            % (lat / E6, -lon / E6, sog / E2, wind / E2, wdir / E1))


def _soc_bp(c: sqlite3.Connection, vid: str, net_w: int) -> int:
    row = c.execute(
        "SELECT body FROM helm_batches WHERE voyage=? AND source='bms' "
        "ORDER BY t DESC LIMIT 1", (vid,)).fetchone()
    soc = 8_500 if not row else json.loads(row["body"])["fields"]["soc_bp"]
    soc += (net_w * BP) // (BATT_WH * 60)
    return max(500, min(BP, soc))


def _batch(c: sqlite3.Connection, vid: str, source: str, t: int,
           fields: dict[str, int]) -> str:
    from app.canonical import canonicalize
    body = canonicalize({"source": source, "t": t, "fields": fields})
    sha = hashlib.sha256(body).hexdigest()
    c.execute(
        "INSERT INTO helm_batches(voyage,source,t,body,sha) VALUES(?,?,?,?,?)",
        (vid, source, t, body.decode("utf-8"), sha))
    return sha


# ---------------------------------------------------------------------------
# Envelope / chain-break semantics
# ---------------------------------------------------------------------------

def _envelope_check(c: sqlite3.Connection, v: sqlite3.Row, pid: str,
                    klass: str, temp_e2: int, t_abs: int) -> None:
    env = ENVELOPES[klass]
    p = c.execute(
        "SELECT * FROM helm_pallets WHERE pid=? AND voyage=?",
        (pid, v["id"])).fetchone()
    if not p:
        return
    out = temp_e2 > env["hi_c_e2"] or temp_e2 < env["lo_c_e2"]
    if out:
        over = max(temp_e2 - env["hi_c_e2"], env["lo_c_e2"] - temp_e2)
        exc = p["excursion_min"] + 1
        bud = p["budget_used"] + over
        status = p["status"]
        if status == "in_envelope" and (
                exc > env["max_excursion_min"] or
                bud > env["budget_cdeg_min"]):
            status = "chain_broken"
            eid = _emit(KIND_BREAK, {
                "ev": "open", "voyage": v["id"], "pallet": pid,
                "klass": klass, "t": t_abs, "worst_c_e2": temp_e2,
                "excursion_min": exc, "budget_used_cdeg_min": bud,
            })
            c.execute(
                "INSERT INTO helm_breaks(voyage,pid,opened_t,worst_c_e2,"
                "open_eid) VALUES(?,?,?,?,?)",
                (v["id"], pid, t_abs, temp_e2, eid))
            _log(c, v["id"], t_abs, "system", "cargo",
                 "CHAIN BREAK -- " + pid + " (" + klass +
                 ") out of envelope beyond tolerance.", auto=True)
        c.execute(
            "UPDATE helm_pallets SET excursion_min=?, budget_used=?, status=?"
            " WHERE pid=? AND voyage=?",
            (exc, bud, status, pid, v["id"]))
    else:
        if p["status"] == "chain_broken":
            b = c.execute(
                "SELECT id FROM helm_breaks WHERE voyage=? AND pid=? AND "
                "cleared_t IS NULL ORDER BY id DESC LIMIT 1",
                (v["id"], pid)).fetchone()
            if b:
                eid = _emit(KIND_BREAK, {
                    "ev": "clear", "voyage": v["id"], "pallet": pid,
                    "t": t_abs,
                })
                c.execute(
                    "UPDATE helm_breaks SET cleared_t=?, clear_eid=? "
                    "WHERE id=?", (t_abs, eid, b["id"]))
                _log(c, v["id"], t_abs, "system", "cargo",
                     pid + " back in envelope. Break stands on the record.",
                     auto=True)
            c.execute(
                "UPDATE helm_pallets SET status='recovered', excursion_min=0"
                " WHERE pid=? AND voyage=?", (pid, v["id"]))
        elif p["excursion_min"]:
            c.execute(
                "UPDATE helm_pallets SET excursion_min=0 WHERE pid=? AND "
                "voyage=?", (pid, v["id"]))


# ---------------------------------------------------------------------------
# Segment seals: Merkle over batches, seal-to-seal chain, celestial bind
# ---------------------------------------------------------------------------

def _last_seal_t1_rel(c: sqlite3.Connection, v: sqlite3.Row) -> int:
    r = c.execute(
        "SELECT t1 FROM helm_seals WHERE voyage=? ORDER BY seq DESC LIMIT 1",
        (v["id"],)).fetchone()
    return (r["t1"] - v["opened_unix"]) if r else 0


def _seal_pending(c: sqlite3.Connection, v: sqlite3.Row,
                  reason: str = "") -> None:
    r = _replay(c, v["id"])
    if r["sim_t"] > _last_seal_t1_rel(c, v):
        _seal_now(c, v, r["sim_t"], r["phase"], r["dist_e1"])


def _merkle(leaves: list[str]) -> str:
    """The tree older seals were made with (a leaf and a node hashed
    alike, an odd last entry copied). New seals use _seal_root."""
    if not leaves:
        return hashlib.sha256(b"helm-empty-segment").hexdigest()
    level = [bytes.fromhex(x) for x in leaves]
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [hashlib.sha256(level[i] + level[i + 1]).digest()
                 for i in range(0, len(level), 2)]
    return level[0].hex()


def _seal_root(leaves: list[str]) -> tuple[str, str]:
    """A new seal's Merkle root over its batches' sha256s, and the
    tree it names in the seal's core. RFC 6962 (app/merkle6962.py), as the
    logbook's anchor batches: a leaf and a node are hashed apart
    and nothing is copied. While merkle6962.CURRENT names the old tree (a
    test making an older seal): the old root, and no name."""
    from app import merkle6962 as m
    if m.CURRENT == m.V1:
        return _merkle(leaves), ""
    return m.root_hex(leaves, m.V2), m.TREE_IDS[m.V2]


def _seal_now(c: sqlite3.Connection, v: sqlite3.Row, sim_t: int,
              state: str, dist_e1: int) -> None:
    vid = v["id"]
    t0_rel = _last_seal_t1_rel(c, v)
    if sim_t <= t0_rel:
        return
    open_ts = v["opened_unix"]
    rows = c.execute(
        "SELECT sha FROM helm_batches WHERE voyage=? AND t>=? AND t<? "
        "ORDER BY id", (vid, open_ts + t0_rel, open_ts + sim_t)).fetchall()
    leaves = [r["sha"] for r in rows]
    root, tree = _seal_root(leaves)
    prev = c.execute(
        "SELECT seal_hash, seq FROM helm_seals WHERE voyage=? "
        "ORDER BY seq DESC LIMIT 1", (vid,)).fetchone()
    prev_hash = prev["seal_hash"] if prev else GENESIS_SEAL
    seq = (prev["seq"] + 1) if prev else 1
    lat, lon = _fix_at(dist_e1)
    core = {
        "voyage": vid, "seq": seq, "t0": open_ts + t0_rel,
        "t1": open_ts + sim_t, "state": state,
        "fix_lat_e6": lat, "fix_lon_e6": lon,
        "merkle_root": root, "prev_seal_hash": prev_hash,
        "n_batches": len(leaves),
    }
    if tree:                                # Named in the core, so inside seal_hash
        core["merkle_tree"] = tree
    from app.canonical import canonicalize
    seal_hash = hashlib.sha256(canonicalize(core)).hexdigest()
    witness, bound = _position_witness(open_ts + sim_t, lat, lon)
    payload = dict(core)
    payload["seal_hash"] = seal_hash
    payload["sources"] = _sources(c, vid, open_ts + t0_rel, open_ts + sim_t)
    payload["_celestial_witness"] = witness
    eid = _emit(KIND_SEAL, payload)
    c.execute(
        "INSERT INTO helm_seals(voyage,seq,t0,t1,state,lat_e6,lon_e6,"
        "merkle_root,prev_seal_hash,seal_hash,n_batches,eid,witness_bound)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (vid, seq, core["t0"], core["t1"], core["state"], lat, lon,
         root, prev_hash, seal_hash, len(leaves), eid, 1 if bound else 0))


def _sources(c: sqlite3.Connection, vid: str, t0: int, t1: int) -> list[str]:
    rows = c.execute(
        "SELECT DISTINCT source FROM helm_batches WHERE voyage=? AND t>=? "
        "AND t<?", (vid, t0, t1)).fetchall()
    return sorted(r["source"] for r in rows)


def _position_witness(t: int, lat_e6: int, lon_e6: int) -> tuple[dict, bool]:
    """Position-bound celestial witness at the claimed fix. The sky over
    the vessel, sealed with the segment: a record of the sky for the claimed
    fix and time, not tamper evidence (anyone can compute it for any time and
    place). If the ephemeris is absent the seal still lands,
    recording unavailability."""
    try:
        from app import celestial_witness as cw
        w = cw.compute_witness(
            t, location_bind=True, lat_deg=lat_e6 / E6, lon_deg=lon_e6 / E6,
            is_placeholder=False)
        return w, bool(w.get("location_bound"))
    except Exception:
        return {"available": False,
                "reason": "witness compute unavailable"}, False


# ---------------------------------------------------------------------------
# Owner's log
# ---------------------------------------------------------------------------

def _log(c: sqlite3.Connection, vid: str, t: int, author: str, category: str,
         body: str, auto: bool = False) -> int:
    eid = _emit(KIND_LOG, {
        "voyage": vid, "t": t, "author": author, "category": category,
        "body": body[:400], "auto": bool(auto),
    })
    c.execute(
        "INSERT INTO helm_logents(voyage,t,author,category,body,auto,eid)"
        " VALUES(?,?,?,?,?,?,?)",
        (vid, t, author, category, body[:400], 1 if auto else 0, eid))
    return eid


def log_entry(body: str, category: str = "note") -> dict[str, Any]:
    body = (body or "").strip()
    if not body:
        raise HelmError("an entry needs words")
    if category not in ("note", "watch", "sighting", "maintenance",
                        "incident"):
        category = "note"
    c = _conn()
    try:
        v = _live(c)
        if not v:
            raise HelmError("no open voyage")
        r = _replay(c, v["id"])
        eid = _log(c, v["id"], v["opened_unix"] + r["sim_t"], "operator",
                   category, body, auto=False)
        c.commit()
        return {"eid": eid}
    finally:
        c.close()


# ---------------------------------------------------------------------------
# Energy ledger
# ---------------------------------------------------------------------------

def _energy_totals(c: sqlite3.Connection, vid: str) -> dict[str, int]:
    rows = c.execute(
        "SELECT body FROM helm_batches WHERE voyage=? AND source='bms'",
        (vid,)).fetchall()
    solar = regen = load = fossil = 0
    for r in rows:
        f = json.loads(r["body"])["fields"]
        solar += f["solar_w"]
        regen += f["regen_w"]
        load += f["load_w"]
        fossil += f.get("fossil_w", 0)
    return {"solar_wh": solar // 60, "regen_wh": regen // 60,
            "gen_wh": (solar + regen) // 60, "load_wh": load // 60,
            "fossil_wh": fossil // 60}


# ---------------------------------------------------------------------------
# Bundle export + in-process verify
# ---------------------------------------------------------------------------

def _blob_dir(vid: str) -> Path:
    from app.config import DATA_DIR
    p = DATA_DIR / "helm_bundles" / vid
    p.mkdir(parents=True, exist_ok=True)
    return p


def _blob_write(vid: str, name: str, data: bytes) -> Path:
    p = _blob_dir(vid) / name
    p.write_bytes(data)
    return p


def bundle_path(vid: str) -> Path:
    from app.config import DATA_DIR
    return DATA_DIR / "helm_bundles" / ("helm_" + vid + "_bundle.zip")


def export_bundle() -> dict[str, Any]:
    """One signed artifact per voyage. Self-verifying without the DB:
    every logbook envelope rides whole (self-authenticating signatures),
    seals chain seal-to-seal, batches are content-addressed alongside."""
    c = _conn()
    try:
        v = c.execute(
            "SELECT * FROM helm_voyages ORDER BY opened_unix DESC LIMIT 1"
        ).fetchone()
        if not v:
            raise HelmError("no voyage to bundle")
        vid = v["id"]
        if v["status"] == "open":
            _tick(c, force_seal=True)
            c.commit()
        from app import db as db_mod
        from app import logbook as lb
        envs: list[dict] = []
        _pq_rows: list[dict] = []
        with db_mod.connect() as conn:
            for kind in HELM_KINDS:
                rows = conn.execute(
                    "SELECT * FROM logbook.logbook_events WHERE kind=? "
                    "ORDER BY id", (kind,)).fetchall()
                for r in rows:
                    p = json.loads(r["payload_json"])
                    if p.get("voyage") != vid:
                        continue
                    _pq_row = {k: r[k] for k in r.keys()}
                    _pq_rows.append(_pq_row)
                    envs.append(lb._reconstruct_envelope_from_row(_pq_row))
        seals = c.execute(
            "SELECT * FROM helm_seals WHERE voyage=? ORDER BY seq",
            (vid,)).fetchall()
        batches = c.execute(
            "SELECT * FROM helm_batches WHERE voyage=? ORDER BY id",
            (vid,)).fetchall()
        from app.canonical import canonicalize
        # The files first, so the signed manifest can name every one
        # (members_sha256) and the reader sees a file removed, added or
        # changed. They go into the zip in the same order as before.
        members: list[tuple[str, Any]] = []
        ev_buf = io.StringIO()
        for e in envs:
            ev_buf.write(canonicalize(e).decode("utf-8") + "\n")
        members.append(("events.jsonl", ev_buf.getvalue()))
        # For a device that signs with ML-DSA-87 too (app/pq_sign.py):
        # each event's second signature, and the signer's pq-key/v1 entry,
        # which carries the key. They are files of the bundle like the rest.
        from app import pq_sign as _pq_sign
        with db_mod.connect() as conn:
            _pq_files, _pq_count = _pq_sign.bundle_files(conn, _pq_rows)
        for _pq_name in sorted(_pq_files):
            members.append((_pq_name, _pq_files[_pq_name]))
        for s in seals:
            shas = [r["sha"] for r in c.execute(
                "SELECT sha FROM helm_batches WHERE voyage=? AND t>=? "
                "AND t<? ORDER BY id",
                (vid, s["t0"], s["t1"])).fetchall()]
            members.append(("seals/%04d.leaves.json" % s["seq"],
                            canonicalize(shas)))
        for b in batches:
            members.append(("batches/" + b["sha"] + ".json", b["body"]))
        for f in sorted(_blob_dir(vid).glob("phyto_*.txt")):
            members.append(("attachments/" + f.name, f.read_bytes()))
        members.append(("VERIFY.md", _verify_doc()))
        manifest = {
            "format": "helm-bundle/v1",
            "voyage": vid, "name": v["name"], "scenario": v["scenario"],
            "vessel": "SCHOONER VESSEL (reference harness)",
            "input": "structured-test-scenario synthetic replay",
            "status": v["status"], "opened_unix": v["opened_unix"],
            "n_events": len(envs), "n_seals": len(seals),
            "n_batches": len(batches),
            "seal_seq": [s["seal_hash"] for s in seals],
            "claims": "tamper-evident not tamper-proof; "
                      "zeroff operator-computed verifier-adjudicated",
            "members_sha256": _members_sha256(members),
        }
        if _pq_files:
            # The reader then wants the ML-DSA-87 signatures: on that
            # many events and on this manifest (manifest.sig.pq)
            manifest["post_quantum"] = {"alg": _pq_sign.ALG, "signed_events": _pq_count}
        man_bytes = canonicalize(manifest)
        sig_hex, signer_pub = _sign_manifest(man_bytes)
        _pq_man = None                      # And its ML-DSA-87 signature
        if _pq_files and sig_hex:
            from app import ops_chain as _oc
            _pq_man = _pq_sign.sign_manifest(_oc._get_session_signer(), man_bytes)
        zp = bundle_path(vid)
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", man_bytes)
            if sig_hex:
                z.writestr("manifest.sig", sig_hex)
                z.writestr("manifest.signer", signer_pub)
            if _pq_man:
                z.writestr("manifest.sig.pq", _pq_sign.b64(_pq_man))
            for name, data in members:
                z.writestr(name, data)
        sha = hashlib.sha256(zp.read_bytes()).hexdigest()
        return {"path": str(zp), "sha256": sha, "events": len(envs),
                "seals": len(seals), "batches": len(batches),
                "signed": bool(sig_hex)}
    finally:
        c.close()


def _members_sha256(members: list[tuple[str, Any]]) -> str:
    """One digest over every file of a bundle but the manifest's own
    three: sha256 of the canonical, name-sorted list of [name, sha256 of
    the file] (a str is the file as zipfile writes it, UTF-8)."""
    from app.canonical import canonicalize
    pairs = sorted([n, hashlib.sha256(d.encode("utf-8") if isinstance(d, str) else d).hexdigest()]
                   for n, d in members)
    return hashlib.sha256(canonicalize(pairs)).hexdigest()


def _sign_manifest(man_bytes: bytes) -> tuple[str, str]:
    from app import ops_chain
    s = ops_chain._get_session_signer()
    if s is None:
        return "", ""
    return s.private_key.sign(man_bytes).hex(), s.pubkey_hex


def _verify_doc() -> str:
    return (
        "# HELM BUNDLE -- INDEPENDENT VERIFICATION\n\n"
        "Reader: app/helm_verify_standalone.py (stdlib + `cryptography`).\n\n"
        "    python -m app.helm_verify_standalone <bundle.zip>\n\n"
        "Checks: (1) Ed25519 signature on every event envelope, self-\n"
        "authenticating against the embedded signer pubkey; (2) seal-to-\n"
        "seal hash chain from genesis; (3) Merkle root recompute per seal\n"
        "from the content-addressed batch files, in the tree the seal\n"
        "names (merkle_tree 'rfc6962': RFC 6962; an older seal\n"
        "names none and uses the older tree); (4) byte-level absence\n"
        "of the Layer-02 forecast marker from every member; (5) manifest\n"
        "detached signature, required (a bundle exported while locked has\n"
        "none and fails: export it again while unlocked); (6) one key\n"
        "signs every event and the manifest; (7) the bundle is the one the\n"
        "signed manifest describes: its events, seals and batches, and\n"
        "a digest of every file (an older manifest has none), so a file\n"
        "removed, added or changed fails; (8) for a device that signs with\n"
        "ML-DSA-87 (post-quantum) as well as Ed25519: the events' second\n"
        "signatures (pq/signatures.jsonl), the signer's key entry\n"
        "(pq/keys.jsonl) and the manifest's second signature\n"
        "(manifest.sig.pq). The manifest says how many events carry one;\n"
        "(9) where the signer's key entry names its home's root:\n"
        "the root's certificate for that key (pq/roots.jsonl), which must\n"
        "be the one the entry names and carry three signatures that all\n"
        "check (Ed25519, ML-DSA-87, SLH-DSA-SHA2-256s). The report gives\n"
        "the root identity.\n\n"
        "Scope note: per-signer logbook prev_hash continuity spans the\n"
        "WHOLE operator chain (other rooms interleave); full chain walk\n"
        "is a database-side verify. The bundle-level guarantee is the\n"
        "self-authenticating envelopes, the voyage seal chain and the\n"
        "signed manifest that names the bundle's files.\n\n"
        "Tamper-evident, not tamper-proof. Synthetic-replay bundles say\n"
        "so in the manifest and must never be presented as operational.\n"
    )


def verify_bundle_inproc(vid: str | None = None) -> dict[str, Any]:
    c = _conn()
    try:
        v = c.execute(
            "SELECT id FROM helm_voyages ORDER BY opened_unix DESC LIMIT 1"
        ).fetchone() if vid is None else {"id": vid}
        if not v:
            raise HelmError("no voyage")
        zp = bundle_path(v["id"])
        if not zp.exists():
            raise HelmError("no bundle exported yet")
        from app.helm_verify_standalone import verify_bundle
        return verify_bundle(str(zp))
    finally:
        c.close()


# ---------------------------------------------------------------------------
# Read-only verifier surface (three verifiers, one artifact)
# ---------------------------------------------------------------------------

def verifier_voyages() -> list[dict[str, Any]]:
    c = _conn()
    try:
        out = []
        for v in c.execute(
                "SELECT * FROM helm_voyages ORDER BY opened_unix DESC"
        ).fetchall():
            zp = bundle_path(v["id"])
            n = c.execute(
                "SELECT COUNT(*) n FROM helm_seals WHERE voyage=?",
                (v["id"],)).fetchone()["n"]
            out.append({
                "voyage": v["id"], "name": v["name"], "status": v["status"],
                "scenario": v["scenario"], "opened_unix": v["opened_unix"],
                "n_seals": n, "bundle_available": zp.exists(),
            })
        return out
    finally:
        c.close()


def verifier_manifest(vid: str) -> dict[str, Any]:
    zp = bundle_path(vid)
    if not zp.exists():
        raise HelmError("no bundle for that voyage")
    with zipfile.ZipFile(zp) as z:
        return json.loads(z.read("manifest.json"))


# ---------------------------------------------------------------------------
# State for the dashboard
# ---------------------------------------------------------------------------

def state() -> dict[str, Any]:
    c = _conn()
    try:
        _tick(c)
        c.commit()
        v = c.execute(
            "SELECT * FROM helm_voyages ORDER BY opened_unix DESC LIMIT 1"
        ).fetchone()
        if not v:
            return {"voyage": None, "scenarios": list(SCENARIOS)}
        vid = v["id"]
        r = _replay(c, vid)
        now = _now_readings(c, vid)
        tot = _energy_totals(c, vid)
        seals = [dict(x) for x in c.execute(
            "SELECT seq,t0,t1,state,lat_e6,lon_e6,merkle_root,seal_hash,"
            "prev_seal_hash,n_batches,eid,witness_bound FROM helm_seals "
            "WHERE voyage=? ORDER BY seq DESC LIMIT 12", (vid,)).fetchall()]
        n_seals = c.execute(
            "SELECT COUNT(*) n FROM helm_seals WHERE voyage=?",
            (vid,)).fetchone()["n"]
        track = _track(c, vid)
        pallets = [dict(x) for x in c.execute(
            "SELECT pid,commodity,klass,status,excursion_min,budget_used,"
            "phyto_sha FROM helm_pallets WHERE voyage=?", (vid,)).fetchall()]
        breaks = c.execute(
            "SELECT COUNT(*) n FROM helm_breaks WHERE voyage=?",
            (vid,)).fetchone()["n"]
        logents = [dict(x) for x in c.execute(
            "SELECT t,author,category,body,auto,eid FROM helm_logents "
            "WHERE voyage=? ORDER BY id DESC LIMIT 30", (vid,)).fetchall()]
        fc = c.execute(
            "SELECT AVG(wind_kn_e2) w FROM helm_forecast WHERE voyage=?",
            (vid,)).fetchone()
        zp = bundle_path(vid)
        pend = 0
        try:
            from app import db as db_mod, logbook as lb
            with db_mod.connect() as conn:
                pend = lb.pending_anchor_count(conn)
        except Exception:
            pass
        return {
            "voyage": {"id": vid, "name": v["name"], "status": v["status"],
                       "scenario": v["scenario"],
                       "opened_unix": v["opened_unix"]},
            "replay": {"running": bool(r["running"]), "speed": r["speed"],
                       "sim_t": r["sim_t"], "phase": r["phase"],
                       "dist_e1": r["dist_e1"], "route_e1": ROUTE_NM_E1,
                       "pct": min(100, r["dist_e1"] * 100 // ROUTE_NM_E1),
                       "pause_reason": r["pause_reason"] or ""},
            "now": now, "energy": tot,
            "zeroff_live": tot["fossil_wh"] == 0,
            "seals": seals, "n_seals": n_seals,
            "track": track, "pallets": pallets, "n_breaks": breaks,
            "logents": logents,
            "forecast_hint": {
                "label": "LAYER-02 FORECAST -- ROUTING ONLY, NOT ATTESTED",
                "avg_wind_kn_e2": int(fc["w"] or 0)},
            "bundle": ({"path": zp.name,
                        "sha256": hashlib.sha256(
                            zp.read_bytes()).hexdigest()[:16]}
                       if zp.exists() else None),
            "anchors_pending": pend,
            "scenarios": list(SCENARIOS),
        }
    finally:
        c.close()


def _now_readings(c: sqlite3.Connection, vid: str) -> dict[str, Any]:
    def last(src: str) -> dict:
        r = c.execute(
            "SELECT body FROM helm_batches WHERE voyage=? AND source=? "
            "ORDER BY t DESC LIMIT 1", (vid, src)).fetchone()
        return json.loads(r["body"])["fields"] if r else {}
    g, w, b, e = last("gnss"), last("wind"), last("bms"), last("env")
    return {"lat_e6": g.get("lat_e6", BGI[0]), "lon_e6": g.get("lon_e6",
            BGI[1]), "sog_kn_e2": g.get("sog_kn_e2", 0),
            "tws_kn_e2": w.get("tws_kn_e2", 0), "twd_e1": w.get("twd_e1", 0),
            "soc_bp": b.get("soc_bp", 8_500), "load_w": b.get("load_w", 0),
            "gen_w": b.get("solar_w", 0) + b.get("regen_w", 0),
            "air_c_e2": e.get("air_c_e2", 0)}


def _track(c: sqlite3.Connection, vid: str) -> list[list[int]]:
    rows = c.execute(
        "SELECT body FROM helm_batches WHERE voyage=? AND source='gnss' "
        "ORDER BY id", (vid,)).fetchall()
    pts = []
    step = max(1, len(rows) // 300)
    for i, r in enumerate(rows):
        if i % step == 0 or i == len(rows) - 1:
            f = json.loads(r["body"])["fields"]
            pts.append([f["lat_e6"], f["lon_e6"]])
    return pts
