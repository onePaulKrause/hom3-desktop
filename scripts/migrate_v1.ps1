# scripts/migrate_v1.ps1 — Path C v0→v1 chain migration
#
# Run this ONCE after upgrading to home1h to migrate the operator's
# pre-v1 chain to the v1 canonical-bytes substrate per CONSTELLATION.md v1.
#
# What happens:
#   1. Pre-migration snapshot of logbook.db, secrets.db, ops.db saved to
#      data/backups/manual/pre_v1_migration_<timestamp>/
#   2. logbook.db -> logbook_v0_archive.db (atomic rename)
#   3. v0 archive verified readable
#   4. Fresh logbook.db initialized with v1 schema
#   5. v1 device/v1 genesis emitted (signed by operator's root key)
#   6. Migration log written to data/logbook_migration_log.json
#
# After migration:
#   - Audit viewer at /audit shows live v1 chain (default)
#   - Audit viewer at /audit?chain=v0 shows archived v0 chain (read-only)
#   - Both chains participate in backup discipline
#   - OTS proofs for v0 events remain valid against Bitcoin
#
# REQUIRES:
#   - App is NOT running (no port lock)
#   - Operator's session signer is unlockable (root key derivation
#     from master mnemonic must succeed)
#   - Logbook room session must be unlocked or this script unlocks via
#     prompted PIN

param(
    [switch]$DryRun,
    [switch]$Force,
    [string]$Reason
)

$ErrorActionPreference = "Stop"

$ScriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppRoot = Split-Path -Parent $ScriptRoot
$DataDir = Join-Path $AppRoot "data"

if (-not (Test-Path $DataDir)) {
    Write-Host "ERROR: data dir not found at $DataDir" -ForegroundColor Red
    exit 1
}

# Check the app isn't running
$portFile = Join-Path $DataDir "runtime-port"
if (Test-Path $portFile) {
    $port = (Get-Content $portFile -Raw).Trim()
    Write-Host "ERROR: App appears to be running on port $port (data/runtime-port exists)." -ForegroundColor Red
    Write-Host "Stop the app first: PWR button, force-kill.ps1, or Get-Process python | Stop-Process -Force" -ForegroundColor Yellow
    exit 1
}

Write-Host "Path C: v0 -> v1 chain migration" -ForegroundColor Cyan
Write-Host "================================" -ForegroundColor Cyan
Write-Host ""

# Run the python migration via app module
$pyCmd = @"
import sys, os
sys.path.insert(0, r'$AppRoot')
os.environ['LLM_OPS_DATA_DIR'] = r'$DataDir'

from pathlib import Path
from app import path_c_migration

data_dir = Path(r'$DataDir')

# Check status
needed = path_c_migration.is_path_c_needed(data_dir)
print(f'is_path_c_needed: {needed}')

if not needed:
    archive = data_dir / 'logbook_v0_archive.db'
    if archive.exists():
        print('Archive already exists; migration was previously run.')
        latest = path_c_migration.latest_migration(data_dir)
        if latest:
            print(f'  migration_id: {latest[\"migration_id\"]}')
            print(f'  archived_at:  {latest[\"archived_at\"]}')
            print(f'  event_count:  {latest[\"archive_event_count\"]}')
    else:
        print('No pre-v1 chain found. Either:')
        print('  - This is a fresh install (no logbook.db) — nothing to migrate')
        print('  - logbook.db has only v1 events — already on v1 substrate')
    sys.exit(0)

if '$DryRun' == 'True':
    print()
    print('DRY RUN: would migrate the following:')
    import sqlite3
    conn = sqlite3.connect(str(data_dir / 'logbook.db'))
    try:
        total = conn.execute('SELECT COUNT(*) FROM logbook_events').fetchone()[0]
        kinds = conn.execute(
            'SELECT kind, COUNT(*) FROM logbook_events GROUP BY kind ORDER BY 2 DESC'
        ).fetchall()
        print(f'  Total events to archive: {total}')
        print(f'  Breakdown by kind:')
        for k, c in kinds:
            print(f'    {k:35s} {c}')
    finally:
        conn.close()
    print()
    print('Re-run without -DryRun to execute.')
    sys.exit(0)
"@

Write-Host "Checking migration status..."
$ok = $false
try {
    & python -c $pyCmd
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Status check failed." -ForegroundColor Red
        exit 1
    }
    $ok = $true
} catch {
    Write-Host "Status check failed: $_" -ForegroundColor Red
    exit 1
}

if ($DryRun) {
    exit 0
}

# Get reason if not provided
if (-not $Reason) {
    $Reason = "v0->v1 canonical-bytes spec migration per CONSTELLATION.md v1"
}

# Confirm
if (-not $Force) {
    Write-Host ""
    Write-Host "READY TO MIGRATE." -ForegroundColor Yellow
    Write-Host "  Reason: $Reason" -ForegroundColor Yellow
    Write-Host ""
    Write-Host "This will:" -ForegroundColor Yellow
    Write-Host "  1. Snapshot logbook.db + secrets.db + ops.db" -ForegroundColor Yellow
    Write-Host "  2. Rename logbook.db -> logbook_v0_archive.db" -ForegroundColor Yellow
    Write-Host "  3. Initialize fresh v1 logbook.db" -ForegroundColor Yellow
    Write-Host "  4. Emit v1 genesis event" -ForegroundColor Yellow
    Write-Host ""
    $confirm = Read-Host "Type YES to proceed"
    if ($confirm -ne "YES") {
        Write-Host "Aborted." -ForegroundColor Red
        exit 1
    }
}

# Execute migration
Write-Host ""
Write-Host "Migrating..." -ForegroundColor Cyan

$migrateCmd = @"
import sys, os, getpass
sys.path.insert(0, r'$AppRoot')
os.environ['LLM_OPS_DATA_DIR'] = r'$DataDir'

from pathlib import Path
from app import path_c_migration, ops_chain, secrets as secrets_mod, db

data_dir = Path(r'$DataDir')
db.init_db()

# Unlock the operator's signer
print('Unlock home session (operator root key)...')
home_pin = getpass.getpass('Home PIN: ')
unlock_result = ops_chain.unlock_with_pin(home_pin)
if not unlock_result.get('ok'):
    print(f'Unlock failed: {unlock_result}')
    sys.exit(1)
signer = ops_chain._session_signer
if signer is None:
    print('Signer is None after unlock — unexpected')
    sys.exit(1)

result = path_c_migration.execute_path_c_migration(
    data_dir, signer, reason='$Reason'
)
if result.success:
    print('SUCCESS')
    print(f'  Archived events: {result.archived_event_count}')
    print(f'  Archive path:    {result.archive_path}')
    print(f'  Snapshot dir:    {result.snapshot_dir}')
    print(f'  New v1 genesis:  event_id={result.new_genesis_event_id}')
    if result.error:
        print(f'  Note: {result.error}')
else:
    print(f'FAILED: {result.error}')
    sys.exit(1)
"@

try {
    & python -c $migrateCmd
    if ($LASTEXITCODE -ne 0) {
        Write-Host ""
        Write-Host "Migration failed. Snapshot is in data/backups/manual/." -ForegroundColor Red
        Write-Host "Restore by renaming logbook_v0_archive.db -> logbook.db if needed." -ForegroundColor Red
        exit 1
    }
    Write-Host ""
    Write-Host "Migration complete. Start the app with .\scripts\run.ps1" -ForegroundColor Green
    Write-Host "Audit viewer:  http://127.0.0.1:<port>/audit          (live v1 chain)" -ForegroundColor Green
    Write-Host "Archive view:  http://127.0.0.1:<port>/audit?chain=v0 (read-only v0)" -ForegroundColor Green
} catch {
    Write-Host "Migration failed: $_" -ForegroundColor Red
    exit 1
}
