# Force-kill anything holding HOM3 ports
# Usage:  .\scripts\force-kill.ps1            # the port HOM3 noted in data\runtime-port
#         .\scripts\force-kill.ps1 -Port 8810 # specific port
#         .\scripts\force-kill.ps1 -All       # kills all Python processes (nuclear)

param(
    [int]$Port = 0,
    [switch]$All = $false
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}

if ($All) {
    Write-Host ">> Killing ALL Python processes (nuclear option)" -ForegroundColor Yellow
    $procs = Get-Process python, pythonw -ErrorAction SilentlyContinue
    if (-not $procs) {
        Write-Host "   no Python processes running"
        exit 0
    }
    foreach ($p in $procs) {
        Write-Host "   killing PID $($p.Id) ($($p.ProcessName), path: $($p.Path))" -ForegroundColor Red
        try { Stop-Process -Id $p.Id -Force -ErrorAction Stop } catch { Write-Host "     failed: $_" -ForegroundColor DarkRed }
    }
    Write-Host ">> Done. Wait 5 sec before relaunching to let sockets release." -ForegroundColor Green
    exit 0
}

if ($Port -eq 0) {
    $portFile = Join-Path (Split-Path -Parent $PSScriptRoot) "data\runtime-port"
    if (Test-Path $portFile) { $Port = [int](([string](Get-Content $portFile -Raw)).Trim() -as [int]) }
    if ($Port -eq 0) {
        Write-Host ">> HOM3 is not running from this folder (it noted no port)."
        exit 0
    }
}

Write-Host ">> Looking for processes holding port $Port" -ForegroundColor Cyan
$conns = Get-NetTCPConnection -LocalPort $Port -ErrorAction SilentlyContinue
if (-not $conns) {
    Write-Host "   nothing on port $Port"
    Write-Host "   if bind still fails, it may be in TIME_WAIT - wait 30-60 sec or use a different port"
    exit 0
}

$killed = @{}
foreach ($c in $conns) {
    $pidNum = $c.OwningProcess
    if ($killed.ContainsKey($pidNum)) { continue }
    $killed[$pidNum] = $true
    try {
        $proc = Get-Process -Id $pidNum -ErrorAction Stop
        Write-Host "   PID $pidNum : $($proc.ProcessName)" -ForegroundColor Yellow
        Write-Host "     path: $($proc.Path)" -ForegroundColor DarkGray
        Write-Host "     started: $($proc.StartTime)" -ForegroundColor DarkGray
        Stop-Process -Id $pidNum -Force -ErrorAction Stop
        Write-Host "     killed" -ForegroundColor Green
    } catch {
        Write-Host "   PID $pidNum : could not query/kill ($_)" -ForegroundColor DarkRed
    }
}
Write-Host ">> Done. Wait 5 sec before relaunching to let socket release." -ForegroundColor Green
