# First Mate v0.1 -- Lives gate runner
# Runs all automatable lives gates: cargo tests for crypto + vault + conversation.
# Gate #1 (render path) is interactive -- opens a window -- and is run via
# .\scripts\render.ps1 separately.
#
# Usage:  .\scripts\test.ps1
# Self-locating: works from any cwd.

$ErrorActionPreference = "Stop"

$SpikeDir = Join-Path $PSScriptRoot "..\spike"
$SpikeDir = (Resolve-Path $SpikeDir).Path

$cargo = Get-Command cargo -ErrorAction SilentlyContinue
if (-not $cargo) {
    Write-Host ""
    Write-Host "  ERROR: cargo not found on PATH." -ForegroundColor Red
    Write-Host ""
    Write-Host "  Install Rust via rustup first:"
    Write-Host "    https://rustup.rs"
    Write-Host ""
    Write-Host "  Then restart PowerShell and run this script again."
    Write-Host ""
    exit 1
}

Push-Location $SpikeDir
try {
    Write-Host ""
    Write-Host "=== First Mate v0.1 -- Automated lives gates ===" -ForegroundColor Cyan
    Write-Host "Spike root: $SpikeDir"
    Write-Host ""
    Write-Host "Note: first build pulls wgpu + winit deps. Cold build is ~10 min;"
    Write-Host "      subsequent runs are seconds."
    Write-Host ""

    Write-Host "[1/17] cargo build --workspace --release" -ForegroundColor Yellow
    cargo build --workspace --release
    if ($LASTEXITCODE -ne 0) { throw "cargo build failed" }

    Write-Host ""
    Write-Host "[2/17] cargo test -p fm-core" -ForegroundColor Yellow
    cargo test -p fm-core
    if ($LASTEXITCODE -ne 0) { throw "fm-core tests failed" }

    Write-Host ""
    Write-Host "[3/17] cargo test -p fm-chronos" -ForegroundColor Yellow
    cargo test -p fm-chronos
    if ($LASTEXITCODE -ne 0) { throw "fm-chronos tests failed" }

    Write-Host ""
    Write-Host "[4/17] cargo test -p fm-crypto --release --lib" -ForegroundColor Yellow
    cargo test -p fm-crypto --release --lib
    if ($LASTEXITCODE -ne 0) { throw "fm-crypto unit tests failed" }

    Write-Host ""
    Write-Host "[5/17] cargo test -p fm-crypto --release --test round_trip -- --nocapture" -ForegroundColor Yellow
    $sw3 = [System.Diagnostics.Stopwatch]::StartNew()
    cargo test -p fm-crypto --release --test round_trip -- --nocapture
    $sw3.Stop()
    if ($LASTEXITCODE -ne 0) { throw "round_trip integration test failed -- lives gate #3 not met" }
    $elapsed3 = [math]::Round($sw3.Elapsed.TotalSeconds, 2)

    Write-Host ""
    Write-Host "[6/17] cargo test -p fm-crypto --release --test canonical_corpus -- --nocapture" -ForegroundColor Yellow
    cargo test -p fm-crypto --release --test canonical_corpus -- --nocapture
    if ($LASTEXITCODE -ne 0) { throw "canonical corpus conformance failed -- cross-implementation byte lock broken" }

    Write-Host ""
    Write-Host "[7/17] cargo test -p fm-vault --release --test vault_lives -- --nocapture" -ForegroundColor Yellow
    $sw4 = [System.Diagnostics.Stopwatch]::StartNew()
    cargo test -p fm-vault --release --test vault_lives -- --nocapture
    $sw4.Stop()
    if ($LASTEXITCODE -ne 0) { throw "vault_lives integration test failed -- lives gate #4 not met" }
    $elapsed4 = [math]::Round($sw4.Elapsed.TotalSeconds, 2)

    Write-Host ""
    Write-Host "[8/17] cargo test -p fm-vault --release --test conversation_lives -- --nocapture" -ForegroundColor Yellow
    $sw6 = [System.Diagnostics.Stopwatch]::StartNew()
    cargo test -p fm-vault --release --test conversation_lives -- --nocapture
    $sw6.Stop()
    if ($LASTEXITCODE -ne 0) { throw "conversation_lives integration test failed -- lives gate #6 not met" }
    $elapsed6 = [math]::Round($sw6.Elapsed.TotalSeconds, 2)

    Write-Host ""
    Write-Host "[9/17] cargo test -p fm-vault --release --doc" -ForegroundColor Yellow
    cargo test -p fm-vault --release --doc
    if ($LASTEXITCODE -ne 0) { throw "fm-vault doctests failed (includes the Vault !Sync compile-time lock)" }

    Write-Host ""
    Write-Host "[10/17] cargo test -p fm-audio --release --test audio_lives -- --nocapture" -ForegroundColor Yellow
    $sw5a = [System.Diagnostics.Stopwatch]::StartNew()
    cargo test -p fm-audio --release --test audio_lives -- --nocapture
    $sw5a.Stop()
    if ($LASTEXITCODE -ne 0) { throw "audio_lives test failed -- lives gate #5 (day 1) not met" }
    $elapsed5a = [math]::Round($sw5a.Elapsed.TotalSeconds, 2)

    Write-Host ""
    Write-Host "[11/17] cargo test -p fm-audio --release --test stt_lives -- --nocapture" -ForegroundColor Yellow
    $sw5b = [System.Diagnostics.Stopwatch]::StartNew()
    cargo test -p fm-audio --release --test stt_lives -- --nocapture
    $sw5b.Stop()
    if ($LASTEXITCODE -ne 0) { throw "stt_lives test failed -- lives gate #5 (day 2) not met" }
    $elapsed5b = [math]::Round($sw5b.Elapsed.TotalSeconds, 2)

    Write-Host ""
    Write-Host "[12/17] cargo test -p fm-audio --release --test tts_lives -- --nocapture" -ForegroundColor Yellow
    $sw5c = [System.Diagnostics.Stopwatch]::StartNew()
    cargo test -p fm-audio --release --test tts_lives -- --nocapture
    $sw5c.Stop()
    if ($LASTEXITCODE -ne 0) { throw "tts_lives test failed -- lives gate #5 (day 3) not met" }
    $elapsed5c = [math]::Round($sw5c.Elapsed.TotalSeconds, 2)

    Write-Host ""
    Write-Host "[13/17] cargo test -p fm-audio --release --test pipeline_lives -- --nocapture" -ForegroundColor Yellow
    $sw5d = [System.Diagnostics.Stopwatch]::StartNew()
    cargo test -p fm-audio --release --test pipeline_lives -- --nocapture
    $sw5d.Stop()
    if ($LASTEXITCODE -ne 0) { throw "pipeline_lives test failed -- lives gate #5 (day 4) not met" }
    $elapsed5d = [math]::Round($sw5d.Elapsed.TotalSeconds, 2)

    Write-Host ""
    Write-Host "[14/17] cargo test -p fm-render --release --lib -- --nocapture" -ForegroundColor Yellow
    cargo test -p fm-render --release --lib -- --nocapture
    if ($LASTEXITCODE -ne 0) { throw "fm-render unit tests failed (cybernet topology/params)" }

    Write-Host ""
    Write-Host "[15/17] cargo test -p fm-parlor --release -- --nocapture" -ForegroundColor Yellow
    cargo test -p fm-parlor --release -- --nocapture
    if ($LASTEXITCODE -ne 0) { throw "fm-parlor tests failed (pipeline->avatar state mapping)" }

    Write-Host ""
    Write-Host "[16/17] cargo test -p fm-shell --release -- --nocapture" -ForegroundColor Yellow
    cargo test -p fm-shell --release -- --nocapture
    if ($LASTEXITCODE -ne 0) { throw "fm-shell tests failed (PIN gate logic)" }

    Write-Host ""
    Write-Host "[17/17] cargo test -p fm-llm --release -- --nocapture" -ForegroundColor Yellow
    cargo test -p fm-llm --release -- --nocapture
    if ($LASTEXITCODE -ne 0) { throw "fm-llm tests failed (cloud-model guard / HTTP parsing)" }

    Write-Host ""
    Write-Host "=== Lives gate #3 (Crypto path) PASSED ===" -ForegroundColor Green
    Write-Host "Wall-clock: $elapsed3 s"
    if ($elapsed3 -gt 12) {
        Write-Host "  Note: expected under 12s on H2; Argon2id Vault params may need retuning." -ForegroundColor Yellow
    }
    Write-Host ""
    Write-Host "=== Lives gate #4 (Vault primitive) PASSED ===" -ForegroundColor Green
    Write-Host "Wall-clock: $elapsed4 s"
    if ($elapsed4 -gt 15) {
        Write-Host "  Note: ~15-20s expected on H2 (Argon2id Vault — v4 suite runs more KDF invocations than the original x4)." -ForegroundColor Yellow
    }
    Write-Host ""
    Write-Host "=== Lives gate #6 (Conversation event) PASSED ===" -ForegroundColor Green
    Write-Host "Wall-clock: $elapsed6 s"
    Write-Host ""
    Write-Host "=== Lives gate #5 (Audio path, DAYS 1-4: cpal + WAV + whisper STT + piper TTS + pipeline) PASSED ===" -ForegroundColor Green
    Write-Host "Day 1 wall-clock (cpal/WAV): $elapsed5a s"
    Write-Host "Day 2 wall-clock (whisper STT subprocess): $elapsed5b s"
    Write-Host "Day 3 wall-clock (piper TTS subprocess + roundtrip): $elapsed5c s"
    Write-Host "Day 4 wall-clock (conversation pipeline state machine): $elapsed5d s"
    Write-Host "  Day 3 includes piper synthesis + whisper roundtrip verification when all assets present."
    Write-Host "  Day 4 runs the full half-duplex turn through the state machine (capture/playback excepted)."
    Write-Host "  Live audio loop: run .\scripts\audio.ps1 for the human-in-the-loop push-to-talk confirmation."
    Write-Host ""
    Write-Host "Lives gate #1 (Render path) is interactive: run .\scripts\render.ps1" -ForegroundColor Cyan
    Write-Host "Cybernet Head avatar (timer demo) is interactive: run .\scripts\cybernet.ps1" -ForegroundColor Cyan
    Write-Host "Live avatar + voice (the parlor) is interactive: run .\scripts\parlor.ps1" -ForegroundColor Cyan
    Write-Host "THE FULL APP (PIN gate -> parlor) is interactive: run .\scripts\app.ps1" -ForegroundColor Cyan
    Write-Host ""
}
finally {
    Pop-Location
}
