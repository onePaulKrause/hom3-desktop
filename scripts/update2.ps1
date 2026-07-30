# update2.ps1 - hardened upgrade path (v6a). Coexists with update.ps1.
#
# Usage:  .\scripts\update2.ps1 path\to\hom3vXX.zip
#
# Adds over update.ps1:
#   A. PATH-LEVEL PRESERVES: operator-owned files inside app/ (nav.json)
#      are snapshotted before copy and restored after, so no zip can
#      clobber them.
#   B. POST-COPY VERIFICATION: sentinel files are hash-compared between
#      the zip source and the install. Any mismatch prints PARTIAL APPLY
#      in red and exits 1. Silent partials are over.
#   C. RECEIPT ECHO: every MANIFEST_*.txt in the zip wrapper root is
#      named, and the landed VERSION line is printed as proof.
# ASCII-only. Never deletes. Soli Deo Gloria.

param(
    [Parameter(Mandatory=$true)]
    [string]$ZipPath
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Stop"

$scriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir

Write-Host ""
Write-Host "  HOM3 UPDATE2 (hardened)" -ForegroundColor Cyan
Write-Host "  Project root: $projectRoot"
Write-Host "  Zip:          $ZipPath"
Write-Host ""

if (-not (Test-Path $ZipPath)) {
    Write-Host "ERROR: zip not found at $ZipPath" -ForegroundColor Red
    exit 1
}

# 1. Stop python
Get-Process python* -ErrorAction SilentlyContinue |
    Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1

# 2. DB snapshot
$dbPath = Join-Path $projectRoot "data\ops.db"
if (Test-Path $dbPath) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $bdir = Join-Path $projectRoot "data\backups\manual"
    New-Item -ItemType Directory -Force -Path $bdir | Out-Null
    Copy-Item $dbPath (Join-Path $bdir "ops-$stamp-pre-update.db")
    Write-Host "[1] DB snapshot taken" -ForegroundColor Green
}

# 3. Extract
$tempRoot = Join-Path $env:TEMP "hom3-update2-$([guid]::NewGuid())"
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null
Expand-Archive -Path $ZipPath -DestinationPath $tempRoot -Force

$candidates = Get-ChildItem -Path $tempRoot -Directory | Where-Object {
    ($_.Name -ne "__MACOSX") -and (Test-Path (Join-Path $_.FullName "app"))
}
if ($candidates.Count -eq 0) {
    Write-Host "ERROR: zip has no top-level folder containing app/" -ForegroundColor Red
    Remove-Item -Recurse -Force $tempRoot
    exit 1
}
$newCodeRoot = $candidates[0].FullName
Write-Host "[2] Wrapper: $($candidates[0].Name)" -ForegroundColor Gray

# 3b. Receipt echo
$receipts = Get-ChildItem -Path $newCodeRoot -Filter "MANIFEST_*.txt" -File `
    -ErrorAction SilentlyContinue
if ($receipts) {
    Write-Host "[3] Receipts in zip: $($receipts.Name -join ', ')" -ForegroundColor Cyan
} else {
    Write-Host "[3] WARNING: no MANIFEST in zip wrapper root" -ForegroundColor Yellow
}

# 4. Snapshot path-level preserves
# v6j: operator-generated files that a zip must never clobber.
# mesh_vendor/*_pb2.py are produced ON THE BOX by the vendoring script;
# the whole point is that an update cannot delete or replace them.
$pathPreserved = @("app\static\overlay\nav.json")
$dirPreserved  = @("app\mesh_vendor\meshtastic")
$saved = @{}
foreach ($rel in $pathPreserved) {
    $p = Join-Path $projectRoot $rel
    if (Test-Path $p) {
        $saved[$rel] = [IO.File]::ReadAllBytes($p)
        Write-Host "[4] Preserving: $rel" -ForegroundColor Gray
    }
}
# generated protobufs: snapshot every *_pb2.py so a zip cannot clobber them
foreach ($d in $dirPreserved) {
    $dp = Join-Path $projectRoot $d
    if (Test-Path $dp) {
        Get-ChildItem $dp -Filter "*_pb2.py" -File -ErrorAction SilentlyContinue |
            ForEach-Object {
                $r = Join-Path $d $_.Name
                $saved[$r] = [IO.File]::ReadAllBytes($_.FullName)
            }
        Write-Host "[4] Preserving generated protobufs in $d" -ForegroundColor Gray
    }
}

# 5. Additive copy (top-level preserves as before)
$preserved = @("data", ".env", ".venv", "validation_results.csv",
               "show_media.py", "inspect_db.py", "inspect2.py")
$copied = 0
Get-ChildItem -Path $newCodeRoot -Recurse | ForEach-Object {
    $rel = $_.FullName.Substring($newCodeRoot.Length + 1)
    $top = $rel.Split([IO.Path]::DirectorySeparatorChar)[0]
    if ($preserved -contains $top) { return }
    $dest = Join-Path $projectRoot $rel
    if ($_.PSIsContainer) {
        New-Item -ItemType Directory -Force -Path $dest | Out-Null
    } else {
        $dd = Split-Path -Parent $dest
        if (-not (Test-Path $dd)) {
            New-Item -ItemType Directory -Force -Path $dd | Out-Null
        }
        Copy-Item -Path $_.FullName -Destination $dest -Force
        $copied++
    }
}
Write-Host "[5] Copied $copied files" -ForegroundColor Green

# 6. Restore path-level preserves
foreach ($rel in $saved.Keys) {
    $p = Join-Path $projectRoot $rel
    $dd = Split-Path -Parent $p
    if (-not (Test-Path $dd)) {
        New-Item -ItemType Directory -Force -Path $dd | Out-Null
    }
    [IO.File]::WriteAllBytes($p, $saved[$rel])
    Write-Host "[6] Restored: $rel" -ForegroundColor Green
}

# 7. Post-copy verification on sentinels present in the zip
$sentinels = @("app\version.py", "app\main.py",
               "app\templates\_base.html",
               "app\static\js\hom3_v3u_boot.js")
$fail = $false
foreach ($rel in $sentinels) {
    $src = Join-Path $newCodeRoot $rel
    $dst = Join-Path $projectRoot $rel
    if (-not (Test-Path $src)) { continue }
    $h1 = (Get-FileHash $src -Algorithm SHA256).Hash
    $h2 = (Get-FileHash $dst -Algorithm SHA256).Hash
    if ($h1 -ne $h2) {
        Write-Host "[7] MISMATCH: $rel" -ForegroundColor Red
        $fail = $true
    }
}
Remove-Item -Recurse -Force $tempRoot
if ($fail) {
    Write-Host ""
    Write-Host "  PARTIAL APPLY -- install does not match the zip." -ForegroundColor Red
    Write-Host "  Do not run. Re-apply or investigate the root path above." -ForegroundColor Red
    exit 1
}
Write-Host "[7] Sentinel verification: PASS" -ForegroundColor Green

# 8. Landed proof
$verFile = Join-Path $projectRoot "app\version.py"
if (Test-Path $verFile) {
    $line = Select-String -Path $verFile -Pattern '^VERSION' |
        Select-Object -First 1
    Write-Host "[8] Landed: $($line.Line)" -ForegroundColor Cyan
}
Write-Host ""
Write-Host "  UPDATE2 COMPLETE. Next: .\scripts\run.ps1" -ForegroundColor Green
Write-Host ""
