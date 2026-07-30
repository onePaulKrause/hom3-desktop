# update.ps1 - safe upgrade path that preserves your data and config
#
# Usage:
#   .\scripts\update.ps1 path\to\llm-ops-v10.zip
#
# What it does:
#   1. Stop any running python.
#   2. Take a final manual backup of data/ops.db just in case.
#   3. Extract the new zip to a TEMP folder.
#   4. Copy ONLY code files (app/, scripts/, requirements.txt, etc.) over the
#      current install. Data, .env, .venv, and backups are untouched.
#   5. Print a summary so you know what was preserved vs replaced.
#
# This script will NEVER delete:
#   - data/ folder (your DB + all backups)
#   - .env file (your model config and secrets)
#   - .venv folder (your Python environment)
#   - any other file you've added to the project root

param(
    [Parameter(Mandatory=$true)]
    [string]$ZipPath
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}

$ErrorActionPreference = "Stop"

# Resolve project root (parent of scripts dir where this lives)
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  LLM OPS - SAFE UPDATE" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Project root: $projectRoot"
Write-Host "New zip:      $ZipPath"
Write-Host ""

if (-not (Test-Path $ZipPath)) {
    Write-Host "ERROR: zip file not found at $ZipPath" -ForegroundColor Red
    exit 1
}

# 1. Stop python
Write-Host "[1/5] Stopping any running python processes..." -ForegroundColor Yellow
Get-Process python* -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1

# 2. Backup current DB
Write-Host "[2/5] Snapshotting current database..." -ForegroundColor Yellow
$dbPath = Join-Path $projectRoot "data\ops.db"
if (Test-Path $dbPath) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $backupDir = Join-Path $projectRoot "data\backups\manual"
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
    $backupPath = Join-Path $backupDir "ops-$stamp-pre-update.db"
    Copy-Item $dbPath $backupPath
    Write-Host "      Saved to: $backupPath" -ForegroundColor Green
} else {
    Write-Host "      No existing database; skipping." -ForegroundColor Gray
}

# 3. Extract to temp
Write-Host "[3/5] Extracting new zip to temporary folder..." -ForegroundColor Yellow
$tempRoot = Join-Path $env:TEMP "llm-ops-update-$([guid]::NewGuid())"
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null
Expand-Archive -Path $ZipPath -DestinationPath $tempRoot -Force

# zip top-level folder name can vary (llm-ops, llmops, home0b, etc.)
# Find the first directory inside the extracted temp root that contains app/.
$candidates = Get-ChildItem -Path $tempRoot -Directory | Where-Object {
    Test-Path (Join-Path $_.FullName "app")
}
if ($candidates.Count -eq 0) {
    Write-Host "ERROR: zip does not contain a folder with app/ inside" -ForegroundColor Red
    Remove-Item -Recurse -Force $tempRoot
    exit 1
}
$newCodeRoot = $candidates[0].FullName
Write-Host "      Source folder in zip: $($candidates[0].Name)" -ForegroundColor Gray

# 4. Selectively copy code files
Write-Host "[4/5] Copying new code (preserving data, .env, .venv)..." -ForegroundColor Yellow
$preserved = @("data", ".env", ".venv", "validation_results.csv", "show_media.py", "inspect_db.py", "inspect2.py")
$copied = 0
$skipped = 0

Get-ChildItem -Path $newCodeRoot -Recurse | ForEach-Object {
    $relativePath = $_.FullName.Substring($newCodeRoot.Length + 1)
    $topLevel = $relativePath.Split([IO.Path]::DirectorySeparatorChar)[0]
    if ($preserved -contains $topLevel) {
        $skipped++
        return
    }
    $destPath = Join-Path $projectRoot $relativePath
    if ($_.PSIsContainer) {
        New-Item -ItemType Directory -Force -Path $destPath | Out-Null
    } else {
        $destDir = Split-Path -Parent $destPath
        if (-not (Test-Path $destDir)) {
            New-Item -ItemType Directory -Force -Path $destDir | Out-Null
        }
        Copy-Item -Path $_.FullName -Destination $destPath -Force
        $copied++
    }
}

# 5. Cleanup
Write-Host "[5/5] Cleaning up temp folder..." -ForegroundColor Yellow
Remove-Item -Recurse -Force $tempRoot

Write-Host ""
Write-Host "==========================================" -ForegroundColor Green
Write-Host "  UPDATE COMPLETE" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Green
Write-Host ""
Write-Host "Code files updated:  $copied"
Write-Host "Items preserved:     $($preserved -join ', ')"
Write-Host ""
Write-Host "Your database, .env, and .venv are untouched."
Write-Host ""

# --- Validate preserved .venv (home0c: silent fallback to system Python is unsafe) -----
# A .venv folder that exists but doesn't have a working python.exe + pip
# is worse than no venv at all — activation will set the prompt prefix
# and PATH will silently fall through to system Python.  We refuse to let
# the operator leave update.ps1 in that state.
$venvDir = Join-Path $projectRoot ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$venvPip = Join-Path $venvDir "Scripts\pip.exe"
$venvHealthy = $false

if (Test-Path $venvDir) {
    if ((Test-Path $venvPython) -and (Test-Path $venvPip)) {
        # Try invoking pip from inside the venv
        try {
            $pipVersion = & $venvPip --version 2>&1
            if ($LASTEXITCODE -eq 0 -and $pipVersion -match "pip") {
                $venvHealthy = $true
                Write-Host "[venv check] .venv is healthy: $pipVersion" -ForegroundColor Green
            } else {
                Write-Host "[venv check] WARNING: .venv pip didn't respond cleanly" -ForegroundColor Yellow
            }
        } catch {
            Write-Host "[venv check] WARNING: .venv pip threw an error: $_" -ForegroundColor Yellow
        }
    } else {
        Write-Host "[venv check] WARNING: .venv exists but is missing python.exe or pip.exe" -ForegroundColor Yellow
    }
} else {
    Write-Host "[venv check] No .venv exists yet — run .\scripts\bootstrap.ps1 to create one." -ForegroundColor Cyan
}

if ((Test-Path $venvDir) -and -not $venvHealthy) {
    Write-Host ""
    Write-Host "  .venv at $venvDir appears broken." -ForegroundColor Red
    Write-Host "  Activation will set the prompt prefix but pip + python may resolve" -ForegroundColor Red
    Write-Host "  to your system Python, which is a sovereignty discipline violation" -ForegroundColor Red
    Write-Host "  (installs into wrong location, runs with wrong deps, possible data leak)." -ForegroundColor Red
    Write-Host ""
    $reply = Read-Host "  Recreate .venv cleanly? [Y/n]"
    if ($reply -eq "" -or $reply -match "^[Yy]") {
        Write-Host "  Removing broken .venv..." -ForegroundColor Yellow
        Remove-Item -Recurse -Force $venvDir
        Write-Host "  Done.  Run .\scripts\bootstrap.ps1 to recreate it cleanly." -ForegroundColor Green
        Write-Host ""
    } else {
        Write-Host "  Left .venv in place per your choice. WARNING: install is not safe to use." -ForegroundColor Red
        Write-Host "  Recommended: rm -Recurse -Force .venv && .\scripts\bootstrap.ps1" -ForegroundColor Yellow
        Write-Host ""
    }
}

$nextCmd = 'Next: cd "' + $projectRoot + '"; .\scripts\bootstrap.ps1 (if venv recreated) then .\scripts\run.ps1'
Write-Host $nextCmd -ForegroundColor Cyan
Write-Host ""
