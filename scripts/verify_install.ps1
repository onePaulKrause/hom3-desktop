# verify_install.ps1 — pre-flight checks before install-fresh or update.
#
# Catches the conditions that bit you in the prior install:
#   - target directory state (empty / partial / full)
#   - existing chain data (.db / .enc / .salt presence)
#   - whether PASSWORDS.md has been printed
#   - python availability + version
#   - .venv state at both source and target
#
# Exit codes:
#   0 = all checks pass, safe to proceed
#   1 = warnings (proceed at operator's discretion)
#   2 = errors (do not proceed)
#
# Usage:
#   .\scripts\verify_install.ps1 [-From C:\path\to\source] [-Mode install|update]

param(
    [string]$From = "",
    [ValidateSet("install", "update", "any")]
    [string]$Mode = "any"
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Continue"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
$dataDir = Join-Path $projectRoot "data"

$warnings = @()
$errors = @()

function Add-Warn($msg) { $script:warnings += $msg; Write-Host "  ⚠  $msg" -ForegroundColor Yellow }
function Add-Err($msg)  { $script:errors += $msg;   Write-Host "  ✗  $msg" -ForegroundColor Red }
function Add-Ok($msg)   {                            Write-Host "  ✓  $msg" -ForegroundColor Green }
function Add-Info($msg) {                            Write-Host "  ·  $msg" -ForegroundColor DarkGray }

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  HOME — Install Pre-flight Check" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Mode:         $Mode"
Write-Host "Project root: $projectRoot"
if ($From) { Write-Host "Source:       $From" }
Write-Host ""

# --- Check 1: Python available --------------------------------------------
Write-Host "Python:" -ForegroundColor White
$py = Get-Command python -ErrorAction SilentlyContinue
if ($py) {
    $pyVer = & python --version 2>&1
    Add-Ok "Python on PATH: $pyVer"
} else {
    Add-Err "python not on PATH"
}
Write-Host ""

# --- Check 2: Project root structure --------------------------------------
Write-Host "Project layout:" -ForegroundColor White
$expected = @("app", "scripts", "tests", "requirements.txt", "README.HOME.md", "docs")
foreach ($name in $expected) {
    $p = Join-Path $projectRoot $name
    if (Test-Path $p) {
        Add-Ok "$name present"
    } else {
        Add-Err "$name MISSING — extraction may have failed"
    }
}
Write-Host ""

# --- Check 3: Target data/ state ------------------------------------------
Write-Host "Target data/ state:" -ForegroundColor White
if (-not (Test-Path $dataDir)) {
    Add-Info "data/ does not exist yet (clean state — install will create it)"
} else {
    $dbs   = @(Get-ChildItem $dataDir -Filter "*.db"   -File -ErrorAction SilentlyContinue)
    $encs  = @(Get-ChildItem $dataDir -Filter "*.enc"  -File -ErrorAction SilentlyContinue)
    $salts = @(Get-ChildItem $dataDir -Filter "*.salt" -File -ErrorAction SilentlyContinue)
    if ($dbs.Count -eq 0 -and $encs.Count -eq 0 -and $salts.Count -eq 0) {
        Add-Info "data/ exists but is empty (clean state)"
    } else {
        Add-Info ".db files: $($dbs.Count)   .enc files: $($encs.Count)   .salt files: $($salts.Count)"
        if ($encs.Count -gt 0 -and $salts.Count -gt 0) {
            Add-Ok "Device sub-key is provisioned (ceremony has run)"
            $hasChain = $true
        } elseif ($encs.Count -gt 0 -and $salts.Count -eq 0) {
            Add-Warn ".enc present without matching .salt — file pair incomplete"
        } elseif ($salts.Count -gt 0 -and $encs.Count -eq 0) {
            Add-Warn ".salt present without matching .enc — file pair incomplete"
        }
        if ($dbs.Count -gt 0) {
            Add-Ok "Chain data present ($($dbs.Count) .db files) — preserved by install"
            $hasChain = $true
        }
    }
}
Write-Host ""

# --- Check 4: .env state --------------------------------------------------
Write-Host "Environment config:" -ForegroundColor White
$envPath = Join-Path $projectRoot ".env"
if (Test-Path $envPath) {
    Add-Ok ".env present"
} else {
    if (Test-Path (Join-Path $projectRoot ".env.example")) {
        Add-Info "no .env — copy .env.example after install"
    } else {
        Add-Warn "no .env and no .env.example"
    }
}
Write-Host ""

# --- Check 5: venv state --------------------------------------------------
Write-Host "Python venv:" -ForegroundColor White
$venvActivate = Join-Path $projectRoot ".venv\Scripts\Activate.ps1"
if (Test-Path $venvActivate) {
    Add-Ok ".venv present at target"
} else {
    Add-Info "no .venv at target — install-fresh.ps1 will copy from source if -From provided"
}
Write-Host ""

# --- Check 6: Source state (only if -From given) --------------------------
if ($From) {
    Write-Host "Source state:" -ForegroundColor White
    if (-not (Test-Path $From)) {
        Add-Err "source path does not exist: $From"
    } else {
        Add-Ok "source path exists"
        $srcVenv = Join-Path $From ".venv"
        if (Test-Path $srcVenv) {
            Add-Ok "source has .venv (will be copied)"
        } else {
            Add-Warn "source has no .venv — will be created from scratch (slower)"
        }
        $srcEnv = Join-Path $From ".env"
        if (Test-Path $srcEnv) {
            Add-Ok "source has .env"
        } else {
            Add-Warn "source has no .env"
        }
        if ($From -eq $projectRoot) {
            Add-Err "source and target are the same path"
        }
    }
    Write-Host ""
}

# --- Check 7: PASSWORDS.md printed reminder -------------------------------
# We can't actually verify whether paper was printed, but we can put up a
# strong reminder for first-install mode (no existing chain).
if ($Mode -ne "update" -and -not $hasChain) {
    Write-Host "Operator readiness:" -ForegroundColor White
    Write-Host "  ?  About to run a one-time key ceremony." -ForegroundColor Yellow
    Write-Host "     Have you printed docs/PASSWORDS.md?" -ForegroundColor Yellow
    Write-Host "     The ceremony will produce a 24-word master mnemonic" -ForegroundColor Yellow
    Write-Host "     and 5 Shamir shares — paper-only, no transmission ever." -ForegroundColor Yellow
    Write-Host ""
}

# --- Summary --------------------------------------------------------------
Write-Host "==========================================" -ForegroundColor Cyan
if ($errors.Count -eq 0 -and $warnings.Count -eq 0) {
    Write-Host "  ALL CHECKS PASS — safe to proceed" -ForegroundColor Green
    Write-Host "==========================================" -ForegroundColor Cyan
    Write-Host ""
    exit 0
} elseif ($errors.Count -eq 0) {
    Write-Host "  $($warnings.Count) WARNING(S) — review before proceeding" -ForegroundColor Yellow
    Write-Host "==========================================" -ForegroundColor Cyan
    Write-Host ""
    exit 1
} else {
    Write-Host "  $($errors.Count) ERROR(S) — DO NOT PROCEED" -ForegroundColor Red
    Write-Host "==========================================" -ForegroundColor Cyan
    Write-Host ""
    foreach ($e in $errors) { Write-Host "  ✗ $e" -ForegroundColor Red }
    Write-Host ""
    exit 2
}
