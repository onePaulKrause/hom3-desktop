# register_scheme.ps1 — register the home:// custom URI scheme (R4).
#
# The ONE minor OS-touch (Overwatch's contract §7): registers home:// so
# clicked home:// links open in HOME. NOT a filesystem driver, NOT boot-
# order, NOT "owns every file" — just a URL handler. Per-user (HKCU, no
# admin required), reversible (unregister_scheme.ps1).
#
# When a user clicks home://you/library/... the OS invokes:
#   python -m app.home_scheme "home://you/library/..."
# which finds the running HOME and opens it at /home/open.

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot

# home3a: pin the handler to a DETERMINISTIC python, not PATH luck. Prefer
# the repo's venv (which has HOME's deps), then a venv pythonw, then fall
# back to PATH. This fixes the home2z install bug where the handler used
# whatever pythonw was on PATH (system Python), which may lack HOME's deps.
$venvPyw = Join-Path $repoRoot ".venv\Scripts\pythonw.exe"
$venvPy  = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (Test-Path $venvPyw) {
    $launcher = $venvPyw
} elseif (Test-Path $venvPy) {
    $launcher = $venvPy
} else {
    $pyw = (Get-Command pythonw -ErrorAction SilentlyContinue)
    $launcher = if ($pyw) { $pyw.Source } else { "python" }
}
Write-Host "Handler python: $launcher" -ForegroundColor DarkGray

# The command the OS runs. %1 is the clicked URL. We cd to the repo so
# `-m app.home_scheme` resolves, then pass the URL.
$cmd = "`"$launcher`" -c `"import os,sys; os.chdir(r'$repoRoot'); from app.home_scheme import open_home_url; sys.exit(open_home_url(sys.argv[1]))`" `"%1`""

$base = "HKCU:\Software\Classes\home"

Write-Host "Registering home:// URI scheme (per-user, HKCU)..." -ForegroundColor Cyan
New-Item -Path $base -Force | Out-Null
Set-ItemProperty -Path $base -Name "(default)" -Value "URL:HOME Protocol"
Set-ItemProperty -Path $base -Name "URL Protocol" -Value ""

New-Item -Path "$base\shell\open\command" -Force | Out-Null
Set-ItemProperty -Path "$base\shell\open\command" -Name "(default)" -Value $cmd

Write-Host "Done. home:// links now open in HOME." -ForegroundColor Green
Write-Host "Test:  start `"`" `"home://you/office`"" -ForegroundColor Yellow
Write-Host "(HOME must be running — scripts\run.ps1 — for the link to resolve.)"
Write-Host "Unregister with scripts\unregister_scheme.ps1"
