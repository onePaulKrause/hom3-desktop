# cache_wheels.ps1 — download the sovereignty-stack wheels into vendored-wheels/.
#
# Run this ONCE on a machine with PyPI access.  From then on, future
# installs of this HOME codebase can run with bootstrap.ps1 -OfflineOnly
# and never touch PyPI for these four packages.
#
# Why: PyPI reachability is outside operator's control (corporate firewalls,
# VPN inspection, ISP issues, PyPI regional outages).  Sovereignty discipline
# applied to package management means we don't trust an external service to
# be reachable when we need it.
#
# What gets cached:
#   - bip-utils            (BIP39/BIP32 derivation)
#   - argon2-cffi          (Argon2id PIN hashing)
#   - shamir-mnemonic      (SLIP-39 shares)
#   - opentimestamps-client (OTS anchor submission)
#
# Plus their transitive dependencies (cryptography, ecdsa, etc.) so the
# offline install path can resolve everything without network.
#
# Usage:
#   .\scripts\cache_wheels.ps1
#   .\scripts\cache_wheels.ps1 -Force   # re-download even if already cached
#
# Then commit/snapshot vendored-wheels/ so it travels with future installs.

param(
    [switch]$Force = $false
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Continue"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
$wheelsDir = Join-Path $projectRoot "vendored-wheels"
$reqFile = Join-Path $projectRoot "requirements.txt"

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  HOME — wheel cache" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Caches dependencies into vendored-wheels/ so future installs"
Write-Host "can run offline.  Run this once on a network with PyPI access."
Write-Host ""

if (-not (Test-Path $reqFile)) {
    Write-Host "ERROR: requirements.txt not found at $reqFile" -ForegroundColor Red
    exit 1
}

if ((Test-Path $wheelsDir) -and -not $Force) {
    $existing = @(Get-ChildItem $wheelsDir -Filter "*.whl" -ErrorAction SilentlyContinue)
    if ($existing.Count -gt 0) {
        Write-Host "vendored-wheels/ already has $($existing.Count) wheel(s)." -ForegroundColor Yellow
        Write-Host "Use -Force to re-download." -ForegroundColor DarkGray
        Write-Host ""
        Write-Host "Existing wheels:" -ForegroundColor DarkGray
        foreach ($w in $existing) {
            Write-Host "  $($w.Name)" -ForegroundColor DarkGray
        }
        Write-Host ""
        exit 0
    }
}

New-Item -ItemType Directory -Force -Path $wheelsDir | Out-Null

# Use venv pip if available; otherwise system pip
$venvPip = Join-Path $projectRoot ".venv\Scripts\pip.exe"
if (Test-Path $venvPip) {
    $pipCmd = $venvPip
    Write-Host "Using venv pip: $pipCmd" -ForegroundColor DarkGray
} else {
    $pipCmd = "pip"
    Write-Host "Using system pip (no venv detected)" -ForegroundColor DarkGray
}
Write-Host ""

Write-Host "Downloading wheels (binary only)..." -ForegroundColor Yellow
& $pipCmd download -r $reqFile --only-binary ":all:" --dest $wheelsDir --timeout 60

if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "ERROR: wheel download failed." -ForegroundColor Red
    Write-Host "Check that PyPI is reachable: Test-NetConnection pypi.org -Port 443" -ForegroundColor Yellow
    exit 2
}

$count = @(Get-ChildItem $wheelsDir -Filter "*.whl").Count
$sizeMB = [math]::Round((Get-ChildItem $wheelsDir -Filter "*.whl" |
                        Measure-Object -Property Length -Sum).Sum / 1MB, 1)

Write-Host ""
Write-Host "==========================================" -ForegroundColor Green
Write-Host "  WHEELS CACHED" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Green
Write-Host ""
Write-Host "  Cached: $count wheels  ($sizeMB MB)" -ForegroundColor White
Write-Host "  Location: $wheelsDir" -ForegroundColor DarkGray
Write-Host ""
Write-Host "  Future installs can now run offline:" -ForegroundColor Cyan
Write-Host "    .\scripts\bootstrap.ps1 -OfflineOnly" -ForegroundColor Yellow
Write-Host ""
Write-Host "  Commit vendored-wheels/ if you want it to travel with the repo." -ForegroundColor DarkGray
Write-Host ""
