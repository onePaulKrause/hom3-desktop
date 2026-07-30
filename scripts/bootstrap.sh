#!/usr/bin/env bash
# First-time setup on macOS / Linux. Mirror of bootstrap.ps1.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
echo "Creating .venv with $PY ..."
"$PY" -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
if [ -d "vendored-wheels" ] && ls vendored-wheels/*.whl >/dev/null 2>&1; then
    echo "  using vendored wheels (offline)"
    pip install --no-index --find-links vendored-wheels -r requirements.txt
else
    python -m pip install --upgrade pip
    REQ_ONLINE="requirements.txt"
    [ -f "requirements.lock.txt" ] && REQ_ONLINE="requirements.lock.txt"
    pip install -r "$REQ_ONLINE"
fi
echo "WELCOME HOM3! Start: bash HOM3.sh or ./scripts/run.sh"
echo
echo "Audio voice (Lite avatar) needs whisper + piper binaries for your OS in"
echo "  firstmate/models/{whisper,piper}/  (bare-named, no .exe on mac/Linux)."
echo "Ollama: install from ollama.com, then 'ollama pull qwen3:8b'."
