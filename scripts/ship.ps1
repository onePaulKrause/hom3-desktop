# Ship gate — operator-attested release.
#
# home1f: every release zip stays in data/ship_holding/ until operator
# explicitly attests by running this script. The attestation:
#   - verifies the operator's room:office PIN
#   - emits a signed ship/v1 chain event with zip sha256
#   - moves the zip to data/ship_outbox/ for collection
#
# Usage:
#   .\scripts\ship.ps1              # list pending zips
#   .\scripts\ship.ps1 home1f       # attest and ship home1f.zip
#
# Sovereignty:
#   Build agent CANNOT bypass this. The zip stays in holding indefinitely
#   until operator runs ship.ps1 with the version name. Every ship has a
#   chain event recording the operator's attestation.

param(
    [string]$Version = ""
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Stop"

if (-not (Test-Path ".\.venv\Scripts\Activate.ps1")) {
    Write-Host "No .venv found. Run .\scripts\bootstrap.ps1 first." -ForegroundColor Red
    exit 1
}

& .\.venv\Scripts\Activate.ps1

# Load .env
if (Test-Path ".\.env") {
    Get-Content ".\.env" | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]*?)\s*=\s*(.*?)\s*$') {
            $name = $matches[1].Trim()
            $value = $matches[2].Trim('"').Trim("'")
            [Environment]::SetEnvironmentVariable($name, $value, "Process")
        }
    }
}

if ([string]::IsNullOrEmpty($Version)) {
    Write-Host ""
    Write-Host ">> HOME — pending ships in holding" -ForegroundColor Cyan
    Write-Host ""
    & python -c @"
from app import ship_gate
import json
pending = ship_gate.list_pending()
if not pending:
    print('  (nothing pending — build process has not deposited any zips)')
else:
    for p in pending:
        size_kb = p['size_bytes'] // 1024
        print(f\"  {p['version']:12} {size_kb:>6} KB   sha256: {p['sha256'][:16]}...\")
        print(f\"               file: {p['name']}\")
        print(f\"               built: {p['mtime']}\")
        print()
print()
print('  To attest and ship a version:')
print('    .\\scripts\\ship.ps1 <version>')
print()
print('  Example:')
print('    .\\scripts\\ship.ps1 home1f')
"@
    exit 0
}

Write-Host ""
Write-Host ">> HOME — attest ship for version: $Version" -ForegroundColor Green
Write-Host ""

# Show the candidate so operator can verify
& python -c @"
from app import ship_gate
pending = [p for p in ship_gate.list_pending() if p['version'] == '$Version' or '$Version' in p['name']]
if not pending:
    print('ERROR: no zip in holding matches version $Version')
    print()
    print('Pending zips:')
    for p in ship_gate.list_pending():
        print(f\"  {p['version']:12} {p['name']}\")
    exit(1)
for p in pending:
    print(f\"  zip:       {p['name']}\")
    print(f\"  size:      {p['size_bytes']} bytes ({p['size_bytes']//1024} KB)\")
    print(f\"  sha256:    {p['sha256']}\")
    print(f\"  built at:  {p['mtime']}\")
"@

if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ""
Write-Host "   By attesting, you sign a ship/v1 chain event with this version + sha256." -ForegroundColor DarkCyan
Write-Host "   The zip will be moved to data\ship_outbox\ for collection." -ForegroundColor DarkCyan
Write-Host ""

# PIN prompt
$secure = Read-Host -AsSecureString "   Type room:office PIN to attest (blank to cancel)"
$BSTR = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
$pin = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($BSTR)
[System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($BSTR)

if ([string]::IsNullOrEmpty($pin)) {
    Write-Host ""
    Write-Host "   Cancelled. Zip remains in holding." -ForegroundColor Yellow
    exit 0
}

$env:_SHIP_VERSION = $Version
$env:_SHIP_PIN = $pin

& python -c @"
import os, json
from app import ship_gate
try:
    result = ship_gate.attest_and_ship(
        version=os.environ['_SHIP_VERSION'],
        operator_pin=os.environ['_SHIP_PIN'],
    )
    print()
    print('  ATTESTED.')
    print(f\"  moved to:      {result['moved_to']}\")
    print(f\"  sha256:        {result['sha256']}\")
    print(f\"  chain event:   {result['chain_event_id'] or '(chain locked — recorded in log only)'}\")
except Exception as e:
    print(f'  FAILED: {e}')
    exit(2)
"@

$exitCode = $LASTEXITCODE
Remove-Item env:_SHIP_PIN -ErrorAction SilentlyContinue
Remove-Item env:_SHIP_VERSION -ErrorAction SilentlyContinue

if ($exitCode -eq 0) {
    Write-Host ""
    Write-Host ">> Ship attested. Zip available in data\ship_outbox\" -ForegroundColor Green
    Write-Host ""
} else {
    exit $exitCode
}
