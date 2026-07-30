# fetch_ephemeris.ps1 — one-time download of the JPL DE440s ephemeris
# for offline celestial computation (home2a Build 1).
#
# Downloads de440s.bsp (~32MB) into app/ephemeris/. After this, the sky is
# computed fully offline — no network. Idempotent: skips if already present
# and the size looks right.

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$ephemDir = Join-Path $repoRoot "app\ephemeris"
$dest = Join-Path $ephemDir "de440s.bsp"

if (-not (Test-Path $ephemDir)) {
    New-Item -ItemType Directory -Path $ephemDir | Out-Null
}

if (Test-Path $dest) {
    $size = (Get-Item $dest).Length
    if ($size -gt 30000000) {
        Write-Host "DE440s already present ($([math]::Round($size/1MB,1)) MB). Nothing to do." -ForegroundColor Green
        exit 0
    } else {
        Write-Host "Existing de440s.bsp looks incomplete; re-downloading..." -ForegroundColor Yellow
        Remove-Item $dest
    }
}

# JPL / NAIF authoritative source for DE440s.
$url = "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de440s.bsp"
Write-Host "Downloading DE440s ephemeris from JPL (~32MB)..." -ForegroundColor Cyan
Write-Host "  $url"
try {
    Invoke-WebRequest -Uri $url -OutFile $dest
} catch {
    Write-Host "Download failed: $_" -ForegroundColor Red
    Write-Host "You can also obtain de440s.bsp via Skyfield's loader and place it at:" -ForegroundColor Yellow
    Write-Host "  $dest"
    exit 1
}

$size = (Get-Item $dest).Length
$sha = (Get-FileHash $dest -Algorithm SHA256).Hash.ToLower()
Write-Host "Done. $([math]::Round($size/1MB,1)) MB" -ForegroundColor Green
Write-Host "SHA-256: $sha"
Write-Host "The celestial clock will compute offline from this file."

# home2e/2f (Overwatch audit #1 + corpus-survives-installs): generate the
# FROZEN corpus now that the ephemeris is present. home2f writes it to
# data/celestial_corpus_v1.json -- the data/ dir is never overwritten by an
# install (excluded from ship zips), so the oracle SURVIVES installs with no
# copy ritual.
$corpus = Join-Path $repoRoot "data\celestial_corpus_v1.json"
if (-not (Test-Path $corpus)) {
    Write-Host ""
    Write-Host "Generating the frozen celestial corpus (determinism oracle)..." -ForegroundColor Cyan
    try {
        python (Join-Path $repoRoot "scripts\gen_celestial_corpus.py")
        Write-Host "Frozen corpus written to data\celestial_corpus_v1.json" -ForegroundColor Green
        Write-Host "It lives in data\ so it survives future installs automatically." -ForegroundColor Green
    } catch {
        Write-Host "Corpus generation failed: $_" -ForegroundColor Yellow
        Write-Host "Run manually: python scripts\gen_celestial_corpus.py" -ForegroundColor Yellow
    }
} else {
    Write-Host "Frozen corpus already present (data\celestial_corpus_v1.json)." -ForegroundColor Green
}
