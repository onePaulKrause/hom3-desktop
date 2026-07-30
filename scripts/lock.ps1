# lock.ps1 — lock both Office (UI) and Home (chain) sessions from the terminal.
#
# home0g: gives operator a way to immediately revoke both auth layers without
# clicking through the UI. Useful when stepping away from the machine or when
# you've reason to believe someone may have observed your PIN entry.
#
# Effects:
#   - Calls POST /api/session/lock — drops the cached home-PIN signer
#   - Deletes data/office-session.mac — invalidates ALL existing browser
#     cookies (a new MAC key is generated on next office unlock)
#
# Usage:
#   .\scripts\lock.ps1               # default: lock both
#   .\scripts\lock.ps1 -OfficeOnly   # only invalidate browser sessions
#   .\scripts\lock.ps1 -HomeOnly     # only drop the chain signer
#   .\scripts\lock.ps1 -Port 8808    # if app runs on non-default port

param(
    [switch]$OfficeOnly,
    [switch]$HomeOnly,
    [int]$Port = 0
)

$ErrorActionPreference = 'Continue'

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot   = Split-Path -Parent $scriptRoot
$macKey     = Join-Path $repoRoot "data\office-session.mac"
$portFile   = Join-Path $repoRoot "data\runtime-port"

# home0h: if -Port not given, read from runtime-port file (ephemeral port support)
if ($Port -eq 0) {
    if (Test-Path $portFile) {
        $portStr = (Get-Content $portFile -Raw).Trim()
        if ($portStr -as [int]) {
            $Port = [int]$portStr
        }
    }
    if ($Port -eq 0) {
        $Port = 8888  # legacy fallback
    }
}

$lockHome   = -not $OfficeOnly
$lockOffice = -not $HomeOnly

Write-Host ""
Write-Host "=== HOME — lock.ps1 ===" -ForegroundColor Cyan
Write-Host ""

if ($lockHome) {
    Write-Host "[1/2] Locking HOME chain session..." -ForegroundColor Yellow
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/session/lock" `
                                  -Method POST `
                                  -Headers @{ "Origin" = "http://127.0.0.1:$Port" } `
                                  -TimeoutSec 5 `
                                  -ErrorAction Stop
        Write-Host "      home PIN signer dropped" -ForegroundColor Green
    } catch {
        Write-Host "      could not reach app (it may not be running)" -ForegroundColor DarkYellow
        Write-Host "      $($_.Exception.Message)" -ForegroundColor DarkGray
    }
}

if ($lockOffice) {
    Write-Host "[2/2] Invalidating ALL office browser sessions..." -ForegroundColor Yellow
    if (Test-Path $macKey) {
        try {
            Remove-Item $macKey -Force -ErrorAction Stop
            Write-Host "      $macKey deleted" -ForegroundColor Green
            Write-Host "      all existing browser cookies are now invalid" -ForegroundColor Green
            Write-Host "      a new MAC key is generated on next /api/office/unlock" -ForegroundColor DarkGray
        } catch {
            Write-Host "      could not delete $macKey" -ForegroundColor Red
            Write-Host "      $($_.Exception.Message)" -ForegroundColor DarkGray
        }
    } else {
        Write-Host "      no MAC key on disk — nothing to invalidate" -ForegroundColor DarkGray
    }
}

Write-Host ""
Write-Host "Done." -ForegroundColor Cyan
Write-Host ""
