#!/bin/bash
# fetch_ephemeris.sh: downloads the JPL DE440s ephemeris again (macOS / Linux).
# HOM3 comes with this file (app/ephemeris/de440s.bsp, ~32MB) and computes the
# sky from it with no network. Run this only if the file is missing.
set -u
cd "$(dirname "$0")/.." || exit 1
mkdir -p app/ephemeris
DEST="app/ephemeris/de440s.bsp"
if [ -f "$DEST" ] && [ "$(stat -f%z "$DEST" 2>/dev/null || stat -c%s "$DEST")" -gt 30000000 ]; then
  echo "DE440s already present. Nothing to do."; exit 0
fi
echo "Downloading DE440s (~32MB, one time)..."
if curl -fL --progress-bar -o "$DEST.part" "https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de440s.bsp"; then
  mv -f "$DEST.part" "$DEST"
  echo "Done. Start HOM3 again and the celestial witness computes from this file."
else
  rm -f "$DEST.part"
  echo "Download failed. Try again later; stars render without it."; exit 1
fi
