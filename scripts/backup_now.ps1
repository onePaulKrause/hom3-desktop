# backup_now.ps1 — operator-initiated full backup with manifest.
#
# Copies the files in data/ (.db, .enc, .salt), the vault key in data/keys/
# and .env into data/backups/manual/snap-<version>-<timestamp>/  with a
# manifest recording the SHA-256 of every file plus version + timestamp.
# Media, library files and other folders in data/ are not in it: copy the
# whole data folder while HOM3 is stopped to keep everything.
#
# Usage:
#   .\scripts\backup_now.ps1
#   .\scripts\backup_now.ps1 -Label "before-rotation"   # custom label suffix

param(
    [string]$Label = ""
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir

# Read version from app/version.py
$verFile = Join-Path $projectRoot "app\version.py"
$verContent = Get-Content $verFile -Raw
$verMatch = [regex]::Match($verContent, 'VERSION\s*:\s*str\s*=\s*"([^"]+)"')
if (-not $verMatch.Success) {
    Write-Host "ERROR: could not read VERSION from app/version.py" -ForegroundColor Red
    exit 1
}
$version = $verMatch.Groups[1].Value

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$dirName = "snap-$version-$stamp"
if ($Label) { $dirName += "-$Label" }
$backupDir = Join-Path $projectRoot "data\backups\manual\$dirName"
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  HOM3 - manual backup" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Version:      $version"
Write-Host "Destination:  $backupDir"
Write-Host ""

# Files to back up: everything in data/ that ISN'T already a backup subdir
$dataDir = Join-Path $projectRoot "data"
$filesToBackup = @()

if (Test-Path $dataDir) {
    Get-ChildItem $dataDir -File -ErrorAction SilentlyContinue | ForEach-Object {
        $filesToBackup += $_.FullName
    }
}

# The vault key: without it the vault's secrets cannot be opened again
$keysDir = Join-Path $dataDir "keys"
if (Test-Path $keysDir) {
    Get-ChildItem $keysDir -File -ErrorAction SilentlyContinue | ForEach-Object {
        $filesToBackup += $_.FullName
    }
}

# Also .env
$envPath = Join-Path $projectRoot ".env"
if (Test-Path $envPath) { $filesToBackup += $envPath }

if ($filesToBackup.Count -eq 0) {
    Write-Host "  Nothing to back up (data/ is empty, no .env)" -ForegroundColor Yellow
    Remove-Item $backupDir -Force -ErrorAction SilentlyContinue
    exit 0
}

# Manifest accumulator
$manifest = [ordered]@{
    version = $version
    timestamp = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    label = $Label
    files = @()
}

Write-Host "Copying:" -ForegroundColor Yellow
foreach ($src in $filesToBackup) {
    $name = Split-Path -Leaf $src
    if ((Split-Path -Parent $src) -eq $keysDir) {
        $name = "keys\" + $name
        New-Item -ItemType Directory -Force -Path (Join-Path $backupDir "keys") | Out-Null
    }
    $dst = Join-Path $backupDir $name
    Copy-Item $src $dst -Force

    # Hash for manifest
    $hash = (Get-FileHash $dst -Algorithm SHA256).Hash.ToLower()
    $size = (Get-Item $dst).Length

    $manifest.files += [ordered]@{
        name = $name
        size_bytes = $size
        sha256 = $hash
    }
    Write-Host ("  ✓ {0,-30}  {1,10} bytes  sha256:{2}" -f $name, $size, $hash.Substring(0, 16)) -ForegroundColor Green
}

# Write manifest
$manifestPath = Join-Path $backupDir "manifest.json"
$manifest | ConvertTo-Json -Depth 4 | Set-Content $manifestPath -Encoding UTF8

Write-Host ""
Write-Host "Manifest:  $manifestPath" -ForegroundColor DarkGray
Write-Host ""
Write-Host "==========================================" -ForegroundColor Green
Write-Host "  BACKUP COMPLETE" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Green
Write-Host ""
Write-Host "  $($filesToBackup.Count) files backed up to:" -ForegroundColor White
Write-Host "    $backupDir" -ForegroundColor White
Write-Host ""
Write-Host "  To verify integrity later:" -ForegroundColor DarkGray
Write-Host "    Compare-Object (Get-FileHash <file>).Hash <manifest.sha256>" -ForegroundColor DarkGray
Write-Host ""
