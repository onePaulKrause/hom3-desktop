# cleanup_v6a.ps1 - demote known debris. NEVER-CLOBBER: files are moved
# to data\trash_v6a\, not deleted. Caches (__pycache__) are regenerable
# and are removed outright. Run once after applying hom3v6a.zip.
# ASCII-only.

$ErrorActionPreference = "Stop"
$scriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
$trash = Join-Path $projectRoot "data\trash_v6a"
New-Item -ItemType Directory -Force -Path $trash | Out-Null

$demote = @(
    "app\templates\helm.html.bak_v3w",
    "app\templates\library.html.bak_v3x"
)
foreach ($rel in $demote) {
    $p = Join-Path $projectRoot $rel
    if (Test-Path $p) {
        Move-Item -Path $p -Destination $trash -Force
        Write-Host "demoted: $rel -> data\trash_v6a\" -ForegroundColor Yellow
    } else {
        Write-Host "absent:  $rel" -ForegroundColor Gray
    }
}

Get-ChildItem -Path $projectRoot -Recurse -Directory -Filter "__pycache__" |
    Where-Object { $_.FullName -notmatch "\\\.venv\\" } |
    ForEach-Object {
        Remove-Item -Recurse -Force $_.FullName
        Write-Host "cache removed: $($_.FullName)" -ForegroundColor Gray
    }

Write-Host "cleanup_v6a done. Nothing deleted except caches." -ForegroundColor Green
