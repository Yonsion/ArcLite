param(
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $RepoRoot

Write-Host "==> Building ArcLite (--onedir) using arclite_build Conda environment..."
conda run -n arclite_build pyinstaller --clean -y packaging\ArcLite.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed with exit code $LASTEXITCODE"
}

$DistDir = Join-Path $RepoRoot "dist\ArcLite"
$InternalDir = Join-Path $DistDir "_internal"

$RequiredPaths = @(
    (Join-Path $DistDir "ArcLite.exe"),
    (Join-Path $InternalDir "gdal_dlls"),
    (Join-Path $InternalDir "proj_data\proj.db"),
    (Join-Path $InternalDir "gdal_data")
)

foreach ($p in $RequiredPaths) {
    if (-not (Test-Path $p)) {
        throw "Verification failed: missing expected bundle artifact $p"
    }
}

$WebEngineDlls = Get-ChildItem -Path $InternalDir -Recurse -Filter "*Qt6WebEngine*" -ErrorAction SilentlyContinue
if ($WebEngineDlls) {
    throw "Verification failed: found excluded QtWebEngine DLLs in bundle!"
}

Write-Host "==> PyInstaller bundle verified cleanly at $DistDir"

$RedistExe = Join-Path $RepoRoot "redist\accessdatabaseengine_X64.exe"
if (Test-Path $RedistExe) {
    $TargetRedist = Join-Path $DistDir "redist"
    New-Item -ItemType Directory -Force -Path $TargetRedist | Out-Null
    Copy-Item -Path $RedistExe -Destination (Join-Path $TargetRedist "accessdatabaseengine_X64.exe") -Force
    Write-Host "==> Copied redist\accessdatabaseengine_X64.exe into $TargetRedist"
}

if (-not $SkipInstaller) {
    $iscc = Get-Command iscc -ErrorAction SilentlyContinue
    if ($null -eq $iscc) {
        Write-Warning "Inno Setup (iscc) not found in PATH. Skipping installer compilation."
    } else {
        & $iscc.Source "packaging\setup.iss"
        if ($LASTEXITCODE -ne 0) {
            throw "Inno Setup compilation failed with exit code $LASTEXITCODE"
        }
        Write-Host "==> Installer compiled into release\ArcLite_Setup_v1.0.exe"
    }
}
