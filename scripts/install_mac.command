#!/bin/bash
# ============================================================
#  HOM3 — macOS installer  (double-click me, or run from HOM3.command)
#  Automates everything it can; offers a SKIP at every optional step.
# ============================================================
set -u
cd "$(dirname "$0")/.."
say_step(){ printf "\n\033[1;32m== %s ==\033[0m\n" "$1"; }
ok(){ printf "\033[0;32m  ✓ %s\033[0m\n" "$1"; }
warn(){ printf "\033[0;33m  ! %s\033[0m\n" "$1"; }

say_step "HOM3 install — your machine, your AI, your rules"
echo "  Every optional step can be skipped and finished later in Settings."

# --- 1. Python 3 (ships with macOS Command Line Tools) ---
say_step "1/5 Checking Python 3"
if command -v python3 >/dev/null 2>&1; then
  ok "python3 found: $(python3 --version 2>&1)"
else
  warn "python3 not found. macOS will offer Command Line Tools — click Install."
  xcode-select --install 2>/dev/null
  echo "  When that finishes, double-click this installer again."
  read -p "  Press Enter to exit…"; exit 1
fi

# --- 2. The HOM3 environment (automatic) ---
say_step "2/5 Building the HOM3 environment (automatic, one time)"
bash scripts/bootstrap.sh || { warn "bootstrap failed — see message above"; read -p "Enter to exit…"; exit 1; }
ok "environment ready"

# --- 3. Local AI (recommended; SKIPPABLE) ---
say_step "3/5 Local AI model (recommended — fully private, runs on this Mac)"
echo "  HOM3's voice runs on a local model. On Apple Silicon, 16GB+ handles"
echo "  an 8B model well; 32GB (M1 Max etc.) runs 14B comfortably."
if command -v ollama >/dev/null 2>&1 || [ -d "/Applications/Ollama.app" ]; then
  ok "Ollama is installed"
  read -p "  Pull a starter model now? [1] qwen3:8b  [2] qwen3:14b (32GB+)  [s]kip: " m
  case "${m:-s}" in
    1) (command -v ollama >/dev/null && ollama pull qwen3:8b) || open -a Ollama; ;;
    2) (command -v ollama >/dev/null && ollama pull qwen3:14b) || open -a Ollama; ;;
    *) warn "skipped — set up anytime in Settings → MODELS";;
  esac
else
  read -p "  Open the Ollama download page now? [y/N/s]kip: " a
  case "${a:-s}" in
    y|Y) open "https://ollama.com/download/mac"; echo "  Install it, then: ollama pull qwen3:8b — HOM3 will detect it.";;
    *) warn "skipped — HOM3 runs fine without AI; add it later in Settings → MODELS";;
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

# --- 5. Desktop shortcut (automatic; SKIPPABLE) ---
say_step "5/5 Desktop shortcut"
read -p "  Put a HOM3 launcher on your Desktop? [Y/n]: " d
if [ "${d:-Y}" != "n" ] && [ "${d:-Y}" != "N" ]; then
  ln -sf "$(pwd)/HOM3.command" "$HOME/Desktop/HOM3" 2>/dev/null \
    && ok "Desktop → HOM3 (double-click to launch)" \
    || warn "couldn't write to Desktop — launch via HOM3.command in this folder"
fi

say_step "Install complete"
echo "  Launch:    double-click HOM3 on your Desktop (or HOM3.command here)"
echo "  First boot: set your office PIN — that's your front door."
echo "  Talk:      open FIRST MATE (bottom-left), hold SPACE."
echo "             macOS will ask for the microphone once — that's the system."
echo "  Docs:      docs/INSTALL_MAC.txt and docs/USING_HOM3.txt"
if [ "${1:-}" != "--from-launcher" ]; then
  read -p "  Launch HOM3 now? [Y/n]: " go
  [ "${go:-Y}" != "n" ] && [ "${go:-Y}" != "N" ] && exec bash scripts/run.sh
fi
