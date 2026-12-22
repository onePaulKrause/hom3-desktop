# bootstrap.ps1 - sets up HOM3's environment on Windows. Safe to run again.
#
# What it does:
#   1. Stops this copy of HOM3 if it is running. Other programs are left alone.
#   2. Finds Python. The packages that come with HOM3 need 64-bit Python 3.12.
#   3. Makes the .venv folder, or makes it again if it is unfinished, broken or
#      was made by another Python.
#   4. Installs the packages: from vendored-wheels with no network, or, if you
#      removed that folder, the same pinned versions from PyPI.
#   5. Creates the database.
#
# Usage:
#   .\scripts\bootstrap.ps1                # use vendored-wheels if it is there
#   .\scripts\bootstrap.ps1 -OfflineOnly   # never use the network
#   .\scripts\bootstrap.ps1 -Force         # make .venv again from scratch
#
# Exit codes:
#   0 = ready
#   2 = not ready (the message says why)
#   3 = the right Python was not found

param(
    [switch]$OfflineOnly = $false,
    [switch]$Force = $false
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
Set-Location -LiteralPath $projectRoot

$venvDir = Join-Path $projectRoot ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$wheelsDir = Join-Path $projectRoot "vendored-wheels"
$reqFile = Join-Path $projectRoot "requirements.txt"
$lockFile = Join-Path $projectRoot "requirements.lock.txt"
$unfinished = Join-Path $projectRoot "setup-not-finished.txt"
$hasWheels = @(Get-ChildItem -LiteralPath $wheelsDir -Filter "*.whl" -ErrorAction SilentlyContinue).Count -gt 0
$needs = "3.12 win-amd64"

function Stop-Setup($code, $lines) {
    Write-Host ""
    foreach ($line in $lines) { Write-Host "  $line" -ForegroundColor Yellow }
    Write-Host ""
    exit $code
}

function Get-PythonInfo($exe) {
    # "3.12 win-amd64" for 64-bit Python 3.12; empty if this is not a working Python
    if (-not $exe) { return "" }
    try {
        $out = & $exe -c "import sys, sysconfig; print('%d.%d %s' % (sys.version_info[0], sys.version_info[1], sysconfig.get_platform()))" 2>$null
        if ($LASTEXITCODE -eq 0) { return ([string]$out).Trim() }
    } catch {}
    return ""
}

function Find-Python {
    # The Pythons this PC may have: on the PATH, in the registry, in the usual folders
    $list = @()
    foreach ($name in "python", "python3") {
        $cmd = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd) { $list += $cmd.Path }
    }
    foreach ($hive in "HKCU:", "HKLM:") {
        $key = Get-ItemProperty -Path "$hive\Software\Python\PythonCore\3.12\InstallPath" -ErrorAction SilentlyContinue
        if ($key) { $list += $key.ExecutablePath }
    }
    if ($env:LOCALAPPDATA) { $list += (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe") }
    if ($env:ProgramFiles) { $list += (Join-Path $env:ProgramFiles "Python312\python.exe") }
    return $list
}

function Stop-ThisCopy {
    # Only Python programs that run from this folder's .venv
    $prefix = $venvDir + "\"
    $mine = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -like "python*" -and (
            ([string]$_.ExecutablePath).StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -or
            ([string]$_.CommandLine).IndexOf($prefix, [StringComparison]::OrdinalIgnoreCase) -ge 0)
    })
    foreach ($p in $mine) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    if ($mine.Count -gt 0) { Start-Sleep -Seconds 1 }
}

Write-Host ""
Write-Host "  HOM3 - setting up" -ForegroundColor Cyan
Write-Host "  Folder: $projectRoot"
Write-Host ""

if ($OfflineOnly -and -not $hasWheels) {
    Stop-Setup 2 @("-OfflineOnly needs the vendored-wheels folder, and it is not here.",
                   "Copy it back from your HOM3 download and run this again.")
}

# --- 1. stop this copy ------------------------------------------------------
Write-Host "[1/5] Stopping this copy of HOM3 if it is running..." -ForegroundColor Yellow
try { Stop-ThisCopy } catch {}

# --- 2. which Python --------------------------------------------------------
Write-Host "[2/5] Checking Python..." -ForegroundColor Yellow
$venvInfo = ""
if (-not $Force -and -not (Test-Path -LiteralPath $unfinished)) { $venvInfo = Get-PythonInfo $venvPython }
$venvGood = $venvInfo -ne ""
if ($hasWheels) { $venvGood = $venvInfo -eq $needs }
if ($venvGood) {
    & $venvPython -m pip --version | Out-Null
    $venvGood = $LASTEXITCODE -eq 0
}

$pythonExe = ""
if ($venvGood) {
    Write-Host "  .venv is there and works: Python $venvInfo" -ForegroundColor Green
} else {
    $seen = @()
    foreach ($exe in @(Find-Python)) {
        $info = Get-PythonInfo $exe
        if (-not $info) { continue }
        $seen += "$info  $exe"
        if ($info -eq $needs) { $pythonExe = $exe; break }
        if (-not $hasWheels -and -not $pythonExe -and ($info -match '^3\.(\d+) win')) {
            if ([int]$Matches[1] -ge 11) { $pythonExe = $exe }
        }
    }
    if (-not $pythonExe) {
        $lines = @("HOM3 needs 64-bit Python 3.12, and it is not on this PC yet.",
                   "",
                   "1. Open this page:",
                   "   https://www.python.org/downloads/release/python-31210/",
                   "2. Near the bottom, click Windows installer (64-bit).",
                   "3. Run the file it downloads and click Install Now.",
                   "4. Start HOM3 again.",
                   "",
                   "Other Python versions can stay installed. HOM3 finds 3.12 by itself.")
        foreach ($s in $seen) { $lines += "Found here: Python $s" }
        Stop-Setup 3 $lines
    }
    Write-Host "  using $pythonExe" -ForegroundColor Green
}

# --- 3. .venv ---------------------------------------------------------------
# This file means setup has not finished. HOM3.cmd runs setup again while it exists.
Set-Content -LiteralPath $unfinished -Encoding ASCII -Value "HOM3 setup has started and not finished. Start HOM3.cmd to run it again."
if ($venvGood) {
    Write-Host "[3/5] Keeping the .venv folder" -ForegroundColor Yellow
} else {
    Write-Host "[3/5] Making the .venv folder..." -ForegroundColor Yellow
    if (Test-Path -LiteralPath $venvDir) { Remove-Item -LiteralPath $venvDir -Recurse -Force }
    & $pythonExe -m venv $venvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) {
        Stop-Setup 2 @("Python could not make the .venv folder. The lines above say why.")
    }
}

# --- 4. packages ------------------------------------------------------------
if ($hasWheels) {
    Write-Host "[4/5] Installing the packages that came with HOM3 (no network)..." -ForegroundColor Yellow
    & $venvPython -m pip install --disable-pip-version-check --no-index --find-links $wheelsDir -r $reqFile
} else {
    Write-Host "[4/5] Installing the pinned packages from PyPI..." -ForegroundColor Yellow
    & $venvPython -m pip install --disable-pip-version-check --prefer-binary --timeout 60 -r $lockFile
}
if ($LASTEXITCODE -ne 0) {
    Stop-Setup 2 @("The packages did not install. The lines above say why.",
                   "Start HOM3.cmd again to retry.")
}

# --- 5. database ------------------------------------------------------------
Write-Host "[5/5] Creating the database..." -ForegroundColor Yellow
$ErrorActionPreference = "Continue"
$initOut = & $venvPython -c "from app import db; db.init_db(); print('ok')" 2>&1 | Out-String
$initCode = $LASTEXITCODE
$ErrorActionPreference = "Stop"
if ($initCode -ne 0) {
    Stop-Setup 2 @("The database could not be created:", $initOut)
}

Remove-Item -LiteralPath $unfinished -Force
Write-Host ""
Write-Host "  HOM3 IS SET UP" -ForegroundColor Green
Write-Host ""
Write-Host "  Start it:  double-click HOM3.cmd   (or run .\scripts\run.ps1)"
Write-Host "  The first page sets your PIN and your signing key."
Write-Host ""
exit 0
