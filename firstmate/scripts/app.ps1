# First Mate v0.1 -- the full application
# Opens the native First Mate app: a PIN gate, then the live parlor (avatar +
# voice) once unlocked. This is fm-app wiring fm-shell over fm-parlor over
# the render + audio crates -- the first time the whole stack runs as one
# binary with a front door.
#
# Flow:
#   1. A window opens showing the PIN gate (four dots).
#   2. First run only: a provisioning ceremony runs in THIS terminal first
#      (mnemonic, vault passphrase, PIN -- input hidden). Later runs prompt
#      for the vault passphrase here, then the window's PIN gate opens.
#      Dots fill as you type; the gate accepts on the final digit.
#   3. On a correct PIN the parlor lights up -- the Cybernet Head appears.
#   4. In THIS terminal: ENTER to talk, speak, ENTER to stop. The avatar
#      reacts (listening / thinking / speaking).
#   5. Esc or close the window to quit.
#
# Wrong PIN: the dots flash red and reset; try again. The mic does NOT open
# until after a correct PIN -- nothing behind the gate is live.
#
# Prerequisites:
#   - Audio model assets. Run scripts/download_audio_models.ps1 if missing.
#   - A local Ollama server running (ollama serve), with the chat model
#     pulled. Default model is qwen3:4b (shares Office's warm local model).
#     Override with FM_MODEL, e.g. $env:FM_MODEL='qwen2.5:7b' -- local only.
#     The responder talks ONLY to 127.0.0.1:11434 and REFUSES any :cloud
#     model -- the family conversation stays on the machine by construction.
#
# Usage:  .\scripts\app.ps1
#   custom model:  $env:FM_MODEL='qwen2.5:7b'; .\scripts\app.ps1
#   custom vault:  $env:FM_VAULT_PATH='D:\fm\vault.sqlite3'; .\scripts\app.ps1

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
    Write-Host "=== First Mate v0.1 -- full application ===" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "First run: a provisioning ceremony runs in THIS terminal (input hidden)." -ForegroundColor Yellow
    Write-Host "Then a window opens with the PIN gate; a correct PIN lights up the parlor."
    Write-Host ""
    Write-Host "After unlock, in THIS terminal: ENTER to talk, speak, ENTER to stop." -ForegroundColor Yellow
    Write-Host "The avatar reacts to the conversation. Esc or close the window to quit."
    Write-Host ""
    Write-Host "Building (first run may take a moment)..." -ForegroundColor DarkGray
    Write-Host ""

    cargo run -p fm-app --release --bin first-mate
    $exit = $LASTEXITCODE

    if ($exit -eq 0) {
        Write-Host ""
        Write-Host "First Mate closed cleanly." -ForegroundColor Green
        Write-Host "Tell the architect: did the gate accept the PIN and light up the parlor?" -ForegroundColor Green
        Write-Host "Did a wrong PIN flash red and stay gated? Did the avatar react after unlock?" -ForegroundColor Green
    } else {
        Write-Host ""
        Write-Host "First Mate exited with error (exit $exit). See output above." -ForegroundColor Red
        Write-Host "If audio assets are missing: .\scripts\download_audio_models.ps1" -ForegroundColor Yellow
        Write-Host "If the LLM can't be reached: start Ollama (ollama serve) and pull the model" -ForegroundColor Yellow
        Write-Host "  (default qwen3:4b -> 'ollama pull qwen3:4b'). The avatar will still" -ForegroundColor Yellow
        Write-Host "  speak a graceful fallback if Ollama is down -- it won't crash." -ForegroundColor Yellow
    }
}
finally {
    Pop-Location
}
