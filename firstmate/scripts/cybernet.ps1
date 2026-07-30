# First Mate v0.1 -- Cybernet Head avatar demo
# Opens a wgpu window rendering the procedural Cybernet Head avatar.
#
# By default it auto-cycles the five conversation states every ~4 seconds:
#   idle -> listening -> thinking -> speaking -> error -> (repeat)
#
# Keyboard while the window is focused:
#   1  Idle        2  Listening    3  Thinking
#   4  Speaking    5  Error        A  resume auto-cycle
#   Esc / close    quit
#
# This is the standalone visual confirmation of the Cybernet Head port
# (parallel to render.ps1 for gate #1). The same renderer will later be
# driven live by the audio pipeline's conversation state.
#
# Usage:  .\scripts\cybernet.ps1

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
    Write-Host "=== First Mate v0.1 -- Cybernet Head avatar ===" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "A window will open with the Cybernet Head, auto-cycling the five" -ForegroundColor Yellow
    Write-Host "conversation states. Use number keys 1-5 to hold a state, A to"
    Write-Host "resume auto-cycle, Esc or close to quit."
    Write-Host ""
    Write-Host "Watch especially the TRANSITIONS between states (idle<->thinking<->speaking)" -ForegroundColor Yellow
    Write-Host "-- those are what the live pipeline will drive."
    Write-Host ""
    Write-Host "Building (first run may take a moment)..." -ForegroundColor DarkGray
    Write-Host ""

    cargo run -p fm-render --release --bin fm-cybernet-head
    $exit = $LASTEXITCODE

    if ($exit -eq 0) {
        Write-Host ""
        Write-Host "Cybernet Head demo closed cleanly." -ForegroundColor Green
        Write-Host "Tell the architect: did it hold 60 FPS? Eyes non-creepy? State transitions read clearly?" -ForegroundColor Green
    } else {
        Write-Host ""
        Write-Host "Demo exited with error (exit $exit). See output above." -ForegroundColor Red
        Write-Host "Re-run with: `$env:RUST_LOG='debug'; .\scripts\cybernet.ps1   for wgpu diagnostics." -ForegroundColor Yellow
    }
}
finally {
    Pop-Location
}
