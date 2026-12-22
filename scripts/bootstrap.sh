#!/usr/bin/env bash
# Sets up HOM3's environment on macOS / Linux. Safe to run again.
#
# Linux: installs the packages that come with HOM3 (vendored-wheels) with no
#   network. They are built for 64-bit Intel/AMD Linux, Python 3.12 and glibc
#   2.34 or later. If you remove or rename that folder, the same pinned
#   versions come from PyPI instead, and Python 3.11 or later will do.
# macOS: vendored-wheels holds no macOS packages, so the same pinned versions
#   come from PyPI. Needs Python 3.11 or later; HOM3 is built with 3.12.
#
#   ./scripts/bootstrap.sh
#   PYTHON=/path/to/python3.12 ./scripts/bootstrap.sh    # choose the Python
#
# Exit codes: 0 = ready, 2 = not ready (the message says why),
#             3 = the right Python was not found
set -euo pipefail
cd "$(dirname "$0")/.."

UNFINISHED="setup-not-finished.txt"
OS="$(uname -s)"
OFFLINE=0
if [ "$OS" != "Darwin" ] && ls vendored-wheels/*.whl >/dev/null 2>&1; then OFFLINE=1; fi

CODE=2
stop() {
  echo >&2
  for line in "$@"; do echo "  $line" >&2; done
  echo >&2
  exit "$CODE"
}

# Does this Python fit? With "why" it prints the reason it does not.
CHECK='
import platform, sys
offline, mode = sys.argv[1] == "1", sys.argv[2]
v = sys.version_info[:2]
why = ""
if offline:
    name, ver = platform.libc_ver()
    glibc = tuple(int(x) for x in ver.split(".")[:2] if x.isdigit()) if name == "glibc" else ()
    if v != (3, 12):
        why = "it is Python %d.%d, and the bundled packages need 3.12" % v
    elif platform.machine().lower() not in ("x86_64", "amd64") or sys.maxsize < 2 ** 32:
        why = "the bundled packages are for 64-bit Intel/AMD processors"
    elif glibc < (2, 34):
        why = "this system is older than the bundled packages (they need glibc 2.34)"
elif v < (3, 11):
    why = "it is Python %d.%d, and HOM3 needs 3.11 or later" % v
if mode == "why":
    print(why)
sys.exit(1 if why else 0)
'
fits() { "$1" -c "$CHECK" "$OFFLINE" ok >/dev/null 2>&1; }

PY=""
FOUND=""
pick() {
  for c in "$@"; do
    command -v "$c" >/dev/null 2>&1 || continue
    if fits "$c"; then PY="$c"; return 0; fi
    if [ -z "$FOUND" ]; then FOUND="$c does not fit: $("$c" -c "$CHECK" "$OFFLINE" why 2>/dev/null || true)."; fi
  done
  return 0
}

# --- .venv: keep one that works with the right Python ---
KEEP=0
if [ ! -f "$UNFINISHED" ] && [ -x ".venv/bin/python" ] && fits ".venv/bin/python" \
   && .venv/bin/python -m pip --version >/dev/null 2>&1; then KEEP=1; fi

# --- which Python: the one you name, or 3.12, or python3 ---
if [ "$KEEP" = 0 ]; then
  if [ -n "${PYTHON:-}" ]; then
    pick "$PYTHON"
  else
    pick python3.12 python3 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 python3.13
  fi
  if [ -z "$PY" ]; then
    CODE=3
    if [ "$OS" = "Darwin" ]; then
      stop "HOM3 needs Python 3.12 on this Mac. $FOUND" \
           "Open this page, download the macOS installer near the bottom, run it, then" \
           "start HOM3 again:" \
           "  https://www.python.org/downloads/release/python-31210/"
    fi
    if [ "$OFFLINE" = 1 ]; then
      stop "HOM3's bundled packages need 64-bit Python 3.12. $FOUND" \
           "Do one of these, then start HOM3 again:" \
           "  1. Install Python 3.12." \
           "       Ubuntu 24.04, Mint 22:  sudo apt install python3.12 python3.12-venv" \
           "       Fedora:                 sudo dnf install python3.12" \
           "  2. Or get the same pinned packages from the network (Python 3.11 or later):" \
           "       mv vendored-wheels vendored-wheels-off"
    fi
    stop "HOM3 needs Python 3.11 or later. $FOUND" \
         "Install it with your system's package manager, then start HOM3 again."
  fi
  "$PY" -c "import ensurepip" >/dev/null 2>&1 || stop \
    "$PY cannot make environments yet. On Debian, Ubuntu and Mint:" \
    "  sudo apt install python$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')-venv" \
    "Then start HOM3 again."
fi

# This file means setup has not finished. The launcher runs setup again while it exists.
echo "HOM3 setup has started and not finished. Start HOM3 again to run it again." > "$UNFINISHED"
if [ "$KEEP" = 0 ]; then
  echo "Making the .venv folder with $("$PY" --version 2>&1) ..."
  "$PY" -m venv --clear .venv || stop "Python could not make the .venv folder. The lines above say why."
fi

if [ "$OFFLINE" = 1 ]; then
  echo "Installing the packages that came with HOM3 (no network) ..."
  .venv/bin/python -m pip install --disable-pip-version-check --no-index --find-links vendored-wheels -r requirements.txt \
    || stop "The packages did not install. The lines above say why."
else
  echo "Installing the pinned packages from PyPI ..."
  .venv/bin/python -m pip install --disable-pip-version-check --prefer-binary -r requirements.lock.txt \
    || stop "The packages did not install. The lines above say why." \
            "Check the network and start HOM3 again. If a package had to be compiled, your" \
            "system needs its compiler tools (macOS: xcode-select --install)."
fi

rm -f "$UNFINISHED"
echo
echo "HOM3 is set up. Start it with HOM3.sh (Linux) or HOM3.command (macOS), or ./scripts/run.sh"
