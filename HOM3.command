#!/bin/bash
# HOM3 launcher (macOS): double-click me.
# First run: builds the environment. Every run after: just launches.
cd "$(dirname "$0")" || exit 1
if [ ! -d ".venv" ] || [ -f "setup-not-finished.txt" ]; then
  echo "First launch: setting up HOM3 (one time, a few minutes)..."
  bash scripts/install_mac.command --from-launcher || exit 1
fi
exec bash scripts/run.sh --open
