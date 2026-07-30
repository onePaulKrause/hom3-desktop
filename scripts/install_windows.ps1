param([switch]$FromLauncher)
# ============================================================
#  HOM3 - Windows installer (double-click HOM3.cmd, or run me)
#  Automates everything it can; SKIP at every optional step.
# ============================================================
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
function Step($t){ Write-Host "`n== $t ==" -ForegroundColor Green }
function Ok($t){ Write-Host "  + $t" -ForegroundColor Green }
function Warn($t){ Write-Host "  ! $t" -ForegroundColor Yellow }

Step "HOM3 install - your machine, your AI, your rules"
Write-Host "  Every optional step can be skipped and finished later in Settings."

# --- 1. Python ---
Step "1/5 Checking Python 3"
$py = $null
foreach ($cand in @("py","python","python3")) {
  try { & $cand --version *> $null; if ($LASTEXITCODE -eq 0) { $py = $cand; break } } catch {}
}
if ($py) { Ok "Python found: $((& $py --version) 2>&1)" }
else {
  Warn "Python 3 not found. Opening the download page - install it (check"
  Warn "'Add python.exe to PATH'), then double-click HOM3.cmd again."
  Start-Process "https://www.python.org/downloads/windows/"
  Read-Host "  Press Enter to exit"; exit 1
}

# --- 2. Environment (automatic) ---
Step "2/5 Building the HOM3 environment (automatic, one time)"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\bootstrap.ps1"
if ($LASTEXITCODE -ne 0) { Warn "bootstrap failed - see message above"; Read-Host "Enter to exit"; exit 1 }
Ok "environment ready"

# --- 3. Local AI (recommended; SKIPPABLE) ---
Step "3/5 Local AI model (recommended - fully private, runs on this PC)"
Write-Host "  16GB RAM handles an 8B model well; 32GB runs 14B comfortably;"
Write-Host "  8GB: use a 3B model - or skip entirely."
$haveOllama = $false
try { & ollama --version *> $null; if ($LASTEXITCODE -eq 0) { $haveOllama = $true } } catch {}
if ($haveOllama) {
  Ok "Ollama is installed"
  $m = Read-Host "  Pull a starter model now? [1] qwen3:8b  [2] qwen3:14b (32GB+)  [s]kip"
  switch ($m) {
    "1" { ollama pull qwen3:8b }
    "2" { ollama pull qwen3:14b }
    default { Warn "skipped - set up anytime in Settings -> MODELS" }
  }
} else {
  $a = Read-Host "  Open the Ollama download page now? [y/N/s]kip"
  if ($a -match "^[yY]") { Start-Process "https://ollama.com/download/windows"
    Write-Host "  Install it, then in a terminal: ollama pull qwen3:8b - HOM3 will detect it." }
  else { Warn "skipped - HOM3 runs fine without AI; add it later in Settings -> MODELS" }
}

# --- 3.5 Voice models (recommended; SKIPPABLE) ---
Step "Voice models (~200MB once, then fully offline)"
$vw = "firstmate\models\whisper\ggml-base.en.bin"
$vp = "firstmate\models\piper\voices\en_US-amy-medium.onnx"
if ((Test-Path $vw) -and (Test-Path $vp)) { Ok "voice models present" }
else {
  $vv = Read-Host "  Download them now so SPACE-to-talk works out of the box? [Y/n/s]kip"
  if ($vv -notmatch "^[nNsS]") {
    New-Item -ItemType Directory -Force -Path "firstmate\models\whisper","firstmate\models\piper\voices" | Out-Null
    try {
      Invoke-WebRequest "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin" -OutFile $vw
      Invoke-WebRequest "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx" -OutFile $vp
      Invoke-WebRequest "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx.json" -OutFile "$vp.json"
      Ok "voice ready - hold SPACE and talk"
    } catch { Warn "download hiccup - finish later on the /setup page in HOM3" }
  } else { Warn "skipped - the /setup page in HOM3 can fetch them anytime" }
}

# --- 4. License file (optional; never required to run) ---
Step "4/5 License file (optional)"
if (Test-Path "data\license.json") { Ok "license file present" }
else {
  Write-Host "  If you received license-<you>.json, drop it at: $(Get-Location)\data\license.json"
  Warn "no license file - HOM3 is fully functional regardless (updates need one)"
}

# --- 5. Desktop shortcut (SKIPPABLE) ---
Step "5/5 Desktop shortcut"
$d = Read-Host "  Put a HOM3 launcher on your Desktop? [Y/n]"
if ($d -notmatch "^[nN]") {
  try {
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut("$([Environment]::GetFolderPath('Desktop'))\HOM3.lnk")
    $lnk.TargetPath = "$(Get-Location)\HOM3.cmd"
    $lnk.WorkingDirectory = "$(Get-Location)"
    $lnk.IconLocation = "$(Get-Location)\assets\HOM3.ico,0"
    $lnk.Save()
    Ok "Desktop -> HOM3 (double-click to launch)"
  } catch { Warn "couldn't create shortcut - launch via HOM3.cmd in this folder" }
}

Step "Install complete"
Write-Host "  Launch:     double-click HOM3 on your Desktop (or HOM3.cmd here)"
Write-Host "  First boot: set your office PIN - that's your front door."
Write-Host "  Talk:       open FIRST MATE (bottom-left), hold SPACE."
Write-Host "  Docs:       docs\INSTALL_WINDOWS.txt and docs\USING_HOM3.txt"
if (-not $FromLauncher) {
  $go = Read-Host "  Launch HOM3 now? [Y/n]"
  if ($go -notmatch "^[nN]") { powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\run.ps1" }
}
