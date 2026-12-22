# Checks First Mate's voice files (in firstmate\models) against their SHA-256,
# or copies them from another HOM3 folder and then checks them. It downloads
# nothing: HOM3's installer and first page do that. Run it from the HOM3 folder:
#   .\firstmate\scripts\download_audio_models.ps1 -VerifyOnly
#   .\firstmate\scripts\download_audio_models.ps1 -FromInstall "C:\path\to\firstmate\models"
#
[CmdletBinding()]
param(
    [string]$ModelsDir = "$PSScriptRoot\..\models",
    [string]$FromInstall = "",
    [switch]$VerifyOnly
)
$ErrorActionPreference = "Stop"

# The exact files HOM3 is tested with.
$Manifest = @(
    @{ Rel = "whisper\whisper-cli.exe"; Sha256 = "d4c598cf97de103f888d1a53b8abddc85bf27ab752f785ca69318cedc8a2cf64"; AltRel = "whisper\main.exe"; AltSha256 = "4833684778081ec8c9f47975f71eb31c1d3724410751a6dc850d6787f3a23b3d" },
    @{ Rel = "whisper\ggml-base.en.bin"; Sha256 = "a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002" },
    @{ Rel = "piper\piper.exe"; Sha256 = "96f3da3811151580073e40bb4dd20eb0fb8115f5f5f76e2fb54282b3edfa5c1f" },
    @{ Rel = "piper\voices\en_US-amy-medium.onnx"; Sha256 = "b3a6e47b57b8c7fbe6a0ce2518161a50f59a9cdd8a50835c02cb02bdd6206c18" },
    @{ Rel = "piper\voices\en_US-amy-medium.onnx.json"; Sha256 = "95a23eb4d42909d38df73bb9ac7f45f597dbfcde2d1bf9526fdeaf5466977d77" }
)

function Test-Asset($base, $entry) {
    $p = Join-Path $base $entry.Rel
    if ((Test-Path $p) -and $entry.Sha256) {
        $h = (Get-FileHash -Algorithm SHA256 -Path $p).Hash.ToLower()
        if ($h -eq $entry.Sha256) { return @{ Ok = $true; Path = $p } }
        return @{ Ok = $false; Path = $p; Why = "hash mismatch" }
    }
    if ($entry.AltRel) {
        $p2 = Join-Path $base $entry.AltRel
        if ((Test-Path $p2) -and $entry.AltSha256) {
            $h = (Get-FileHash -Algorithm SHA256 -Path $p2).Hash.ToLower()
            if ($h -eq $entry.AltSha256) { return @{ Ok = $true; Path = $p2 } }
            return @{ Ok = $false; Path = $p2; Why = "hash mismatch" }
        }
    }
    if ($entry.Sha256 -eq "") {
        # No SHA-256 set for this file: only checks that it is there, and says so.
        if (Test-Path $p) { return @{ Ok = $true; Path = $p; Why = "presence-only (no pinned hash committed)" } }
    }
    return @{ Ok = $false; Path = $p; Why = "missing" }
}

$ModelsDir = [System.IO.Path]::GetFullPath($ModelsDir)
Write-Host ""; Write-Host "First Mate audio assets — target: $ModelsDir"; Write-Host ""

if ($FromInstall -ne "") {
    $src = [System.IO.Path]::GetFullPath($FromInstall)
    if (-not (Test-Path $src)) { throw "source not found: $src" }
    Write-Host "Copying from existing install: $src"
    New-Item -ItemType Directory -Force -Path $ModelsDir | Out-Null
    Copy-Item (Join-Path $src "*") $ModelsDir -Recurse -Force
}

$bad = 0
foreach ($entry in $Manifest) {
    $r = Test-Asset $ModelsDir $entry
    if ($r.Ok) {
        $note = if ($r.Why) { " [$($r.Why)]" } else { " [sha256 OK]" }
        Write-Host ("  OK   " + $r.Path + $note) -ForegroundColor Green
    } else {
        Write-Host ("  FAIL " + $r.Path + " — " + $r.Why) -ForegroundColor Red
        $bad++
    }
}
Write-Host ""
if ($bad -gt 0) {
    Write-Host "$bad asset(s) missing or failed verification." -ForegroundColor Red
    Write-Host "Fix: copy from any prior install (-FromInstall <dir>) or fetch the"
    Write-Host "exact builds from a source you trust and drop them at the paths above."
    Write-Host "The pinned hashes verify ANY source — no vendor lock, ever."
    exit 2
}
Write-Host "All audio assets present and verified. Ready to launch." -ForegroundColor Green
exit 0
