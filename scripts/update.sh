#!/usr/bin/env bash
# Safe upgrade on macOS / Linux. Mirror of update.ps1.
#   ./scripts/update.sh ~/Downloads/<new-version>.zip
# Copies the new version's files over this copy. NEVER touches data/, .env or
# .venv, and removes nothing you added.
set -euo pipefail

# The whole script is read before it runs, because it replaces itself.
main() {
  local zip="${1:?usage: ./scripts/update.sh path/to/new-version.zip}"
  local here tmp src pid dir item name
  [ -f "$zip" ] || { echo "ERROR: there is no file $zip" >&2; exit 1; }
  case "$zip" in /*) ;; *) zip="$PWD/$zip" ;; esac
  cd "$(dirname "$0")/.."
  here="$(pwd -P)"

  # Stop this copy if it is running. Another copy of HOM3 is left alone.
  for pid in $(pgrep -f "uvicorn app.main:app" 2>/dev/null || true); do
    dir="$(readlink "/proc/$pid/cwd" 2>/dev/null || lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' || true)"
    if [ "$dir" = "$here" ]; then kill "$pid" 2>/dev/null || true; fi
  done

  # Back up the database just in case
  if [ -f data/ops.db ]; then
    mkdir -p data/backups
    cp data/ops.db "data/backups/ops.db.$(date +%Y%m%d-%H%M%S).bak"
  fi

  tmp="$(mktemp -d)"
  unzip -q "$zip" -d "$tmp"
  src=""
  if [ -d "$tmp/app" ]; then
    src="$tmp"
  else
    for item in "$tmp"/*/; do
      if [ -d "${item}app" ]; then src="${item%/}"; break; fi
    done
  fi
  if [ -z "$src" ]; then
    rm -rf "$tmp"
    echo "ERROR: $zip has no folder with app/ inside; nothing was changed." >&2
    exit 1
  fi

  # Everything in the new version except data/, .env and .venv
  for item in "$src"/* "$src"/.[!.]*; do
    [ -e "$item" ] || continue
    name="$(basename "$item")"
    case "$name" in data|.env|.venv|__MACOSX) continue ;; esac
    cp -R "$item" ./
  done
  chmod +x HOM3.sh HOM3.command scripts/*.sh scripts/*.command HOM3.app/Contents/MacOS/HOM3 2>/dev/null || true
  rm -rf "$tmp"
  echo "The new files are in place. Kept as they were: data/ .env"

  # The new version may need new packages: this keeps a working .venv and adds them
  if ! bash scripts/bootstrap.sh; then
    echo "The message above says what the setup still needs. When that is done, run" >&2
    echo "./scripts/bootstrap.sh and then start HOM3." >&2
    exit 1
  fi
  echo "Updated."
}
main "$@"
exit
