# First Mate v0.1 -- the parlor: live avatar + voice
# Opens the Cybernet Head avatar window AND runs the push-to-talk voice loop,
# with the avatar reacting in real time to the conversation state.
#
# In THIS terminal: ENTER to talk, speak, ENTER to stop. Watch the AVATAR
# WINDOW change as it listens (you speaking), thinks (transcribing), and
# speaks back (the reply playing). Type 'q' + ENTER here, or Esc/close the
# window, to quit.
#
# v0.1 uses the echo responder ("You said: ... Acknowledged.") -- the point
# is that the avatar now LIVES in response to your voice. The real responder
# drops in later without changing this wiring.
#
# Prerequisites: the audio model assets (same as the audio loop). Run
# scripts/download_audio_models.ps1 first if they're missing.
#
# Usage:  .\scripts\parlor.ps1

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
    Write-Host "=== First Mate v0.1 -- the parlor (live avatar + voice) ===" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "An avatar window will open. In THIS terminal:" -ForegroundColor Yellow
    Write-Host "  ENTER to talk -> speak -> ENTER to stop."
    Write-Host "Watch the avatar react: listening while you speak, thinking while it"
    Write-Host "transcribes, speaking while the reply plays."
    Write-Host ""
    Write-Host "Quit: 'q' + ENTER here, or Esc / close the avatar window." -ForegroundColor Yellow
    Write-Host "(Ctrl-C in this terminal also stops it.)"
    Write-Host ""
    Write-Host "Building (first run may take a moment)..." -ForegroundColor DarkGray
    Write-Host ""

    cargo run -p fm-parlor --release --bin fm-parlor
    $exit = $LASTEXITCODE

    if ($exit -eq 0) {
        Write-Host ""
        Write-Host "Parlor closed cleanly." -ForegroundColor Green
        Write-Host "Tell the architect: did the avatar track the conversation (listening/thinking/speaking)?" -ForegroundColor Green
        Write-Host "Did the transition shake stay gone? Did FPS hold while the pipeline ran?" -ForegroundColor Green
    } else {
        Write-Host ""
        Write-Host "Parlor exited with error (exit $exit). See output above." -ForegroundColor Red
        Write-Host "If assets are missing: .\scripts\download_audio_models.ps1" -ForegroundColor Yellow
        Write-Host "If the mic is blocked: Windows Settings -> Privacy -> Microphone -> desktop apps ON." -ForegroundColor Yellow
    }
}
finally {
    Pop-Location
}
