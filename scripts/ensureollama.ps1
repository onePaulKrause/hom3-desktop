# ensureollama.ps1 - make "boots online" true by construction (v6b).
# Checks the local Ollama daemon; starts it if installed but down;
# waits for readiness; always prints one honest [ollama] line.
# Only acts when OLLAMA_BASE_URL points at this machine. Never blocks
# launch: worst case is a clear warning and the app runs model-offline.
# ASCII-only.

$base = if ($env:OLLAMA_BASE_URL) { $env:OLLAMA_BASE_URL } else { "http://localhost:11434" }
try { $u = [Uri]$base } catch { Write-Host "[ollama] bad OLLAMA_BASE_URL: $base" -ForegroundColor Yellow; return }

$isLocal = @("localhost", "127.0.0.1", "::1") -contains $u.Host
if (-not $isLocal) {
    Write-Host "[ollama] remote endpoint ($($u.Host)) - not managed here" -ForegroundColor Gray
    return
}

function Test-OllamaUp {
    try {
        $c = New-Object Net.Sockets.TcpClient
        $ok = $c.ConnectAsync($u.Host, $u.Port).Wait(1500)
        $c.Close()
        return $ok
    } catch { return $false }
}

if (Test-OllamaUp) {
    Write-Host "[ollama] up at $base" -ForegroundColor Green
    return
}

$bin = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $bin) {
    Write-Host "[ollama] NOT RUNNING and ollama not on PATH." -ForegroundColor Yellow
    Write-Host "[ollama] Local model features will show OFFLINE until it runs." -ForegroundColor Yellow
    return
}

Write-Host "[ollama] down - starting daemon..." -ForegroundColor Yellow
Start-Process -FilePath $bin.Source -ArgumentList "serve" -WindowStyle Hidden
$deadline = (Get-Date).AddSeconds(20)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 800
    if (Test-OllamaUp) {
        Write-Host "[ollama] STARTED and ready at $base" -ForegroundColor Green
        return
    }
}
Write-Host "[ollama] start attempted but not ready after 20s - check 'ollama serve' manually" -ForegroundColor Red
