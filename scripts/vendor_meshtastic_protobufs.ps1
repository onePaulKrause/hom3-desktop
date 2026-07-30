# vendor_meshtastic_protobufs.ps1 -- generate the vendored Meshtastic
# protobufs that make the LoRa link real. Windows-native: no bash, no git.
# Run ONCE per dev machine, and again to bump the pinned tag.
#
#   .\scripts\vendor_meshtastic_protobufs.ps1 -Tag v2.5.15
#
# The tag is REQUIRED on purpose. Pin it to the line your radio's firmware
# runs, so what ships equals what was tested. Tags:
#   https://github.com/meshtastic/protobufs/tags
#
# Lean-stack ruling: pyserial + vendored protobufs ONLY. This script does
# NOT install the `meshtastic` package.
# ASCII-only.

param(
    [Parameter(Mandatory=$true)]
    [string]$Tag
)

$ErrorActionPreference = "Stop"
$scriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
$vendorRoot  = Join-Path $projectRoot "app\mesh_vendor"
$vendorPkg   = Join-Path $vendorRoot "meshtastic"

Write-Host ""
Write-Host "  VENDOR MESHTASTIC PROTOBUFS" -ForegroundColor Cyan
Write-Host "  tag:  $Tag"
Write-Host "  into: $vendorRoot"
Write-Host ""

# 1. protoc present and new enough?
$protoc = Get-Command protoc -ErrorAction SilentlyContinue
if (-not $protoc) {
    Write-Host "ERROR: protoc not found on PATH." -ForegroundColor Red
    Write-Host "  winget install Google.Protobuf" -ForegroundColor Yellow
    Write-Host "  then OPEN A NEW SHELL (winget edits PATH; the current" -ForegroundColor Yellow
    Write-Host "  shell keeps the old value until it restarts)." -ForegroundColor Yellow
    exit 1
}
$pv = (& protoc --version) -replace '^\S+\s+',''
Write-Host "[1] protoc $pv" -ForegroundColor Green

# 2. fetch the pinned source as a zip (no git dependency)
$tmp = Join-Path $env:TEMP ("pbvendor-" + [guid]::NewGuid())
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$zip = Join-Path $tmp "protobufs.zip"
$url = "https://github.com/meshtastic/protobufs/archive/refs/tags/$Tag.zip"
Write-Host "[2] downloading $url" -ForegroundColor Gray
try {
    Invoke-WebRequest $url -OutFile $zip
} catch {
    Write-Host "ERROR: could not download tag '$Tag'." -ForegroundColor Red
    Write-Host "Check the exact tag name at" -ForegroundColor Yellow
    Write-Host "  https://github.com/meshtastic/protobufs/tags" -ForegroundColor Yellow
    Remove-Item -Recurse -Force $tmp
    exit 1
}
Expand-Archive $zip (Join-Path $tmp "x") -Force
$src = (Get-ChildItem (Join-Path $tmp "x") -Directory)[0].FullName

# 3. generate
New-Item -ItemType Directory -Force -Path $vendorPkg | Out-Null
Push-Location $src
try {
    $protos = Get-ChildItem "meshtastic\*.proto" |
        ForEach-Object { "meshtastic/$($_.Name)" }
    Write-Host "[3] generating $($protos.Count) modules" -ForegroundColor Gray
    & protoc --python_out="$vendorRoot" $protos
    if ($LASTEXITCODE -ne 0) { throw "protoc failed ($LASTEXITCODE)" }
} finally {
    Pop-Location
}

# 4. package shims. The generated files import each other as
# `from meshtastic import ...`, so mesh_vendor must be on sys.path for
# those imports to resolve without polluting the global namespace.
@"
import os, sys
sys.path.insert(0, os.path.dirname(__file__))
"@ | Out-File (Join-Path $vendorRoot "__init__.py") -Encoding ascii
"" | Out-File (Join-Path $vendorPkg "__init__.py") -Encoding ascii
$Tag | Out-File (Join-Path $vendorRoot "VENDORED_TAG") -Encoding ascii
Write-Host "[4] wrote package shims + VENDORED_TAG ($Tag)" -ForegroundColor Green

Remove-Item -Recurse -Force $tmp

# 5. deps into the venv (requirements.txt carries these too)
$py = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (Test-Path $py) {
    Write-Host "[5] installing pyserial + protobuf into .venv" -ForegroundColor Gray
    & $py -m pip install --quiet "pyserial>=3.5" "protobuf>=7.35.1"
} else {
    Write-Host "[5] .venv not found -- install pyserial + protobuf yourself" -ForegroundColor Yellow
}

# 6. prove it imports
Write-Host "[6] verifying" -ForegroundColor Gray
if (Test-Path $py) {
    Push-Location $projectRoot
    try {
        & $py -c "from app.mesh_vendor.meshtastic import mesh_pb2, portnums_pb2; import serial, google.protobuf; print('    OK link ready -- protobuf', google.protobuf.__version__)"
        if ($LASTEXITCODE -ne 0) { throw "verification import failed" }
    } finally {
        Pop-Location
    }
}

Write-Host ""
Write-Host "  DONE. Vendored at $Tag." -ForegroundColor Green
Write-Host "  RESTART HOM3 -- the running process cached the old (absent)" -ForegroundColor Yellow
Write-Host "  import result and cannot see the link until it restarts." -ForegroundColor Yellow
Write-Host "  Then: Comms -> Radio -> pick your port -> Connect." -ForegroundColor Green
Write-Host ""
