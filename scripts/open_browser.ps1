# open_browser.ps1 - launch default browser to the running HOME instance
#
# home0h: with ephemeral ports the operator can't bookmark a URL. This script
# reads data/runtime-port and launches the OS default browser to the right URL.
#
# Usage:
#   .\scripts\open_browser.ps1

$ErrorActionPreference = "Stop"

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot   = Split-Path -Parent $scriptRoot
$portFile   = Join-Path $repoRoot "data\runtime-port"

if (-not (Test-Path $portFile)) {
    Write-Host "No runtime-port file found at $portFile" -ForegroundColor Red
    Write-Host "Is HOME running? Start with .\scripts\run.ps1 first." -ForegroundColor Yellow
    exit 1
}

$port = (Get-Content $portFile -Raw).Trim()
if (-not $port -or -not ($port -as [int])) {
    Write-Host "runtime-port contains invalid data: '$port'" -ForegroundColor Red
    exit 1
}

$url = "http://127.0.0.1:$port"
Write-Host "Opening browser to $url" -ForegroundColor Green
Start-Process $url
