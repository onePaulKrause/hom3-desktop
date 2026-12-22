# update.ps1 - safe upgrade path that preserves your data and config
#
# Usage:
#   .\scripts\update.ps1 path\to\<new-version>.zip
#
# What it does:
#   1. Stop this copy of HOM3 if it is running. Other programs are left alone.
#   2. Take a final manual backup of data/ops.db just in case.
#   3. Extract the new zip to a TEMP folder.
#   4. Copy ONLY code files (app/, scripts/, requirements.txt, etc.) over the
#      current install. Data, .env, .venv, and backups are untouched.
#   5. Print a summary so you know what was preserved vs replaced.
#   6. Run bootstrap.ps1, which adds any packages the new version needs.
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
Write-Host "  HOM3 - SAFE UPDATE" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Project root: $projectRoot"
Write-Host "New zip:      $ZipPath"
Write-Host ""

if (-not (Test-Path $ZipPath)) {
    Write-Host "ERROR: zip file not found at $ZipPath" -ForegroundColor Red
    exit 1
}

# 1. Stop this copy: only Python programs that run from this folder's .venv
Write-Host "[1/5] Stopping this copy of HOM3 if it is running..." -ForegroundColor Yellow
$venvPrefix = (Join-Path $projectRoot ".venv") + "\"
try {
    $mine = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -like "python*" -and (
            ([string]$_.ExecutablePath).StartsWith($venvPrefix, [StringComparison]::OrdinalIgnoreCase) -or
            ([string]$_.CommandLine).IndexOf($venvPrefix, [StringComparison]::OrdinalIgnoreCase) -ge 0)
    })
    foreach ($p in $mine) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
} catch {}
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
$tempRoot = Join-Path $env:TEMP "hom3-update-$([guid]::NewGuid())"
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null
Expand-Archive -Path $ZipPath -DestinationPath $tempRoot -Force

# zip top-level folder name can vary from one release to another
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
$preserved = @("data", ".env", ".venv")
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
Write-Host "Your database and .env are untouched."
Write-Host ""

# --- Packages: the new version may need new ones -------------------------------
# bootstrap.ps1 keeps a working .venv and adds what is missing, with no network.
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $projectRoot "scripts\bootstrap.ps1")
if ($LASTEXITCODE -ne 0) {
    Write-Host "The new files are in place. The message above says what the setup still needs." -ForegroundColor Yellow
    Write-Host "When that is done, run .\scripts\bootstrap.ps1 and then start HOM3." -ForegroundColor Yellow
    exit 1
}
Write-Host "Updated. Start HOM3 with HOM3.cmd (or .\scripts\run.ps1)" -ForegroundColor Cyan
Write-Host ""
