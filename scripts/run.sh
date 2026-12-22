#!/usr/bin/env bash
# Launch HOM3 on macOS / Linux. Mirror of run.ps1.
#   ./scripts/run.sh            # ephemeral port (screen-share-leak defense)
#   ./scripts/run.sh --open     # also opens it in the browser (the launchers do this)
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

# One HOM3 at a time on one data folder: a second start opens the first one
RUNNING="$(python -c 'from app import runtime_port; print(runtime_port.already_running() or "")')"
if [ -n "${RUNNING}" ]; then
  echo "HOM3 is already running: http://127.0.0.1:${RUNNING}"
  if [ "${1:-}" = "--open" ]; then python scripts/open_when_ready.py "${RUNNING}" >/dev/null 2>&1 || true; fi
  exit 0
fi

# Resolve port via the same module Windows uses (writes data/runtime-port)
PORT="$(python -c 'from app import runtime_port; print(runtime_port.resolve_listen_port())')"
echo "HOM3 listening on http://127.0.0.1:${PORT}"
echo "Open that address in your browser if it does not open by itself. Ctrl-C stops HOM3."
if [ "${1:-}" = "--open" ]; then
  # Waits until HOM3 answers, then opens the page
  python scripts/open_when_ready.py "${PORT}" >/dev/null 2>&1 &
fi
# The note of the port goes away when HOM3 ends, as in run.ps1
trap 'python -c "from app import runtime_port; runtime_port.clear_port_file()" 2>/dev/null || true' EXIT
# The last flag caps how long Ctrl-C waits for open requests, as run.ps1 does
python -m uvicorn app.main:app --host 127.0.0.1 --port "${PORT}" --timeout-graceful-shutdown 3
