# HOME smoke suite (homev1r) — one command, a PASS/FAIL table.
# Run AFTER run.ps1 is serving:   .\scripts\smoke.ps1
# Different port:                 .\scripts\smoke.ps1 -BaseUrl http://127.0.0.1:XXXX
param([string]$BaseUrl = "")

# Auto-detect the live port: run.ps1 writes it to data/runtime-port for
# exactly this purpose (ephemeral ports are a screen-share-leak defense —
# the smoke suite respects the house pattern instead of hardcoding 8000).
if (-not $BaseUrl) {
    $portFile = Join-Path $PSScriptRoot "..\data\runtime-port"
    if (Test-Path $portFile) {
        $port = (Get-Content $portFile -Raw).Trim()
        $BaseUrl = "http://127.0.0.1:$port"
    } else {
        Write-Host "data/runtime-port not found — is HOME running? (or pass -BaseUrl)" -ForegroundColor Yellow
        exit 1
    }
}

$results = @()
function Probe($name, $method, $path, $body, $expectOk = $true) {
    try {
        if ($method -eq "GET") {
            $r = Invoke-WebRequest -Uri "$BaseUrl$path" -Method GET -UseBasicParsing -TimeoutSec 20
        } else {
            $r = Invoke-WebRequest -Uri "$BaseUrl$path" -Method POST -Body $body -ContentType "application/json" -UseBasicParsing -TimeoutSec 30
        }
        $ok = $r.StatusCode -ge 200 -and $r.StatusCode -lt 300
        $script:results += [pscustomobject]@{Test=$name; Status=$r.StatusCode; Result=$(if($ok){"PASS"}else{"FAIL"})}
    } catch {
        $code = $_.Exception.Response.StatusCode.value__
        $script:results += [pscustomobject]@{Test=$name; Status=$code; Result="FAIL ($($_.Exception.Message.Split("`n")[0]))"}
    }
}

Write-Host "HOME smoke suite -> $BaseUrl" -ForegroundColor Cyan

# Pages (the whole frozen surface)
foreach ($p in @("/", "/stream", "/security", "/arcade", "/nft", "/memorabilia", "/library", "/media", "/avatar", "/stage")) {
    Probe "page $p" GET $p
}
# APIs (read paths)
Probe "models config"     GET "/api/models/config"
Probe "media list"        GET "/api/media/list"
Probe "security report"   GET "/api/security/report"
Probe "ui tabs"           GET "/api/ui/tabs"
Probe "nft library"       GET "/api/nft/library"
Probe "memorabilia list"  GET "/api/memorabilia/list"
Probe "stream chat state" GET "/api/stream/chat"
Probe "lite model"        GET "/api/lite/model"

# Ingest probe: tiny wav through the WHOLE pipe (the path that bit us 5x)
$tmp = Join-Path $env:TEMP "smoke_probe.wav"
[byte[]]$wav = [byte[]](0x52,0x49,0x46,0x46,0x24,0,0,0,0x57,0x41,0x56,0x45,0x66,0x6D,0x74,0x20,16,0,0,0,1,0,1,0,0x80,0x3E,0,0,0,0x7D,0,0,2,0,16,0,0x64,0x61,0x74,0x61,0,0,0,0)
[IO.File]::WriteAllBytes($tmp, $wav)
try {
    $r = Invoke-WebRequest -Uri "$BaseUrl/api/media/upload" -Method POST -InFile $tmp -Headers @{"x-filename"="smoke_probe (test) [ok].wav"} -ContentType "application/octet-stream" -UseBasicParsing -TimeoutSec 30
    $results += [pscustomobject]@{Test="INGEST (messy filename)"; Status=$r.StatusCode; Result="PASS"}
} catch {
    $results += [pscustomobject]@{Test="INGEST (messy filename)"; Status=$_.Exception.Response.StatusCode.value__; Result="FAIL <-- the historic 413/400 path"}
}

$results | Format-Table -AutoSize
$fails = @($results | Where-Object {$_.Result -notlike "PASS*"}).Count
if ($fails -eq 0) { Write-Host "ALL $($results.Count) PROBES PASS — surface is sound." -ForegroundColor Green }
else { Write-Host "$fails of $($results.Count) probes FAILED — paste this table back for fixes." -ForegroundColor Yellow }
