#!/bin/bash
# ============================================================
#  HOM3 - Linux installer (run from HOM3.sh, or directly)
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
  if [ "$(sha256sum "$2.part" | cut -d' ' -f1)" != "$3" ]; then
    rm -f "$2.part"; warn "the downloaded file is not the expected one"; return 1
  fi
  mv -f "$2.part" "$2"
}

say_step "HOM3 install - your machine, your AI, your rules"
echo "  Every optional step can be skipped."

# --- 1. The HOM3 environment (automatic) ---
say_step "1/4 Building the HOM3 environment (automatic, one time)"
bash scripts/bootstrap.sh || { warn "setup stopped - the message above says why"; read -r -p "  Press Enter to close "; exit 1; }
ok "environment ready"

# --- 2. Voice (SKIPPABLE) ---
say_step "2/4 Voice (optional)"
VW="firstmate/models/whisper/ggml-base.en.bin"
VP="firstmate/models/piper/voices/en_US-amy-medium.onnx"
if [ ! -x firstmate/models/whisper/whisper-cli ] || [ ! -x firstmate/models/piper/piper ]; then
  echo "  First Mate's voice needs two programs that HOM3 does not bundle for Linux:"
  echo "  whisper.cpp and Piper. docs/INSTALL_LINUX.txt says where they go."
  warn "skipped - everything else works without them"
elif [ -f "$VW" ] && [ -f "$VP" ]; then
  ok "voice models present - hold SPACE and talk"
else
  read -r -p "  Download the missing voice files now (up to 210 MB)? [Y/n]: " vv
  case "${vv:-Y}" in
    n|N|s|S) warn "skipped - run scripts/install_linux.sh again to fetch them" ;;
    *) mkdir -p firstmate/models/whisper firstmate/models/piper/voices
       { [ -f "$VW" ] || get_checked "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin" "$VW" a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002; } \
         && { [ -f "$VP" ] || get_checked "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx" "$VP" b3a6e47b57b8c7fbe6a0ce2518161a50f59a9cdd8a50835c02cb02bdd6206c18; } \
         && ok "voice ready - hold SPACE and talk" || warn "download stopped - run scripts/install_linux.sh again to retry" ;;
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

# --- 4. App menu entry (SKIPPABLE) ---
say_step "4/4 Application menu entry"
read -r -p "  Add HOM3 to your application menu? [Y/n]: " d
if [ "${d:-Y}" != "n" ] && [ "${d:-Y}" != "N" ]; then
  APPDIR="$HOME/.local/share/applications"
  mkdir -p "$APPDIR"
  cat > "$APPDIR/hom3.desktop" << DESK
[Desktop Entry]
Type=Application
Name=HOM3
Comment=Your own root of trust, with an AI that acts under it
Exec="$(pwd)/HOM3.sh"
Path=$(pwd)
Terminal=true
Icon=$(pwd)/assets/HOM3_256.png
Categories=Utility;
DESK
  chmod +x "$APPDIR/hom3.desktop"
  ok "application menu -> HOM3 (and HOM3.sh in this folder always works)"
fi

say_step "Install complete"
echo "  Launch:     ./HOM3.sh here, or HOM3 in your app menu if you added it"
echo "  First boot: set your office PIN - that's your front door."
echo "  AI models:  optional - Settings -> MODELS connects the ones you choose."
echo "  Docs:       START_HERE.txt and docs/INSTALL_LINUX.txt"
if [ "${1:-}" != "--from-launcher" ]; then
  read -r -p "  Launch HOM3 now? [Y/n]: " go
  [ "${go:-Y}" != "n" ] && [ "${go:-Y}" != "N" ] && exec bash scripts/run.sh --open
fi
exit 0
