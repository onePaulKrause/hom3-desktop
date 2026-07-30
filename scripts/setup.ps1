# ==============================================================
#  LLM Ops Console — Windows 11 setup
#  Run from PowerShell in the project root:
#    .\scripts\setup.ps1
#
#  What it does:
#    1. Checks Python 3.11+ and Ollama are installed
#    2. Creates a virtual environment in .\.venv
#    3. Installs Python dependencies
#    4. Writes a default .env file if none exists
#    5. Verifies the local model is pulled (doesn't auto-pull --
#       you decide which Qwen variant fits your 16GB)
# ==============================================================

$ErrorActionPreference = "Stop"

function Write-Step($msg) {
    Write-Host ""
    Write-Host "▸ $msg" -ForegroundColor Cyan
}

function Write-OK($msg) {
    Write-Host "  ✓ $msg" -ForegroundColor Green
}

function Write-Warn($msg) {
    Write-Host "  ! $msg" -ForegroundColor Yellow
}

function Fail($msg) {
    Write-Host "  ✗ $msg" -ForegroundColor Red
    exit 1
}

# ---------- python ----------
Write-Step "Checking Python"
try {
    $pyVersion = & python --version 2>&1
    if ($pyVersion -notmatch "Python 3\.(1[1-9]|[2-9]\d)") {
        Fail "Need Python 3.11+. Found: $pyVersion. Install from https://www.python.org/"
    }
    Write-OK $pyVersion
} catch {
    Fail "Python not found on PATH. Install from https://www.python.org/"
}

# ---------- ollama ----------
Write-Step "Checking Ollama"
try {
    $ollamaVersion = & ollama --version 2>&1
    Write-OK $ollamaVersion
} catch {
    Fail "Ollama not found. Install from https://ollama.com/download/windows"
}

# Check the daemon is running
try {
    $null = Invoke-WebRequest -Uri "http://localhost:11434/api/tags" -UseBasicParsing -TimeoutSec 3
    Write-OK "Ollama daemon responding on :11434"
} catch {
    Write-Warn "Ollama daemon not responding. Start it with:  ollama serve"
    Write-Warn "(or just launch the Ollama desktop app)"
}

# ---------- venv ----------
Write-Step "Creating virtual environment in .venv"
if (Test-Path ".\.venv") {
    Write-OK ".venv already exists"
} else {
    & python -m venv .venv
    Write-OK ".venv created"
}

Write-Step "Activating venv and installing dependencies"
& .\.venv\Scripts\Activate.ps1
& python -m pip install --upgrade pip --quiet
& python -m pip install -r requirements.txt --quiet
Write-OK "dependencies installed"

# ---------- .env ----------
Write-Step "Checking .env"
if (-not (Test-Path ".\.env")) {
    Copy-Item ".\.env.example" ".\.env"
    Write-OK ".env created from .env.example — edit to tune budgets & model names"
} else {
    Write-OK ".env already present"
}

# ---------- models ----------
Write-Step "Checking available Ollama models"
try {
    $models = & ollama list 2>&1
    Write-Host $models
    Write-Warn "If your target LOCAL_MODEL isn't listed, pull it now, e.g.:"
    Write-Host "    ollama pull qwen3:8b" -ForegroundColor Gray
    Write-Warn "For Kimi cloud, first run:"
    Write-Host "    ollama signin" -ForegroundColor Gray
    Write-Host "    ollama pull kimi-k2:1t-cloud" -ForegroundColor Gray
} catch {
    Write-Warn "Could not list models"
}

Write-Host ""
Write-Host "═══════════════════════════════════════════════════" -ForegroundColor Green
Write-Host " Setup complete. To start the console:" -ForegroundColor Green
Write-Host "   .\scripts\run.ps1" -ForegroundColor White
Write-Host " Then open: http://127.0.0.1:8888" -ForegroundColor White
Write-Host "═══════════════════════════════════════════════════" -ForegroundColor Green
