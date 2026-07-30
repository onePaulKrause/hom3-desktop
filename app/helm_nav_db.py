"""helm_nav_db: read-only helm.db instrument fallback (v4g).\nFinds the telemetry table by shape (lat*/lon* columns), decodes the\nscaled-int suffixes, returns the newest row for the instrument tiles.\nNo fastapi dependency so it is testable standalone. ASCII-only."""
from __future__ import annotations

import os
import sqlite3


_SCALE = (("_e6", 1e6), ("_ud", 1e6), ("_udeg", 1e6), ("_ckn", 100.0),
          ("_cdeg", 100.0), ("_cdegc", 100.0), ("_cm", 100.0),
          ("_e2", 100.0), ("_e1", 10.0))


def _col_scale(col):
    low = col.lower()
    for suf, div in _SCALE:
        if low.endswith(suf):
            return div
    return 1.0


def latest_from_db(_fmt_pos):
    for path in (os.environ.get("HOM3_HELM_DB", ""),
                 os.path.join("data", "helm.db"), "helm.db"):
        if not path or not os.path.isfile(path):
            continue
        try:
            db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
            tabs = [r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")]
            for t in tabs:
                cols = [r[1] for r in db.execute(
                    "PRAGMA table_info(%s)" % t)]
                low = [c.lower() for c in cols]
                lat_c = next((c for c, lc in zip(cols, low)
                              if lc.startswith("lat")), None)
                lon_c = next((c for c, lc in zip(cols, low)
                              if lc.startswith("lon")), None)
                if not (lat_c and lon_c):
                    continue
                row = db.execute(
                    "SELECT * FROM %s ORDER BY rowid DESC LIMIT 1"
                    % t).fetchone()
                if not row:
                    continue
                rec = dict(zip(cols, row))

                def pick(*prefixes):
                    for c, lc in zip(cols, low):
                        for pre in prefixes:
                            if lc.startswith(pre) and                                     isinstance(rec.get(c),
                                               (int, float)):
                                return round(
                                    rec[c] / _col_scale(c), 1)
                    return None

                lat = rec.get(lat_c)
                lon = rec.get(lon_c)
                pos = None
                if isinstance(lat, (int, float)) and                         isinstance(lon, (int, float)):
                    la = lat / _col_scale(lat_c)
                    lo = lon / _col_scale(lon_c)
                    pos = _fmt_pos(la, lo)
                    lat_ud = int(round(la * 1e6))
                    lon_ud = int(round(lo * 1e6))
                else:
                    lat_ud = lon_ud = None
                out = {
                    "sog_kn": pick("sog"),
                    "cog_deg": pick("cog", "hdg", "heading"),
                    "sow_kn": pick("sow", "stw"),
                    "depth_m": pick("depth", "dpt"),
                    "wind_kn": pick("wind_speed", "aws", "tws",
                                    "wind_kn", "wind_c"),
                    "wind_dir_deg": pick("wind_dir", "twd", "awd"),
                    "water_temp_c": pick("water", "sea_temp", "mtw"),
                    "position": pos,
                }
                ts = rec.get("ts") or rec.get("t") or rec.get("time")
                db.close()
                return out, ((lat_ud, lon_ud, ts)
                             if lat_ud is not None else None)
            db.close()
        except Exception:
            continue
    return {}, None
