# unregister_scheme.ps1 — remove the home:// URI scheme registration (R4).
# Reversibility: the OS-touch is fully undoable, per-user, no residue.

$ErrorActionPreference = "Stop"
$base = "HKCU:\Software\Classes\home"

if (Test-Path $base) {
    Remove-Item -Path $base -Recurse -Force
    Write-Host "home:// URI scheme unregistered." -ForegroundColor Green
} else {
    Write-Host "home:// scheme was not registered. Nothing to do." -ForegroundColor Yellow
}
