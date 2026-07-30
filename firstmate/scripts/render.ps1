# First Mate v0.1 -- Lives gate #1 (Render path)
# Opens a wgpu window for ~3 seconds, measures FPS, exits.
#
# Unlike the cargo-test-based gates, this one actually opens a visible
# window. The operator will see a navy background with a brass-colored
# triangle. The window closes automatically after the lives-check duration.
#
# Usage:  .\scripts\render.ps1

$ErrorActionPreference = "Stop"

$SpikeDir = Join-Path $PSScriptRoot "..\spike"
$SpikeDir = (Resolve-Path $SpikeDir).Path

$cargo = Get-Command cargo -ErrorAction SilentlyContinue
if (-not $cargo) {
    Write-Host "  ERROR: cargo not found on PATH. Run .\scripts\test.ps1 first to see install hints." -ForegroundColor Red
    exit 1
}

Push-Location $SpikeDir
try {
    Write-Host ""
    Write-Host "=== First Mate v0.1 -- Render path lives check ===" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "A window will open with a brass triangle on a navy background." -ForegroundColor Yellow
    Write-Host "It will close automatically after ~3 seconds and report FPS."
    Write-Host ""

    cargo run -p fm-render --release --bin fm-render-lives-check
    $exit = $LASTEXITCODE

    if ($exit -eq 0) {
        Write-Host ""
        Write-Host "Render path lives. Forward the measured FPS to the architect." -ForegroundColor Green
    } else {
        Write-Host ""
        Write-Host "Render path did NOT live (exit $exit). See output above." -ForegroundColor Red
        Write-Host "Re-run with: `$env:RUST_LOG='debug'; .\scripts\render.ps1   for wgpu init diagnostics." -ForegroundColor Yellow
    }
}
finally {
    Pop-Location
}
