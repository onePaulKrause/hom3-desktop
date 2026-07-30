# Launch the LLM Ops Console
#
# home0h: ephemeral port by default for security (defeats screen-share leak).
#
# Usage:
#   .\scripts\run.ps1                  # ephemeral port (default)
#   .\scripts\run.ps1 -Port 8888       # fixed port (testing/dev)
#   $env:HOME_PORT = "8888"; .\scripts\run.ps1   # via env var
#
# Resolved port is written to data/runtime-port so other tools
# (lock.ps1, open_browser.ps1) can find the running instance.

param(
    [int]$Port = 0   # 0 = ephemeral
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Stop"

if (-not (Test-Path ".\.venv\Scripts\Activate.ps1")) {
    Write-Host "No .venv found. Run .\scripts\bootstrap.ps1 first." -ForegroundColor Red
    exit 1
}

& .\.venv\Scripts\Activate.ps1

# Load .env if present so config picks up overrides
if (Test-Path ".\.env") {
    Get-Content ".\.env" | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]*?)\s*=\s*(.*?)\s*$') {
            $name = $matches[1].Trim()
            $value = $matches[2].Trim('"').Trim("'")
            [Environment]::SetEnvironmentVariable($name, $value, "Process")
        }
    }
}

$host_addr = if ($env:DASHBOARD_HOST) { $env:DASHBOARD_HOST } else { "127.0.0.1" }

# Set env var so app/runtime_port.py picks it up
if ($Port -gt 0) {
    $env:HOME_PORT = "$Port"
} elseif (-not $env:HOME_PORT) {
    $env:HOME_PORT = "ephemeral"
}

# Resolve port via runtime_port module (writes data/runtime-port)
$resolvedPort = & python -c "from app import runtime_port; print(runtime_port.resolve_listen_port())"
if (-not $resolvedPort) {
    Write-Host "Failed to resolve listen port" -ForegroundColor Red
    exit 1
}
$env:DASHBOARD_PORT = $resolvedPort

Write-Host ""
Write-Host ">> HOME / Office room" -ForegroundColor Green
Write-Host "   http://${host_addr}:${resolvedPort}" -ForegroundColor White -BackgroundColor DarkBlue
if (-not $Port) {
    Write-Host "   (ephemeral port - new port next launch)" -ForegroundColor DarkGray
}
Write-Host ""

$dbPath = ".\data\ops.db"
if (Test-Path $dbPath) {
    $dbSize = [math]::Round((Get-Item $dbPath).Length / 1KB, 1)
    Write-Host "   data: $dbSize KB" -ForegroundColor DarkGray
}

Write-Host ""
Write-Host "   To stop:  Ctrl-C  (waits up to ~5s for clean exit)" -ForegroundColor DarkCyan
Write-Host "             or   .\scripts\stop.ps1   from another terminal" -ForegroundColor DarkCyan
Write-Host "             or   .\scripts\force-kill.ps1   (nuclear)" -ForegroundColor DarkCyan
Write-Host "   To open browser:  .\scripts\open_browser.ps1" -ForegroundColor DarkCyan
Write-Host ""

try {
    # home1f: --timeout-graceful-shutdown 3 caps uvicorn's wait-for-in-flight-
    # requests behavior. Combined with the lifespan's 5s deadline (in app.main),
    # total Ctrl-C exit time is bounded to ~5-8s in all cases — including when
    # an HTTP request is hung inside the app code. Without this flag uvicorn
    # waits indefinitely for in-flight requests, which is why Ctrl-C "didn't
    # work" after a request hung on FTS backfill.
    & python -m uvicorn app.main:app --host $host_addr --port $resolvedPort `
        --timeout-graceful-shutdown 3
} finally {
    # Clear runtime-port file on exit
    & python -c "from app import runtime_port; runtime_port.clear_port_file()" 2>$null
}
