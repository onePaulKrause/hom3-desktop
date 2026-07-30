#!/usr/bin/env bash
# Launch HOME on macOS / Linux. Mirror of run.ps1.
#   ./scripts/run.sh            # ephemeral port (screen-share-leak defense)
#   HOME_PORT=8888 ./scripts/run.sh
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d ".venv" ]; then
  echo "No .venv found. Run ./scripts/bootstrap.sh first." >&2
  exit 1
fi
# shellcheck disable=SC1091
source .venv/bin/activate

# Load .env if present
if [ -f ".env" ]; then
  set -a; . ./.env; set +a
fi

# Resolve port via the same module Windows uses (writes data/runtime-port)
PORT="$(python -c 'from app import runtime_port; print(runtime_port.resolve_listen_port())')"
echo "HOME listening on http://127.0.0.1:${PORT}"
exec python -m uvicorn app.main:app --host 127.0.0.1 --port "${PORT}"
