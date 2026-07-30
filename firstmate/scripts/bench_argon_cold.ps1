# First Mate v0.1 -- Cold-cache Argon2id benchmark
#
# Closes the standing-open item from BENCHMARKS.md (firstmatev0h fast-run
# anomaly): is the Vault Argon2id profile (256MB / 3 iter / 4 lanes) actually
# delivering its intended cost on this machine, or did the anomalous 2.77s
# gate-4 run mean the params are too light?
#
# Method: run the vault_lives test (4x Argon2id Vault-profile invocations)
# THREE times in a row from an already-built tree and report each wall-clock.
# Run this FIRST THING after a reboot for a true cold-cache number; the
# second and third runs show the warm-cache floor for comparison.
#
# Reading the result:
#   - First (cold) run in the 10-14s band, warm runs lower: params are
#     delivering cost; the firstmatev0h anomaly was cache/load noise. Log the
#     numbers in BENCHMARKS.md and close the item.
#   - ALL runs ~3s or under (i.e. ~0.7s per Argon2id invocation even cold):
#     the params are too light for the threat model's "passphrase grinding is
#     expensive" claim on this hardware -- raise iterations and re-measure.
#
# Usage:  .\scripts\bench_argon_cold.ps1   (ideally right after a reboot)

$ErrorActionPreference = "Stop"

$SpikeDir = Join-Path $PSScriptRoot "..\spike"
$SpikeDir = (Resolve-Path $SpikeDir).Path

Push-Location $SpikeDir
try {
    Write-Host ""
    Write-Host "=== Cold-cache Argon2id benchmark (vault_lives x3) ===" -ForegroundColor Cyan
    Write-Host "For a true cold number, run this first thing after a reboot." -ForegroundColor Yellow
    Write-Host ""

    # Build first so compile time never pollutes run 1.
    Write-Host "[build] cargo build -p fm-vault --release --tests" -ForegroundColor DarkGray
    cargo build -p fm-vault --release --tests
    if ($LASTEXITCODE -ne 0) { throw "build failed" }

    $times = @()
    for ($i = 1; $i -le 3; $i++) {
        Write-Host ""
        Write-Host "[run $i/3] cargo test -p fm-vault --release --test vault_lives" -ForegroundColor Yellow
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        cargo test -p fm-vault --release --test vault_lives | Out-Null
        $sw.Stop()
        if ($LASTEXITCODE -ne 0) { throw "vault_lives failed on run $i" }
        $t = [math]::Round($sw.Elapsed.TotalSeconds, 2)
        $times += $t
        Write-Host "         $t s"
    }

    Write-Host ""
    Write-Host "=== Results ===" -ForegroundColor Cyan
    Write-Host ("  run 1 (coldest): {0}s   run 2: {1}s   run 3: {2}s" -f $times[0], $times[1], $times[2])
    Write-Host ""
    Write-Host "  Log these in BENCHMARKS.md. If run 1 is ~3s or under, the"
    Write-Host "  Argon2id Vault params are too light on this hardware -- raise"
    Write-Host "  iterations and re-measure before the founding drop."
    Write-Host ""
}
finally {
    Pop-Location
}
