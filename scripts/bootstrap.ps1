# bootstrap.ps1 — one-shot pre-ceremony bootstrap.
#
# Replaces the manual 6-step venv-create / install-deps / init-DB sequence
# with a single command.  Idempotent — safe to re-run.
#
# What this does:
#   1. Stops any running python (defensive)
#   2. Validates Python is available (3.10+ required)
#   3. Creates a fresh .venv if missing OR broken
#   4. Activates the venv (in this PowerShell session)
#   5. Upgrades pip
#   6. Installs requirements.txt (PyPI first, falls back to vendored-wheels/)
#   7. Runs db.init_db()
#   8. Reports READY FOR CEREMONY (or what's still missing)
#
# Usage:
#   .\scripts\bootstrap.ps1                # default: PyPI then vendored fallback
#   .\scripts\bootstrap.ps1 -OfflineOnly   # use only vendored wheels (no PyPI)
#   .\scripts\bootstrap.ps1 -Force         # delete existing .venv and recreate
#
# Exit codes:
#   0 = ready for ceremony
#   1 = warnings (proceed at operator's discretion)
#   2 = errors (do not proceed)

param(
    [switch]$OfflineOnly = $false,
    [switch]$Force = $false
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
Set-Location $projectRoot

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  HOME — bootstrap (pre-ceremony)" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Project: $projectRoot"
Write-Host ""

# --- Step 1: stop running python ---------------------------------------------
Write-Host "[1/7] Stopping any running python processes..." -ForegroundColor Yellow
Get-Process python, pythonw -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500

# --- Step 2: Python available + version --------------------------------------
Write-Host "[2/7] Checking Python..." -ForegroundColor Yellow
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    Write-Host "  ERROR: 'python' not on PATH. Install Python 3.10+ first." -ForegroundColor Red
    exit 2
}
$pyVerString = & python --version 2>&1
$pyVerMatch = [regex]::Match($pyVerString, "(\d+)\.(\d+)\.(\d+)")
if (-not $pyVerMatch.Success) {
    Write-Host "  ERROR: could not parse Python version: $pyVerString" -ForegroundColor Red
    exit 2
}
$major = [int]$pyVerMatch.Groups[1].Value
$minor = [int]$pyVerMatch.Groups[2].Value
if ($major -lt 3 -or ($major -eq 3 -and $minor -lt 10)) {
    Write-Host "  ERROR: Python $major.$minor is too old. Need 3.10+." -ForegroundColor Red
    exit 2
}
Write-Host "  $pyVerString" -ForegroundColor Green

# --- Step 3: venv create/validate --------------------------------------------
$venvDir = Join-Path $projectRoot ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$venvPip = Join-Path $venvDir "Scripts\pip.exe"
$venvActivate = Join-Path $venvDir "Scripts\Activate.ps1"

Write-Host "[3/7] Setting up venv..." -ForegroundColor Yellow

$needsCreate = $false
if ($Force -and (Test-Path $venvDir)) {
    Write-Host "  -Force: removing existing .venv" -ForegroundColor Yellow
    Remove-Item -Recurse -Force $venvDir
    $needsCreate = $true
} elseif (-not (Test-Path $venvDir)) {
    Write-Host "  no .venv yet — creating fresh" -ForegroundColor DarkGray
    $needsCreate = $true
} elseif (-not (Test-Path $venvPython) -or -not (Test-Path $venvPip)) {
    Write-Host "  .venv is broken (missing python or pip) — recreating" -ForegroundColor Yellow
    Remove-Item -Recurse -Force $venvDir
    $needsCreate = $true
} else {
    # Validate pip actually works inside it
    try {
        $pipVer = & $venvPip --version 2>&1
        if ($LASTEXITCODE -ne 0) {
            Write-Host "  .venv pip didn't respond — recreating" -ForegroundColor Yellow
            Remove-Item -Recurse -Force $venvDir
            $needsCreate = $true
        } else {
            Write-Host "  .venv is healthy: $pipVer" -ForegroundColor Green
        }
    } catch {
        Write-Host "  .venv pip threw an error — recreating" -ForegroundColor Yellow
        Remove-Item -Recurse -Force $venvDir
        $needsCreate = $true
    }
}

if ($needsCreate) {
    & python -m venv $venvDir
    if (-not (Test-Path $venvPython)) {
        Write-Host "  ERROR: venv creation failed" -ForegroundColor Red
        exit 2
    }
    Write-Host "  fresh .venv created" -ForegroundColor Green
}

# --- Step 4: activate (in current session) ----------------------------------
Write-Host "[4/7] Activating venv..." -ForegroundColor Yellow
& $venvActivate
$whichPip = (Get-Command pip -ErrorAction SilentlyContinue).Source
if ($whichPip -ne $venvPip) {
    Write-Host "  WARNING: pip resolves to $whichPip instead of $venvPip" -ForegroundColor Yellow
    Write-Host "  This is the silent-fallback failure mode. Aborting." -ForegroundColor Red
    exit 2
}
Write-Host "  pip: $whichPip" -ForegroundColor Green

# --- Step 5: upgrade pip -----------------------------------------------------
Write-Host "[5/7] Upgrading pip..." -ForegroundColor Yellow
if (-not $OfflineOnly -and -not (Test-Path (Join-Path $projectRoot "vendored-wheels"))) { & $venvPython -m pip install --upgrade pip --timeout 15 --quiet 2>&1 | Out-Null }
Write-Host "  done" -ForegroundColor Green

# --- Step 6: install requirements (with vendored-wheels fallback) -----------
Write-Host "[6/7] Installing dependencies..." -ForegroundColor Yellow

$reqFile = Join-Path $projectRoot "requirements.txt"
$lockFile = Join-Path $projectRoot "requirements.lock.txt"
$wheelsDir = Join-Path $projectRoot "vendored-wheels"
$hasVendored = (Test-Path $wheelsDir) -and ((Get-ChildItem $wheelsDir -Filter "*.whl" -ErrorAction SilentlyContinue).Count -gt 0)

if ($OfflineOnly -or $hasVendored) {
    if (-not $hasVendored) {
        Write-Host "  ERROR: -OfflineOnly but no vendored wheels in $wheelsDir" -ForegroundColor Red
        Write-Host "  Run .\scripts\cache_wheels.ps1 first (requires PyPI access once)" -ForegroundColor Yellow
        exit 2
    }
    Write-Host "  using vendored wheels only (no PyPI)" -ForegroundColor Cyan
    & $venvPython -m pip install -r $reqFile --no-index --find-links $wheelsDir --timeout 30
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  ERROR: offline install failed. Some wheels may be missing." -ForegroundColor Red
        exit 2
    }
} else {
    # Try PyPI first; fall back to vendored wheels on network failure
    Write-Host "  trying PyPI..." -ForegroundColor DarkGray
    $onlineReq = if (Test-Path $lockFile) { $lockFile } else { $reqFile }
    $pypiArgs = @("-m", "pip", "install", "-r", $onlineReq, "--only-binary", ":all:", "--no-binary", "crcmod", "--timeout", "60")
    if ($hasVendored) {
        # Also point pip at vendored wheels as fallback
        $pypiArgs += @("--find-links", $wheelsDir)
        Write-Host "  (with vendored-wheels/ as fallback)" -ForegroundColor DarkGray
    }
    & $venvPython @pypiArgs
    if ($LASTEXITCODE -ne 0) {
        if ($hasVendored) {
            Write-Host "  PyPI failed.  Retrying with vendored wheels only..." -ForegroundColor Yellow
            & $venvPython -m pip install -r $reqFile --no-index --find-links $wheelsDir --timeout 30
            if ($LASTEXITCODE -ne 0) {
                Write-Host "  ERROR: both PyPI and vendored install failed." -ForegroundColor Red
                exit 2
            }
        } else {
            Write-Host "  ERROR: PyPI install failed and no vendored wheels available." -ForegroundColor Red
            Write-Host "  Retry on a network with PyPI access, or run on a network that works." -ForegroundColor Yellow
            exit 2
        }
    }
}
Write-Host "  dependencies installed" -ForegroundColor Green

# --- Step 7: init DB --------------------------------------------------------
Write-Host "[7/7] Initializing database..." -ForegroundColor Yellow
$initOut = & $venvPython -c "import sys; sys.path.insert(0, '.'); from app import db; db.init_db(); print('init ok')" 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host "  ERROR: db.init_db() failed:" -ForegroundColor Red
    Write-Host "  $initOut" -ForegroundColor Red
    exit 2
}
Write-Host "  $initOut" -ForegroundColor Green

# --- Summary ---------------------------------------------------------------
Write-Host ""
Write-Host "==========================================" -ForegroundColor Green
Write-Host "  READY FOR CEREMONY" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Green
Write-Host ""
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host ""
Write-Host "  1. To explore the install without a ceremony (no PIN, inert mode):" -ForegroundColor White
Write-Host "       .\scripts\run.ps1" -ForegroundColor Yellow
Write-Host ""
Write-Host "  2. When ready for the one-time ceremony (paper + pen, ~45 min):" -ForegroundColor White
Write-Host "       .\scripts\backup_now.ps1            # pre-ceremony snapshot" -ForegroundColor Yellow
Write-Host "       python scripts\setup_keys.py        # the ceremony" -ForegroundColor Yellow
Write-Host "       python scripts\setup_pin.py         # (optional) room:office PIN" -ForegroundColor Yellow
Write-Host ""
Write-Host "  3. Daily workflow from then on:" -ForegroundColor White
Write-Host "       .\scripts\run.ps1                   # unlock with home PIN in UI" -ForegroundColor Yellow
Write-Host "       Ctrl-C  or  .\scripts\stop.ps1      # when done" -ForegroundColor Yellow
Write-Host ""
exit 0



