# show_version.ps1 — print the version of THIS install without starting the app.
#
# Usage:
#   .\scripts\show_version.ps1
#
# Reads app/version.py directly so it works even if the app is broken,
# the venv is missing, or the database is locked.

$ErrorActionPreference = "Continue"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
$versionFile = Join-Path $projectRoot "app\version.py"

if (-not (Test-Path $versionFile)) {
    Write-Host "ERROR: app/version.py not found at $versionFile" -ForegroundColor Red
    exit 1
}

# Parse VERSION = "..." and BUILD_TS = "..." with simple regex
$content = Get-Content $versionFile -Raw
$versionMatch = [regex]::Match($content, 'VERSION\s*:\s*str\s*=\s*"([^"]+)"')
$buildMatch   = [regex]::Match($content, 'BUILD_TS\s*:\s*str\s*=\s*"([^"]+)"')

if (-not $versionMatch.Success) {
    Write-Host "ERROR: could not parse VERSION from app/version.py" -ForegroundColor Red
    exit 1
}

$version = $versionMatch.Groups[1].Value
$buildTs = if ($buildMatch.Success) { $buildMatch.Groups[1].Value } else { "unknown" }

Write-Host ""
Write-Host "  HOM3 version" -ForegroundColor Cyan
Write-Host "  ============" -ForegroundColor Cyan
Write-Host ""
Write-Host "  version:    $version" -ForegroundColor Green
Write-Host "  built:      $buildTs" -ForegroundColor DarkGray
Write-Host "  install:    $projectRoot" -ForegroundColor DarkGray
Write-Host ""

# If we can reach a running instance, also pull live state
$port = 0
$portFile = Join-Path $projectRoot "data\runtime-port"
if (Test-Path $portFile) { $port = [int](([string](Get-Content $portFile -Raw)).Trim() -as [int]) }
if ($port -eq 0) { $port = 8888 }
try {
    $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$port/api/version" `
                              -TimeoutSec 1 -UseBasicParsing -ErrorAction Stop
    $live = $resp.Content | ConvertFrom-Json
    Write-Host "  Live instance on port ${port}:" -ForegroundColor White
    Write-Host "    version:        $($live.version)" -ForegroundColor Green
    if ($live.chain_signer) {
        Write-Host "    chain signer:   $($live.chain_signer)..." -ForegroundColor DarkGray
    } else {
        Write-Host "    chain signer:   (session locked)" -ForegroundColor DarkYellow
    }
    Write-Host ""
} catch {
    Write-Host "  (no running instance on port $port)" -ForegroundColor DarkGray
    Write-Host ""
}
