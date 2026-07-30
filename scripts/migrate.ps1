# Explicit DB migration runner.
#
# home1f: schema migrations are operator-attested, not automatic-on-connect.
# This script:
#   1. Snapshots affected DB files to data/backups/pre_migration/
#   2. Reads PRAGMA user_version for each registered DB
#   3. Applies migrations in order, bumping user_version after each
#   4. Logs the result so operator has an audit trail
#
# Usage:
#   .\scripts\migrate.ps1              # apply pending migrations
#   .\scripts\migrate.ps1 -DryRun      # show what would be done, don't apply
#   .\scripts\migrate.ps1 -Verbose     # detailed output
#
# Sovereignty:
#   - Pre-migration snapshot ALWAYS taken; rollback = restore the snapshot
#   - Failed migrations roll back transaction; DB stays at last good version
#   - DB version > code version → script refuses; never downgrades

param(
    [switch]$DryRun = $false,
    [switch]$VerboseOutput = $false
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Stop"

if (-not (Test-Path ".\.venv\Scripts\Activate.ps1")) {
    Write-Host "No .venv found. Run .\scripts\bootstrap.ps1 first." -ForegroundColor Red
    exit 1
}

& .\.venv\Scripts\Activate.ps1

# Load .env if present so config picks up overrides
if (Test-Path ".\.env") {
    Get-Content ".\.env" | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]*?)\s*=\s*(.*?)\s*$') {
            $name = $matches[1].Trim()
            $value = $matches[2].Trim('"').Trim("'")
            [Environment]::SetEnvironmentVariable($name, $value, "Process")
        }
    }
}

# Check the app is NOT running (would clash with migrations)
$runtimePort = ".\data\runtime-port"
if (Test-Path $runtimePort) {
    $port = (Get-Content $runtimePort -Raw).Trim()
    if ($port) {
        try {
            $conn = New-Object System.Net.Sockets.TcpClient
            $conn.Connect("127.0.0.1", [int]$port)
            $conn.Close()
            Write-Host "ERROR: app appears to be running on port $port" -ForegroundColor Red
            Write-Host "       Stop the app first (Ctrl-C in its terminal, or .\scripts\force-kill.ps1)" -ForegroundColor Red
            exit 1
        } catch {
            # Port not listening — good, proceed
        }
    }
}

Write-Host ""
Write-Host ">> HOME — DB migration runner" -ForegroundColor Green
Write-Host ""

if ($DryRun) {
    Write-Host "   DRY RUN — no changes will be applied" -ForegroundColor Yellow
    Write-Host ""
}

# Build a Python invocation that uses app.migration to handle each DB
$pyScript = @'
from __future__ import annotations
import os, sys
from pathlib import Path

DRY = ("--dry-run" in sys.argv)

dbs = []  # list of (name, db_path, current_version, target_version, migrations)

# Library DB
try:
    from app import library
    from app.migration import get_db_version
    import sqlite3
    p = library.index_db_path()
    if p.exists():
        c = sqlite3.connect(str(p))
        v = get_db_version(c)
        c.close()
    else:
        v = 0  # not yet created
    dbs.append(("library", p, v, library.LIBRARY_SCHEMA_VERSION,
                library.get_migrations()))
except Exception as e:
    print(f"  library: skipped ({type(e).__name__}: {e})")

# (Future) Ops DB, arena DB, etc. would be added here as they adopt
# the PRAGMA user_version pattern.

print()
print(f"  {'DB':12} {'current':>8}  {'target':>6}  status")
print(f"  {'-'*12} {'-'*8}  {'-'*6}  {'-'*40}")
any_pending = False
for name, path, cur, tgt, _ in dbs:
    if cur == tgt:
        status = "ok"
    elif cur > tgt:
        status = f"NEWER — refusing to downgrade (need code upgrade)"
    else:
        status = f"PENDING — {tgt - cur} migration(s) needed"
        any_pending = True
    print(f"  {name:12} {cur:>8}  {tgt:>6}  {status}")

if not any_pending:
    print()
    print("All DBs at target version. Nothing to migrate.")
    sys.exit(0)

if DRY:
    print()
    print("Dry run — re-run without --dry-run to apply.")
    sys.exit(0)

print()
print("Applying migrations...")
print()

from app.migration import run_migrations
import sqlite3
for name, path, cur, tgt, migs in dbs:
    if cur >= tgt:
        continue
    print(f"[{name}] {path}")
    c = sqlite3.connect(str(path))
    try:
        applied = run_migrations(c, migs, tgt, path, name, snapshot=True)
        for a in applied:
            print(f"  + {a}")
    except Exception as e:
        print(f"  ! FAILED: {e}")
        c.close()
        sys.exit(2)
    c.close()
    print()

print("Migrations complete.")
'@

$pyScript | Out-File -Encoding utf8 _migrate_runner.py

try {
    if ($DryRun) {
        & python _migrate_runner.py --dry-run
    } else {
        & python _migrate_runner.py
    }
    $exitCode = $LASTEXITCODE
} finally {
    Remove-Item _migrate_runner.py -ErrorAction SilentlyContinue
}

if ($exitCode -eq 0) {
    Write-Host ""
    Write-Host ">> Migration complete. Safe to start the app." -ForegroundColor Green
    Write-Host "   .\scripts\run.ps1" -ForegroundColor Cyan
} else {
    Write-Host ""
    Write-Host ">> Migration failed. DB is at last successful version." -ForegroundColor Red
    Write-Host "   Snapshot saved under data\backups\pre_migration\" -ForegroundColor Yellow
    exit $exitCode
}
