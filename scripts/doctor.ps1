# doctor.ps1 - health check for HOM3.
#
# Calls /api/health on the running instance and renders a human-readable
# report.  If no instance is running, runs a static check on the install:
#   - version
#   - data/ directory state
#   - venv state
#   - disk space
#
# Exit codes:
#   0 = all checks ok (no warnings, no errors)
#   1 = at least one warning
#   2 = at least one error
#
# Usage:
#   .\scripts\doctor.ps1            # auto-detect running port
#   .\scripts\doctor.ps1 -Port 8810
#   .\scripts\doctor.ps1 -Json      # raw JSON output (for scripting)

param(
    [int]$Port = 0,
    [switch]$Json = $false
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Continue"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir

# The port the running HOM3 noted, unless one was given
if ($Port -eq 0) {
    $portFile = Join-Path $projectRoot "data\runtime-port"
    if (Test-Path $portFile) { $Port = [int](([string](Get-Content $portFile -Raw)).Trim() -as [int]) }
    if ($Port -eq 0 -and $env:DASHBOARD_PORT) { $Port = [int]$env:DASHBOARD_PORT }
    if ($Port -eq 0) { $Port = 8888 }
}

if (-not $Json) {
    Write-Host ""
    Write-Host "==========================================" -ForegroundColor Cyan
    Write-Host "  HOM3 - doctor" -ForegroundColor Cyan
    Write-Host "==========================================" -ForegroundColor Cyan
    Write-Host ""
}

# Try the live instance first
$liveData = $null
$refused = $false
try {
    $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/health" `
                              -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
    $liveData = $resp.Content | ConvertFrom-Json
} catch {
    # 401 = HOM3 is running and has a PIN: its report is for a signed-in browser
    if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { $refused = $true }
    if (-not $Json) {
        if ($refused) {
            Write-Host "  HOM3 is running on port $Port. Its own report needs your PIN: sign in, then open" -ForegroundColor Green
            Write-Host "  http://127.0.0.1:$Port/api/health  in that browser. These checks look from outside:" -ForegroundColor Green
        } else {
            Write-Host "  (no running instance on port $Port — running static checks)" -ForegroundColor DarkGray
        }
        Write-Host ""
    }
}

if ($liveData) {
    if ($Json) {
        $resp.Content | Write-Host
        if ($liveData.highest_severity -eq "error") { exit 2 }
        if ($liveData.highest_severity -eq "warn")  { exit 1 }
        exit 0
    }

    Write-Host "Build:        $($liveData.version)  ($($liveData.build_id))" -ForegroundColor White
    Write-Host "Checked at:   $($liveData.ts)" -ForegroundColor DarkGray
    Write-Host ""

    # Render each check
    $warnCount = 0
    $errCount = 0
    foreach ($name in $liveData.checks.PSObject.Properties.Name) {
        $c = $liveData.checks.$name
        $sev = $c.severity
        $glyph = switch ($sev) {
            "ok"    { "✓" }
            "info"  { "·" }
            "warn"  { "⚠" }
            "error" { "✗" }
            default { "?" }
        }
        $color = switch ($sev) {
            "ok"    { "Green" }
            "info"  { "DarkGray" }
            "warn"  { "Yellow" }
            "error" { "Red" }
            default { "White" }
        }
        $line = ("  {0}  {1,-18}  {2}" -f $glyph, $name, $c.detail)
        Write-Host $line -ForegroundColor $color
        if ($sev -eq "warn")  { $warnCount++ }
        if ($sev -eq "error") { $errCount++ }
    }
    Write-Host ""

    if ($errCount -gt 0) {
        Write-Host "  $errCount error(s), $warnCount warning(s)" -ForegroundColor Red
        Write-Host ""
        exit 2
    } elseif ($warnCount -gt 0) {
        Write-Host "  $warnCount warning(s) — review above" -ForegroundColor Yellow
        Write-Host ""
        exit 1
    } else {
        Write-Host "  All checks pass." -ForegroundColor Green
        Write-Host ""
        exit 0
    }
}

# --- Static checks (no live instance) -------------------------------------
$warnings = 0
$errors = 0

function Add-Check($name, $glyph, $color, $detail, $sev) {
    Write-Host ("  {0}  {1,-18}  {2}" -f $glyph, $name, $detail) -ForegroundColor $color
    if ($sev -eq "warn")  { $script:warnings++ }
    if ($sev -eq "error") { $script:errors++ }
}

# Version
$verFile = Join-Path $projectRoot "app\version.py"
if (Test-Path $verFile) {
    $verContent = Get-Content $verFile -Raw
    $verMatch = [regex]::Match($verContent, 'VERSION\s*:\s*str\s*=\s*"([^"]+)"')
    if ($verMatch.Success) {
        Add-Check "version" "✓" "Green" $verMatch.Groups[1].Value "ok"
    } else {
        Add-Check "version" "✗" "Red" "could not parse" "error"
    }
} else {
    Add-Check "version" "✗" "Red" "app/version.py missing" "error"
}

# data/ directory
$dataDir = Join-Path $projectRoot "data"
if (Test-Path $dataDir) {
    $dbCount   = (Get-ChildItem $dataDir -Filter "*.db"   -File -ErrorAction SilentlyContinue).Count
    $encCount  = (Get-ChildItem $dataDir -Filter "*.enc"  -File -ErrorAction SilentlyContinue).Count
    $saltCount = (Get-ChildItem $dataDir -Filter "*.salt" -File -ErrorAction SilentlyContinue).Count
    Add-Check "data_dir" "·" "DarkGray" "$dbCount .db / $encCount .enc / $saltCount .salt" "info"

    if ($encCount -gt 0 -and $saltCount -gt 0) {
        Add-Check "key_provisioned" "✓" "Green" "device sub-key on disk" "ok"
    } else {
        Add-Check "key_provisioned" "⚠" "Yellow" "no signing key yet — make one in Settings > SIGNING KEY" "warn"
    }
} else {
    Add-Check "data_dir" "⚠" "Yellow" "data/ does not exist" "warn"
}

# Disk space
try {
    $drive = (Get-Item $projectRoot).PSDrive
    $freeGB = [math]::Round($drive.Free / 1GB, 1)
    if ($freeGB -lt 1) {
        Add-Check "disk_free" "✗" "Red" "$freeGB GB free — critically low" "error"
    } elseif ($freeGB -lt 5) {
        Add-Check "disk_free" "⚠" "Yellow" "$freeGB GB free" "warn"
    } else {
        Add-Check "disk_free" "✓" "Green" "$freeGB GB free" "ok"
    }
} catch {}

# venv
$venvActivate = Join-Path $projectRoot ".venv\Scripts\Activate.ps1"
if (Test-Path $venvActivate) {
    Add-Check "venv" "✓" "Green" "Python venv present" "ok"
} else {
    Add-Check "venv" "⚠" "Yellow" "no .venv — run scripts/bootstrap.ps1" "warn"
}

# .env
$envPath = Join-Path $projectRoot ".env"
if (Test-Path $envPath) {
    Add-Check "env_file" "✓" "Green" ".env present" "ok"
} else {
    Add-Check "env_file" "·" "DarkGray" "no .env file (it is optional)" "info"
}

Write-Host ""
if ($errors -gt 0) {
    Write-Host "  $errors error(s), $warnings warning(s)" -ForegroundColor Red
    Write-Host ""
    exit 2
} elseif ($warnings -gt 0) {
    Write-Host "  $warnings warning(s) — install may need attention" -ForegroundColor Yellow
    Write-Host ""
    exit 1
} else {
    Write-Host "  Install looks healthy.  Start with: .\scripts\run.ps1" -ForegroundColor Green
    Write-Host ""
    exit 0
}
