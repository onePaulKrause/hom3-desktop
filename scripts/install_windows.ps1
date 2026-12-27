param([switch]$FromLauncher)
# ============================================================
#  HOM3 - Windows installer (double-click HOM3.cmd, or run me)
#  Automates everything it can; every optional step can be skipped.
# ============================================================
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath (Split-Path $PSScriptRoot -Parent)
function Step($t){ Write-Host "`n== $t ==" -ForegroundColor Green }
function Ok($t){ Write-Host "  + $t" -ForegroundColor Green }
function Warn($t){ Write-Host "  ! $t" -ForegroundColor Yellow }

function Get-Checked($url, $dest, $sha) {
  # Downloads one file and keeps it only if it is exactly the expected one
  $ProgressPreference = "SilentlyContinue"
  $part = "$dest.part"
  Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $part
  if ((Get-FileHash -Algorithm SHA256 -LiteralPath $part).Hash -ne $sha) {
    Remove-Item -LiteralPath $part -Force
    throw "the downloaded file is not the expected one"
  }
  Move-Item -LiteralPath $part -Destination $dest -Force
}

Step "HOM3 install - your machine, your AI, your rules"
Write-Host "  Every optional step can be skipped."

# --- 1. Environment (automatic) ---
Step "1/4 Building the HOM3 environment (automatic, one time)"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\bootstrap.ps1"
$setup = $LASTEXITCODE
if ($setup -eq 3) {
  $a = Read-Host "  Open the Python 3.12 page in your browser now? [Y/n]"
  if ($a -notmatch "^[nN]") { Start-Process "https://www.python.org/downloads/release/python-31210/" }
  Write-Host "  When Python 3.12 is installed, double-click HOM3.cmd again."
  exit 1
}
if ($setup -ne 0) { Warn "setup stopped - the message above says why"; exit 1 }
Ok "environment ready"

# --- 2. Voice models (SKIPPABLE) ---
Step "2/4 First Mate's voice files (downloaded once, then fully offline)"
$vw = "firstmate\models\whisper\ggml-base.en.bin"
$vp = "firstmate\models\piper\voices\en_US-amy-medium.onnx"
if ((Test-Path $vw) -and (Test-Path $vp)) { Ok "voice models present - hold SPACE and talk" }
else {
  $mb = 0
  if (-not (Test-Path $vw)) { $mb += 148 }
  if (-not (Test-Path $vp)) { $mb += 63 }
  $vv = Read-Host "  Download the missing $mb MB now, so holding SPACE to talk works? [Y/n]"
  if ($vv -notmatch "^[nNsS]") {
    try {
      [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
      Write-Host "  downloading - this takes a few minutes, with no progress bar..."
      New-Item -ItemType Directory -Force -Path "firstmate\models\whisper", "firstmate\models\piper\voices" | Out-Null
      if (-not (Test-Path $vw)) {
        Get-Checked "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin" $vw "a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002"
      }
      if (-not (Test-Path $vp)) {
        Get-Checked "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx" $vp "b3a6e47b57b8c7fbe6a0ce2518161a50f59a9cdd8a50835c02cb02bdd6206c18"
      }
      Ok "voice ready - hold SPACE and talk"
    } catch { Warn "download stopped: $($_.Exception.Message)"; Warn "HOM3's first page can fetch them too, or run scripts\install_windows.ps1 again" }
  } else { Warn "skipped - HOM3's first page can fetch them too, or run scripts\install_windows.ps1 again" }
}

if (-not (Test-Path (Join-Path $env:SystemRoot "System32\msvcp140.dll"))) {
  Warn "First Mate's voice also needs Microsoft's free Visual C++ runtime. Install it from"
  Warn "  https://aka.ms/vc14/vc_redist.x64.exe  and start HOM3 again. Everything else works without it."
}

# --- 3. License file (optional; never required to run) ---
Step "3/4 License file (optional)"
if (Test-Path "data\license.json") { Ok "license file present" }
else {
  Write-Host "  If you received license-<you>.json, save it as: $(Get-Location)\data\license.json"
  Warn "no license file - HOM3 is fully functional regardless (updates need one)"
}

# --- 4. Desktop shortcut (SKIPPABLE) ---
Step "4/4 Desktop shortcut"
try {
  $target = Join-Path (Get-Location).Path "HOM3.cmd"
  $lnkPath = Join-Path ([Environment]::GetFolderPath("Desktop")) "HOM3.lnk"
  $ws = New-Object -ComObject WScript.Shell
  $old = ""
  if (Test-Path -LiteralPath $lnkPath) { $old = $ws.CreateShortcut($lnkPath).TargetPath }
  if ($old -and ($old -ne $target)) {
    Write-Host "  The HOM3 shortcut on your Desktop opens another copy: $old"
    $d = Read-Host "  Make it open this copy instead? [y/N]"
    $make = $d -match "^[yY]"
  } else {
    $d = Read-Host "  Put a HOM3 shortcut on your Desktop? [Y/n]"
    $make = $d -notmatch "^[nN]"
  }
  if ($make) {
    $lnk = $ws.CreateShortcut($lnkPath)
    $lnk.TargetPath = $target
    $lnk.WorkingDirectory = (Get-Location).Path
    $lnk.IconLocation = (Join-Path (Get-Location).Path "assets\HOM3.ico") + ",0"
    $lnk.Save()
    Ok "Desktop -> HOM3 (double-click to launch)"
  } else { Warn "no shortcut made - start HOM3 with HOM3.cmd in this folder" }
} catch { Warn "couldn't make the shortcut - start HOM3 with HOM3.cmd in this folder" }

Step "Install complete"
Write-Host "  Launch:     HOM3.cmd in this folder, or the Desktop shortcut if you made one"
Write-Host "  First boot: set your office PIN - that's your front door."
Write-Host "  AI models:  optional - Settings -> MODELS connects the ones you choose."
Write-Host "  Talk:       open FIRST MATE (bottom-left), hold SPACE."
Write-Host "  Docs:       START_HERE.txt and docs\INSTALL_WINDOWS.txt"
if (-not $FromLauncher) {
  $go = Read-Host "  Launch HOM3 now? [Y/n]"
  if ($go -notmatch "^[nN]") { powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\run.ps1" -Open }
}
exit 0
