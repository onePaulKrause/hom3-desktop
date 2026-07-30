# stop.ps1 — single-command shutdown for HOME (Office room).
#
# Replaces "Ctrl-C and wait" with a deterministic shutdown sequence.
#
# Usage:
#   .\scripts\stop.ps1              # graceful → port-based kill → nuclear
#   .\scripts\stop.ps1 -Force       # skip graceful, go straight to port kill
#   .\scripts\stop.ps1 -Nuclear     # skip all attempts, kill all python.exe
#   .\scripts\stop.ps1 -Port 8810   # operate on a non-default port
#
# Sequence (default mode):
#   1. Try graceful: POST /api/system/shutdown on the running port.
#      This signs killswitch/v1 to the chain before exit (forensic integrity).
#      If it succeeds, the process exits within ~5 seconds.
#   2. Wait up to 8s for the port to free.
#   3. If still bound, fall back to force-kill by port (same as
#      force-kill.ps1 -Port).
#   4. If THAT fails, last resort: kill every python.exe / pythonw.exe.

param(
    [int]$Port = 8888,
    [switch]$Force = $false,
    [switch]$Nuclear = $false
)

try { Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force } catch {}
$ErrorActionPreference = "Continue"

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  HOME — Office room shutdown" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""

function Test-PortFree($p) {
    $occupied = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue
    return -not $occupied
}

function Kill-ByPort($p) {
    Write-Host "[escalate] killing whoever holds port $p ..." -ForegroundColor Yellow
    $conns = Get-NetTCPConnection -LocalPort $p -ErrorAction SilentlyContinue
    if (-not $conns) {
        Write-Host "  nothing on port $p" -ForegroundColor Gray
        return $true
    }
    $killed = @{}
    foreach ($c in $conns) {
        $pidNum = $c.OwningProcess
        if ($killed.ContainsKey($pidNum)) { continue }
        $killed[$pidNum] = $true
        try {
            $proc = Get-Process -Id $pidNum -ErrorAction Stop
            Write-Host "  PID $pidNum : $($proc.ProcessName)" -ForegroundColor Yellow
            Stop-Process -Id $pidNum -Force -ErrorAction Stop
            Write-Host "  killed" -ForegroundColor Green
        } catch {
            Write-Host "  PID $pidNum : could not kill ($_)" -ForegroundColor Red
        }
    }
    Start-Sleep -Seconds 1
    return Test-PortFree $p
}

function Kill-Nuclear {
    Write-Host "[nuclear] killing ALL python processes ..." -ForegroundColor Red
    $procs = Get-Process python, pythonw -ErrorAction SilentlyContinue
    if (-not $procs) {
        Write-Host "  no python processes running" -ForegroundColor Gray
        return $true
    }
    foreach ($p in $procs) {
        Write-Host "  killing PID $($p.Id) ($($p.ProcessName))" -ForegroundColor Red
        try { Stop-Process -Id $p.Id -Force -ErrorAction Stop } catch {}
    }
    Start-Sleep -Seconds 2
    return $true
}

# --- Mode: -Nuclear ---
if ($Nuclear) {
    Kill-Nuclear
    Write-Host ""
    Write-Host "DONE." -ForegroundColor Green
    Write-Host "Wait 5s before re-launching to let sockets release." -ForegroundColor DarkGray
    exit 0
}

# --- Mode: -Force ---
if ($Force) {
    if (Test-PortFree $Port) {
        Write-Host "Port $Port is already free — nothing to do." -ForegroundColor Green
        exit 0
    }
    $ok = Kill-ByPort $Port
    if (-not $ok) { Kill-Nuclear }
    Write-Host ""
    Write-Host "DONE." -ForegroundColor Green
    exit 0
}

# --- Default: graceful → port → nuclear ---
if (Test-PortFree $Port) {
    Write-Host "Port $Port is already free — HOME isn't running." -ForegroundColor Green
    exit 0
}

Write-Host "[1/3] Attempting graceful shutdown via /api/system/shutdown ..." -ForegroundColor Yellow
try {
    $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/system/shutdown" `
                              -Method POST -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
    Write-Host "  shutdown signal accepted (HTTP $($resp.StatusCode))" -ForegroundColor Green
} catch {
    # 401/403 (locked, or PIN required) is fine — the endpoint exists, just refused.
    # Network failure is also fine — we'll escalate.
    Write-Host "  graceful shutdown unavailable ($_)" -ForegroundColor DarkYellow
}

Write-Host "[2/3] Waiting up to 8s for clean exit ..." -ForegroundColor Yellow
$waited = 0
while ($waited -lt 8) {
    if (Test-PortFree $Port) {
        Write-Host "  port $Port released after ${waited}s — clean exit" -ForegroundColor Green
        Write-Host ""
        Write-Host "DONE." -ForegroundColor Green
        exit 0
    }
    Start-Sleep -Seconds 1
    $waited++
    Write-Host "  ...waiting (${waited}s)" -ForegroundColor DarkGray
}

Write-Host "[3/3] Still bound — escalating to force-kill ..." -ForegroundColor Yellow
$ok = Kill-ByPort $Port
if (-not $ok) {
    Write-Host "  port-kill failed — going nuclear" -ForegroundColor Red
    Kill-Nuclear
}

Write-Host ""
if (Test-PortFree $Port) {
    Write-Host "DONE. Port $Port is free." -ForegroundColor Green
} else {
    Write-Host "PORT STILL BOUND. Try again, or manually:" -ForegroundColor Red
    Write-Host "  .\scripts\stop.ps1 -Nuclear" -ForegroundColor Yellow
}
Write-Host "Wait 5s before re-launching to let sockets release." -ForegroundColor DarkGray
Write-Host ""
