# install-fresh.ps1 — first-time deployment of HOME (the Office room).
#
# Usage:
#   .\scripts\install-fresh.ps1 -From C:\path\to\existing\llm-ops
#
# Architecture (home0b, 2026-05-22):
#
#   The HOME chain begins WITH THE CEREMONY, not with copied data.
#   The source v22b install's .db files are NOT pulled across.  They
#   stay in v22b as the operator's pre-HOME forensic record.  The new
#   install starts with empty `data/`, runs `setup_keys.py` to derive
#   the device sub-key, and from then on every signed event goes into
#   the FRESH logbook.db.
#
#   What we DO bring across:
#     - .env (model config, port, optional secrets)
#     - .venv (Python environment, saves ~30s of pip install)
#
#   What we DO NOT bring across:
#     - data/*.db          → fresh chain begins with the ceremony
#     - data/*.enc, *.salt → device sub-key is per-device; new device, new key
#     - data/backups/*     → those are v22b backups, not HOME backups
#
#   This script is SAFE TO RERUN.  If target already has chain data
#   (any .db, .enc, or .salt files in data/), the script preserves
#   them and only attempts to copy .env / .venv.  Re-running will
#   never destroy the operator's signed history.
#
# Sequence:
#   1. Stop running python (defensive — your standard first step)
#   2. Source-side rollback snapshot (touches source ONLY; safe-by-design)
#   3. Bring .env + .venv across (non-destructive)
#   4. Refresh deps from requirements.txt
#   5. Verify modules import cleanly
#
# After this completes:
#   python scripts\setup_keys.py    # one-time ceremony per device
#   .\scripts\run.ps1               # daily — just PIN unlock from here on

param(
    [Parameter(Mandatory=$true)]
    [string]$From
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  HOME - FIRST-DEPLOY (home0b)" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Source (existing llm-ops):  $From"
Write-Host "Target (new HOME install):  $projectRoot"
Write-Host ""

if (-not (Test-Path $From)) {
    Write-Host "ERROR: source path not found: $From" -ForegroundColor Red
    exit 1
}
if (-not (Test-Path (Join-Path $From "data"))) {
    Write-Host "ERROR: source has no data/ dir; not a valid llm-ops install" -ForegroundColor Red
    exit 1
}
if ($From -eq $projectRoot) {
    Write-Host "ERROR: source and target are the same path" -ForegroundColor Red
    exit 1
}

# --- Pre-flight: check for existing chain data in target ---------------------
# This is the bug fix.  Previously the script tried to copy data/ from source
# and refused mid-way if target had .db files.  Now we accept that the target
# may have a chain already and treat that as the normal case for ANY re-run.

$dstData = Join-Path $projectRoot "data"
if (-not (Test-Path $dstData)) {
    New-Item -ItemType Directory -Force -Path $dstData | Out-Null
}

$targetDbFiles  = @(Get-ChildItem $dstData -Filter "*.db"   -File -ErrorAction SilentlyContinue)
$targetEncFiles = @(Get-ChildItem $dstData -Filter "*.enc"  -File -ErrorAction SilentlyContinue)
$targetSaltFiles= @(Get-ChildItem $dstData -Filter "*.salt" -File -ErrorAction SilentlyContinue)
$hasChainData = ($targetDbFiles.Count + $targetEncFiles.Count + $targetSaltFiles.Count) -gt 0

if ($hasChainData) {
    Write-Host "[note] Target already has chain data (DB/ENC/SALT files in data/)." -ForegroundColor Cyan
    Write-Host "       Preserving them.  This is safe; HOME never overwrites" -ForegroundColor Cyan
    Write-Host "       existing chain history during install." -ForegroundColor Cyan
    Write-Host ""
}

# --- Step 1: stop python -----------------------------------------------------
Write-Host "[1/5] Stopping any running python processes..." -ForegroundColor Yellow
Get-Process python* -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1

# --- Step 2: source-side snapshot (rollback safety) --------------------------
# Touches ONLY the source directory.  v22b stays usable as rollback.
Write-Host "[2/5] Snapshotting source database (source-side rollback)..." -ForegroundColor Yellow
$srcDb = Join-Path $From "data\ops.db"
if (Test-Path $srcDb) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $backupDir = Join-Path $From "data\backups\manual"
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
    $backupPath = Join-Path $backupDir "ops-$stamp-pre-home-deploy.db"
    Copy-Item $srcDb $backupPath
    Write-Host "      Saved to: $backupPath" -ForegroundColor Green
} else {
    Write-Host "      No source database; skipping." -ForegroundColor Gray
}

# --- Step 3: bring .env + .venv across (NEVER copy data/.db) -----------------
Write-Host "[3/5] Bringing .env + .venv across (data/ NOT copied — fresh chain)..." -ForegroundColor Yellow

$srcEnv = Join-Path $From ".env"
$dstEnv = Join-Path $projectRoot ".env"
if (Test-Path $srcEnv) {
    if (Test-Path $dstEnv) {
        Write-Host "      Target .env already exists; preserving." -ForegroundColor Cyan
    } else {
        Copy-Item -Path $srcEnv -Destination $dstEnv -Force
        Write-Host "      Copied .env" -ForegroundColor Green
    }
} else {
    Write-Host "      No .env at source; will need manual config." -ForegroundColor Yellow
}

$srcVenv = Join-Path $From ".venv"
$dstVenv = Join-Path $projectRoot ".venv"
if (Test-Path $srcVenv) {
    if (Test-Path $dstVenv) {
        Write-Host "      Target .venv already exists; skipping copy." -ForegroundColor Gray
    } else {
        Write-Host "      Copying .venv (this can take ~30s)..." -ForegroundColor DarkGray
        Copy-Item -Path $srcVenv -Destination $dstVenv -Recurse -Force
        Write-Host "      Copied .venv" -ForegroundColor Green
    }
} else {
    Write-Host "      No .venv at source. Run .\scripts\setup.ps1 after this." -ForegroundColor Yellow
}

# --- Step 4: refresh deps ----------------------------------------------------
Write-Host "[4/5] Installing/refreshing Python dependencies..." -ForegroundColor Yellow
if (Test-Path (Join-Path $projectRoot ".venv\Scripts\Activate.ps1")) {
    & (Join-Path $projectRoot ".venv\Scripts\Activate.ps1")
    & python -m pip install --quiet --upgrade pip
    & python -m pip install --quiet -r (Join-Path $projectRoot "requirements.txt")
    Write-Host "      Requirements installed" -ForegroundColor Green
} else {
    Write-Host "      No .venv to install into. Run .\scripts\setup.ps1 first." -ForegroundColor Yellow
}

# --- Step 5: verification ----------------------------------------------------
Write-Host "[5/5] Verifying install..." -ForegroundColor Yellow
Push-Location $projectRoot
try {
    $verifyOut = & python -c @"
import sys
sys.path.insert(0, '.')
from app import db, logbook, pin, keystore, ops_chain, keys, anchors, peers, vault
print('OK modules import:', 'db logbook pin keystore ops_chain keys anchors peers vault')
print('OK event kinds registered:', len(logbook.KIND_REGISTRY))
print('OK calendars configured:', len(anchors.CALENDARS))
"@ 2>&1
    Write-Host $verifyOut -ForegroundColor DarkGray
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "==========================================" -ForegroundColor Green
Write-Host "  FIRST-DEPLOY COMPLETE" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Green
Write-Host ""
Write-Host "Source preserved untouched at:    $From" -ForegroundColor White
Write-Host "New HOME install lives at:        $projectRoot" -ForegroundColor White
Write-Host ""

if ($hasChainData) {
    Write-Host "EXISTING CHAIN DATA PRESERVED." -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  This install already has signed history (.db / .enc / .salt files)." -ForegroundColor Cyan
    Write-Host "  No ceremony required.  Just start the app and enter your PIN." -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  Next steps:" -ForegroundColor Cyan
    Write-Host "    .\scripts\run.ps1" -ForegroundColor Yellow
    Write-Host "    → open http://127.0.0.1:8888" -ForegroundColor DarkGray
    Write-Host "    → click 'unlock' in Logbook Shelf, enter home PIN" -ForegroundColor DarkGray
    Write-Host ""
} else {
    Write-Host "FRESH INSTALL — ceremony required (ONE TIME)." -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  Next steps:" -ForegroundColor Cyan
    Write-Host "  1. PRINT docs/PASSWORDS.md first (in this repo)" -ForegroundColor White
    Write-Host "  2. Run the ceremony (one time, ~45 min, paper + pen):" -ForegroundColor White
    Write-Host "       python scripts\setup_keys.py" -ForegroundColor Yellow
    Write-Host "  3. (Optional) Set the room:office PIN for destructive-action gate:" -ForegroundColor White
    Write-Host "       python scripts\setup_pin.py --scope room:office" -ForegroundColor Yellow
    Write-Host "  4. Start the app:" -ForegroundColor White
    Write-Host "       .\scripts\run.ps1" -ForegroundColor Yellow
    Write-Host ""
}

Write-Host "  After the one-time ceremony, daily workflow is:" -ForegroundColor DarkGray
Write-Host "       stop python → (optionally) update.ps1 → run.ps1 → PIN unlock" -ForegroundColor DarkGray
Write-Host "  The master mnemonic stays on paper; you only ever type the PIN." -ForegroundColor DarkGray
Write-Host ""
