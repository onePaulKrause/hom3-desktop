#!/bin/bash
# fetch_ephemeris.sh — one-time download of the JPL DE440s ephemeris
# (~32MB) into app/ephemeris/ for fully-offline celestial computation.
# Mac/Linux mirror of fetch_ephemeris.ps1. Idempotent.
set -u
cd "$(dirname "$0")/.."
mkdir -p app/ephemeris
DEST="app/ephemeris/de440s.bsp"
if [ -f "$DEST" ] && [ "$(stat -f%z "$DEST" 2>/dev/null || stat -c%s "$DEST")" -gt 30000000 ]; then
  echo "DE440s already present. Nothing to do."; exit 0
fi
echo "Downloading DE440s (~32MB, one time — after this the sky is computed offline)…"
curl -L --progress-bar -o "$DEST" "https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de440s.bsp" \
  && echo "Done. Relaunch HOM3 and the celestial witness computes from local ephemeris." \
  || { echo "Download failed — try again later; stars render without it."; exit 1; }
