# fetch_ephemeris.ps1 — downloads the JPL DE440s ephemeris again.
#
# HOM3 comes with this file (app/ephemeris/de440s.bsp, ~32MB) and computes the
# sky from it with no network. Run this only if the file is missing. It does
# nothing if the file is there and its size looks right.

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$ephemDir = Join-Path $repoRoot "app\ephemeris"
$dest = Join-Path $ephemDir "de440s.bsp"

if (-not (Test-Path $ephemDir)) {
    New-Item -ItemType Directory -Path $ephemDir | Out-Null
}

if (Test-Path $dest) {
    $size = (Get-Item $dest).Length
    if ($size -gt 30000000) {
        Write-Host "DE440s already present ($([math]::Round($size/1MB,1)) MB). Nothing to do." -ForegroundColor Green
        exit 0
    } else {
        Write-Host "Existing de440s.bsp looks incomplete; re-downloading..." -ForegroundColor Yellow
        Remove-Item $dest
    }
}

# JPL / NAIF authoritative source for DE440s.
$url = "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de440s.bsp"
Write-Host "Downloading DE440s ephemeris from JPL (~32MB)..." -ForegroundColor Cyan
Write-Host "  $url"
try {
    $ProgressPreference = "SilentlyContinue"
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $dest
} catch {
    Write-Host "Download failed: $_" -ForegroundColor Red
    Write-Host "You can also obtain de440s.bsp via Skyfield's loader and place it at:" -ForegroundColor Yellow
    Write-Host "  $dest"
    exit 1
}

$size = (Get-Item $dest).Length
$sha = (Get-FileHash $dest -Algorithm SHA256).Hash.ToLower()
Write-Host "Done. $([math]::Round($size/1MB,1)) MB" -ForegroundColor Green
Write-Host "SHA-256: $sha"
Write-Host "The celestial clock will compute offline from this file."
