#!/usr/bin/env python3
"""
Generate the celestial witness corpus (Build 2a oracle).

Produces docs/celestial_corpus_v1.json: ~2000 (timestamp, synthetic_lat,
expected_global, expected_location) tuples, the cross-validation oracle
the compute module must reproduce.

Per Overwatch's corpus construction requirements:
  (a) DELIBERATELY include edge cases, not just random sampling -- extreme
      latitudes (poles), solstices/equinoxes, new/full moons, planetary
      meridian/conjunction times, the ephemeris boundary dates, UTC edge
      cases. Random 2000 misses exactly the cases that diverge.
  (b) SYNTHETIC sample latitudes ONLY -- this generator NEVER reads
      data/location.json. The operator's real location must never be
      committed to the repo. (Asserted below.)

REQUIRES Skyfield + the DE440s ephemeris (app/ephemeris/de440s.bsp). Run on
a box where those exist:

    python scripts/gen_celestial_corpus.py

The compute module (app/celestial_witness.py) must reproduce every value;
the verification path must reproduce them identically -- the same
dual-implementation discipline as the canonical-bytes corpus.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

# Hard guard (requirement b): the generator must never read the operator's
# real location. Synthetic latitudes only.
assert "LLM_OPS_USE_REAL_LOCATION" not in os.environ, \
    "corpus must use SYNTHETIC latitudes only; never the operator's real location"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# home2f: write the frozen corpus to data/ (which the install never
# overwrites -- excluded from ship zips), so the oracle survives installs
# with no copy ritual. The app resolves it via celestial_witness.corpus_path()
# (data/ preferred, docs/ honored for back-compat).
import os as _os
_data_dir = _os.environ.get("LLM_OPS_DATA_DIR")
_base = Path(_data_dir) if _data_dir else (ROOT / "data")
_base.mkdir(parents=True, exist_ok=True)
OUT = _base / "celestial_corpus_v1.json"

# Synthetic observer latitudes (degrees) -- include the poles + extremes.
SYNTH_LATS = [89.9, 66.5, 45.0, 23.5, 0.0, -23.5, -45.0, -66.5, -89.9]
SYNTH_LON = 0.0  # prime meridian for all synthetic observers

def _edge_timestamps() -> list[int]:
    """Deliberate edge cases (requirement a)."""
    edges = []
    def u(y, mo, d, h=0, mi=0):
        return int(datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp())
    # 2026 solstices / equinoxes (approx UTC)
    edges += [u(2026, 3, 20, 14, 46), u(2026, 6, 21, 8, 25),
              u(2026, 9, 23, 0, 6), u(2026, 12, 21, 20, 50)]
    # New / full moons 2026 (approx)
    edges += [u(2026, 1, 18, 19, 53), u(2026, 2, 1, 22, 9),
              u(2026, 6, 29, 0, 0), u(2026, 7, 14, 0, 0)]
    # Ephemeris boundary dates (DE440s ~1849-2150)
    edges += [u(1850, 1, 1), u(2149, 12, 31, 23, 59)]
    # UTC edge cases: midnight, noon, 23:59
    edges += [u(2026, 6, 3, 0, 0), u(2026, 6, 3, 12, 0), u(2026, 6, 3, 23, 59)]
    # Minute-rounding boundaries (sub-minute should round identically)
    edges += [u(2026, 6, 3, 12, 0) + 1, u(2026, 6, 3, 12, 0) + 59]
    return edges

def _random_timestamps(n: int) -> list[int]:
    import random
    random.seed(8785)  # deterministic corpus
    base = datetime(1850, 1, 1, tzinfo=timezone.utc)
    span_days = (datetime(2149, 12, 31, tzinfo=timezone.utc) - base).days
    out = []
    for _ in range(n):
        dt = base + timedelta(days=random.randint(0, span_days),
                              seconds=random.randint(0, 86399))
        out.append(int(dt.timestamp()))
    return out


def main():
    from app import celestial_witness as cw
    if not cw._skyfield_available():
        print("ERROR: Skyfield + DE440s ephemeris required. "
              "Run scripts/fetch_ephemeris.ps1 and pip install skyfield.")
        sys.exit(1)

    timestamps = _edge_timestamps() + _random_timestamps(2000 - len(_edge_timestamps()))
    entries = []
    for i, tsx in enumerate(timestamps):
        g = cw.compute_global_layer(tsx)
        if not g.get("available"):
            continue
        entry = {"timestamp_unix": tsx, "rounded_ts": cw.round_timestamp(tsx),
                 "global": g}
        # location layer for a rotating synthetic latitude
        lat = SYNTH_LATS[i % len(SYNTH_LATS)]
        loc = cw.compute_location_layer(tsx, lat, SYNTH_LON)
        if loc.get("available"):
            entry["synthetic_lat"] = lat
            entry["synthetic_lon"] = SYNTH_LON
            entry["location"] = loc
        entries.append(entry)

    corpus = {
        "format_version": cw.WITNESS_FORMAT_VERSION,
        "ephemeris": cw.WITNESS_EPHEMERIS,
        "precision": cw.WITNESS_PRECISION,
        "granularity_seconds": cw.WITNESS_TIME_GRANULARITY_SECONDS,
        "note": ("Celestial witness oracle. SYNTHETIC latitudes only -- never "
                 "the operator's real location. Edge cases + random coverage. "
                 "The compute module + verification path must reproduce every "
                 "value at the stated precision."),
        "synthetic_latitudes": SYNTH_LATS,
        "entry_count": len(entries),
        "entries": entries,
    }
    OUT.write_text(json.dumps(corpus, indent=2))
    print(f"Wrote {len(entries)} corpus entries to {OUT}")


if __name__ == "__main__":
    main()
