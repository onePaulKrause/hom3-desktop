# First Mate v0.1 -- Gate #5 day 4: interactive audio loop
# Runs the half-duplex push-to-talk conversation loop:
#   ENTER to talk -> speak -> ENTER to stop -> transcribe -> respond -> speak back
#
# Unlike the cargo-test-based gates, this one uses a live microphone and
# speakers, parallel to how render.ps1 opens a live window. It is the
# human-in-the-loop confirmation of the audio path. The AUTOMATED day-4
# coverage is the pipeline state-machine unit tests plus the
# pipeline_lives integration test, both run by test.ps1.
#
# Prerequisites (same as days 2-3):
#   - models/whisper/whisper-cli.exe (or main.exe) + ggml-base.en.bin
#   - models/piper/piper.exe + voices/en_US-amy-medium.onnx{,.json}
#   Run scripts/download_audio_models.ps1 first if these are missing.
#
# Usage:  .\scripts\audio.ps1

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
    Write-Host "=== First Mate v0.1 -- interactive audio loop (gate #5 day 4) ===" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "This opens your microphone and speakers for a push-to-talk" -ForegroundColor Yellow
    Write-Host "conversation with the First Mate avatar (echo responder in v0.1)."
    Write-Host ""
    Write-Host "  ENTER to begin capturing, speak, ENTER again to stop." -ForegroundColor Yellow
    Write-Host "  The avatar transcribes, responds, and speaks back."
    Write-Host "  Type 'q' + ENTER at the prompt to quit."
    Write-Host ""
    Write-Host "Building (first run may take a moment)..." -ForegroundColor DarkGray
    Write-Host ""

    cargo run -p fm-audio --release --bin fm-audio-interactive
    $exit = $LASTEXITCODE

    if ($exit -eq 0) {
        Write-Host ""
        Write-Host "Audio loop exited cleanly." -ForegroundColor Green
        Write-Host "Forward the per-turn STT/TTS latency lines to the architect." -ForegroundColor Green
    } else {
        Write-Host ""
        Write-Host "Audio loop exited with error (exit $exit). See output above." -ForegroundColor Red
        Write-Host "If assets are missing, run: .\scripts\download_audio_models.ps1" -ForegroundColor Yellow
        Write-Host "For subprocess diagnostics: `$env:RUST_LOG='debug'; .\scripts\audio.ps1" -ForegroundColor Yellow
    }
}
finally {
    Pop-Location
}
