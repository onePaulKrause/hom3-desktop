#!/bin/bash
# ============================================================
#  HOM3 - macOS installer (double-click me, or run from HOM3.command)
#  Automates everything it can; every optional step can be skipped.
# ============================================================
set -u
cd "$(dirname "$0")/.." || exit 1
say_step(){ printf "\n\033[1;32m== %s ==\033[0m\n" "$1"; }
ok(){ printf "\033[0;32m  + %s\033[0m\n" "$1"; }
warn(){ printf "\033[0;33m  ! %s\033[0m\n" "$1"; }

# Downloads one file and keeps it only if it is exactly the expected one
get_checked(){ # url, destination, sha256
  curl -fL --progress-bar -o "$2.part" "$1" || { rm -f "$2.part"; return 1; }
  if [ "$(shasum -a 256 "$2.part" | cut -d' ' -f1)" != "$3" ]; then
    rm -f "$2.part"; warn "the downloaded file is not the expected one"; return 1
  fi
  mv -f "$2.part" "$2"
}

say_step "HOM3 install - your machine, your AI, your rules"
echo "  Every optional step can be skipped."

# --- 1. The HOM3 environment (automatic) ---
say_step "1/4 Building the HOM3 environment (one time, needs the network)"
bash scripts/bootstrap.sh
setup=$?
if [ "$setup" = 3 ]; then
  read -r -p "  Open the Python 3.12 page in your browser now? [Y/n]: " a
  case "${a:-Y}" in n|N) ;; *) open "https://www.python.org/downloads/release/python-31210/" ;; esac
  echo "  When Python 3.12 is installed, double-click HOM3.command again."
  read -r -p "  Press Enter to close "; exit 1
fi
if [ "$setup" != 0 ]; then warn "setup stopped - the message above says why"; read -r -p "  Press Enter to close "; exit 1; fi
ok "environment ready"

# --- 2. Voice (SKIPPABLE) ---
say_step "2/4 Voice (optional)"
VW="firstmate/models/whisper/ggml-base.en.bin"
VP="firstmate/models/piper/voices/en_US-amy-medium.onnx"
if [ ! -x firstmate/models/whisper/whisper-cli ] || [ ! -x firstmate/models/piper/piper ]; then
  echo "  First Mate's voice needs two programs that HOM3 does not bundle for macOS:"
  echo "  whisper.cpp and Piper. docs/INSTALL_MAC.txt says where they go."
  warn "skipped - everything else works without them"
elif [ -f "$VW" ] && [ -f "$VP" ]; then
  ok "voice models present - hold SPACE and talk"
else
  read -r -p "  Download the missing voice files now (up to 210 MB)? [Y/n]: " vv
  case "${vv:-Y}" in
    n|N|s|S) warn "skipped - run scripts/install_mac.command again to fetch them" ;;
    *) mkdir -p firstmate/models/whisper firstmate/models/piper/voices
       { [ -f "$VW" ] || get_checked "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin" "$VW" a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002; } \
         && { [ -f "$VP" ] || get_checked "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx" "$VP" b3a6e47b57b8c7fbe6a0ce2518161a50f59a9cdd8a50835c02cb02bdd6206c18; } \
         && ok "voice ready - hold SPACE and talk" || warn "download stopped - run scripts/install_mac.command again to retry" ;;
  esac
fi

# --- 3. License file (optional; never required to run) ---
say_step "3/4 License file (optional)"
if [ -f "data/license.json" ]; then
  ok "license file present"
else
  echo "  If you received license-<you>.json, save it as: $(pwd)/data/license.json"
  warn "no license file - HOM3 is fully functional regardless (updates need one)"
fi

# --- 4. Desktop shortcut (SKIPPABLE) ---
say_step "4/4 Desktop shortcut"
LINK="$HOME/Desktop/HOM3"
if [ -e "$LINK" ] && [ "$(readlink "$LINK")" != "$(pwd)/HOM3.command" ]; then
  warn "there is already something named HOM3 on your Desktop - left as it is"
else
  read -r -p "  Put a HOM3 launcher on your Desktop? [Y/n]: " d
  if [ "${d:-Y}" != "n" ] && [ "${d:-Y}" != "N" ]; then
    ln -sfn "$(pwd)/HOM3.command" "$LINK" 2>/dev/null \
      && ok "Desktop -> HOM3 (double-click to launch)" \
      || warn "couldn't write to the Desktop - start HOM3 with HOM3.command in this folder"
  fi
fi

say_step "Install complete"
echo "  Launch:     HOM3.command here, or HOM3 on your Desktop if you made the shortcut"
echo "  First boot: set your office PIN - that's your front door."
echo "  AI models:  optional - Settings -> MODELS connects the ones you choose."
echo "  Docs:       START_HERE.txt and docs/INSTALL_MAC.txt"
if [ "${1:-}" != "--from-launcher" ]; then
  read -r -p "  Launch HOM3 now? [Y/n]: " go
  [ "${go:-Y}" != "n" ] && [ "${go:-Y}" != "N" ] && exec bash scripts/run.sh --open
fi
exit 0
