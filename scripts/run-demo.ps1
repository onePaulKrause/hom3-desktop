# Launch the demo process on port 8889 with DEMO_MODE enabled
# Usage:  .\scripts\run-demo.ps1
#
# v21-demo: read-only, public-facing demo process
#   * Opens DB in SQLite read-only mode (cannot write even if buggy)
#   * Disables ALL background tasks (no Paulie picks, no scanners, no scrapers)
#   * Allowlist middleware: GET only, on a fixed path set
#   * Hides Settings/Sandbox/Media/Sales/Projects nav items
#   * Hides Paul/Paulie dollar amounts (shows % ROI only)
#   * Hides KILL/PWR buttons
#   * Stubs LLM calls
# Intended to be exposed via Cloudflare Tunnel + Cloudflare Access password gate.
# See DEMO_SETUP.md for tunnel + auth setup instructions.

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Stop"

if (-not (Test-Path ".\.venv\Scripts\Activate.ps1")) {
    Write-Host "No .venv found. Run .\scripts\setup.ps1 first." -ForegroundColor Red
    exit 1
}
& .\.venv\Scripts\Activate.ps1

# Load .env so config picks up overrides
if (Test-Path ".\.env") {
    Get-Content ".\.env" | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]*?)\s*=\s*(.*?)\s*$') {
            $name = $matches[1].Trim()
            $value = $matches[2].Trim('"').Trim("'")
            [Environment]::SetEnvironmentVariable($name, $value, "Process")
        }
    }
}

# Demo settings: read-only flag + port 8889
$env:DEMO_MODE = "1"
$env:DASHBOARD_PORT = "8889"

# Auto-bump if 8889 is occupied
$port = 8889
$bump = 5
while ($bump -gt 0) {
    $occ = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if (-not $occ) { break }
    Write-Host "   port $port busy, trying next" -ForegroundColor DarkYellow
    $port++; $bump--
}
if ($bump -eq 0) {
    Write-Host "No free port in 8889-8894 range" -ForegroundColor Red
    exit 1
}
$env:DASHBOARD_PORT = $port

$host_addr = "127.0.0.1"
Write-Host ""
Write-Host ">> LLM OPS CONSOLE -- DEMO MODE" -ForegroundColor Yellow
Write-Host "   http://${host_addr}:${port}" -ForegroundColor White
Write-Host "   read-only / allowlist middleware / no background tasks" -ForegroundColor DarkGray
Write-Host ""
Write-Host "   To expose publicly with password protection:" -ForegroundColor DarkGray
Write-Host "   See DEMO_SETUP.md (Cloudflare Tunnel + Cloudflare Access)" -ForegroundColor DarkGray
Write-Host ""

& python -m uvicorn app.main:app --host $host_addr --port $port
