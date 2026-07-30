#!/bin/bash
# ============================================================
#  HOM3 — Linux installer (run from HOM3.sh, or directly)
#  Automates everything it can; SKIP at every optional step.
# ============================================================
set -u
cd "$(dirname "$0")/.."
say_step(){ printf "\n\033[1;32m== %s ==\033[0m\n" "$1"; }
ok(){ printf "\033[0;32m  ✓ %s\033[0m\n" "$1"; }
warn(){ printf "\033[0;33m  ! %s\033[0m\n" "$1"; }

say_step "HOM3 install — your machine, your AI, your rules"
echo "  Every optional step can be skipped and finished later in Settings."

# --- 1. Python 3 + venv ---
say_step "1/5 Checking Python 3"
if command -v python3 >/dev/null 2>&1; then
  ok "python3 found: $(python3 --version 2>&1)"
  if ! python3 -m venv --help >/dev/null 2>&1; then
    warn "python3-venv missing. Debian/Ubuntu: sudo apt install python3-venv python3-pip"
    warn "Fedora: sudo dnf install python3-pip   Arch: pacman -S python-pip"
    read -p "  Install it in another terminal, then press Enter to continue (or Ctrl-C)…"
  fi
else
  warn "python3 not found. Debian/Ubuntu: sudo apt install python3 python3-venv python3-pip"
  read -p "  Install it, then run this again. Enter to exit…"; exit 1
fi

# --- 2. The HOM3 environment (automatic) ---
say_step "2/5 Building the HOM3 environment (automatic, one time)"
bash scripts/bootstrap.sh || { warn "bootstrap failed — see message above"; read -p "Enter to exit…"; exit 1; }
ok "environment ready"

# --- 3. Local AI (recommended; SKIPPABLE) ---
say_step "3/5 Local AI model (recommended — fully private, runs on this machine)"
echo "  16GB RAM handles an 8B model well; 32GB runs 14B; 8GB: 3B class."
if command -v ollama >/dev/null 2>&1; then
  ok "Ollama is installed"
  read -p "  Pull a starter model now? [1] qwen3:8b  [2] qwen3:14b (32GB+)  [s]kip: " m
  case "${m:-s}" in
    1) ollama pull qwen3:8b ;;
    2) ollama pull qwen3:14b ;;
    *) warn "skipped — set up anytime in Settings → MODELS" ;;
  esac
else
  echo "  Ollama installs via their official script (this DOES fetch from"
  echo "  ollama.com — your explicit choice, skippable):"
  read -p "  Run it now? [y/N/s]kip: " a
  case "${a:-s}" in
    y|Y) curl -fsSL https://ollama.com/install.sh | sh && ok "Ollama installed" ;;
    *) warn "skipped — HOM3 runs fine without AI; add it later in Settings → MODELS" ;;
  esac
fi

# --- 3.5 Voice models (recommended; SKIPPABLE) ---
say_step "Voice models (~200MB once, then fully offline)"
VW="firstmate/models/whisper/ggml-base.en.bin"
VP="firstmate/models/piper/voices/en_US-amy-medium.onnx"
if [ -f "$VW" ] && [ -f "$VP" ]; then
  ok "voice models present"
else
  read -p "  Download them now so SPACE-to-talk works out of the box? [Y/n/s]kip: " vv
  if [ "${vv:-Y}" != "n" ] && [ "${vv:-Y}" != "N" ] && [ "${vv:-Y}" != "s" ]; then
    mkdir -p firstmate/models/whisper firstmate/models/piper/voices
    curl -L --progress-bar -o "$VW" "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin" \
      && curl -L --progress-bar -o "$VP" "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx" \
      && curl -L --progress-bar -o "$VP.json" "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx.json" \
      && ok "voice ready — hold SPACE and talk" || warn "download hiccup — finish later on the /setup page"
  else
    warn "skipped — the /setup page in HOM3 can fetch them anytime"
  fi
fi

# --- 4. License file (optional; never required to run) ---
say_step "4/5 License file (optional)"
if [ -f "data/license.json" ]; then
  ok "license file present"
else
  echo "  If you received license-<you>.json, drop it at: $(pwd)/data/license.json"
  warn "no license file — HOM3 is fully functional regardless (updates need one)"
fi

# --- 5. App menu + desktop entry (SKIPPABLE) ---
say_step "5/5 Application menu entry"
read -p "  Add HOM3 to your application menu? [Y/n]: " d
if [ "${d:-Y}" != "n" ] && [ "${d:-Y}" != "N" ]; then
  APPDIR="$HOME/.local/share/applications"
  mkdir -p "$APPDIR"
  cat > "$APPDIR/hom3.desktop" << DESK
[Desktop Entry]
Type=Application
Name=HOM3
Comment=Your own root of trust, with an AI that acts under it
Exec=$(pwd)/HOM3.sh
Path=$(pwd)
Terminal=true
Icon=$(pwd)/assets/HOM3_256.png
Categories=Utility;
DESK
  chmod +x "$APPDIR/hom3.desktop"
  ok "application menu → HOM3 (and HOM3.sh in this folder always works)"
fi

say_step "Install complete"
echo "  Launch:     HOM3 from your app menu (or ./HOM3.sh here)"
echo "  First boot: set your office PIN — that's your front door."
echo "  Talk:       open FIRST MATE (bottom-left), hold SPACE."
echo "  Docs:       docs/INSTALL_LINUX.txt and docs/USING_HOM3.txt"
if [ "${1:-}" != "--from-launcher" ]; then
  read -p "  Launch HOM3 now? [Y/n]: " go
  [ "${go:-Y}" != "n" ] && [ "${go:-Y}" != "N" ] && exec bash scripts/run.sh
fi
