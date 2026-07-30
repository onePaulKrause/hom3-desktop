#!/usr/bin/env bash
# Safe upgrade on macOS / Linux. Mirror of update.ps1.
#   ./scripts/update.sh ~/Downloads/homev1t.zip
# NEVER touches: data/, .env, .venv, or anything you added to the root.
set -euo pipefail
cd "$(dirname "$0")/.."
ZIP="${1:?usage: ./scripts/update.sh path/to/home.zip}"

# stop any running instance (best-effort)
pkill -f "uvicorn app.main:app" 2>/dev/null || true

# backup the db just in case
if [ -f data/ops.db ]; then
  mkdir -p data/backups
  cp data/ops.db "data/backups/ops.db.$(date +%Y%m%d-%H%M%S).bak"
fi

TMP="$(mktemp -d)"
unzip -q "$ZIP" -d "$TMP"
SRC="$TMP/llmops"
[ -d "$SRC" ] || SRC="$TMP"

# copy ONLY code (preserve data/.env/.venv)
for item in app scripts docs requirements.txt; do
  if [ -e "$SRC/$item" ]; then
    rm -rf "./$item.incoming" 2>/dev/null || true
    cp -R "$SRC/$item" "./$item.incoming"
    rm -rf "./$item"
    mv "./$item.incoming" "./$item"
  fi
done
chmod +x scripts/*.sh 2>/dev/null || true
rm -rf "$TMP"
echo "Updated. Preserved: data/ .env .venv. Now run ./scripts/run.sh"
