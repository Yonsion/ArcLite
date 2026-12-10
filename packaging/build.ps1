param(
    [switch]$OneFile,
    [switch]$BundleRedist,
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $RepoRoot

$prevOneFile = $env:ARCLITE_ONEFILE
$prevBundleRedist = $env:ARCLITE_BUNDLE_REDIST

try {
    if ($OneFile) {
        $env:ARCLITE_ONEFILE = "1"
        $env:ARCLITE_BUNDLE_REDIST = if ($BundleRedist) { "1" } else { "0" }
        Write-Host "==> 正在使用 arclite_build 环境构建单文件便携版 (--onefile)..."
    } else {
        $env:ARCLITE_ONEFILE = "0"
        $env:ARCLITE_BUNDLE_REDIST = "0"
        Write-Host "==> 正在使用 arclite_build 环境构建目录便携版 (--onedir)..."
    }

    conda run -n arclite_build pyinstaller --clean -y packaging\ArcLite.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller 构建失败，退出码: $LASTEXITCODE"
    }

    if ($OneFile) {
        $ExePath = Join-Path $RepoRoot "dist\ArcLite.exe"
        if (-not (Test-Path $ExePath)) {
            throw "校验失败：未找到单文件产物 $ExePath"
        }

        $SizeMB = [math]::Round((Get-Item $ExePath).Length / 1MB, 1)
        Write-Host "==> 单文件便携版构建完成：$ExePath ($SizeMB MB)"

        # 执行内置 --self-check 验证单文件运行时 GDAL/PROJ/pyodbc/shapely 全部正常加载
        $SelfCheckOut = Join-Path $env:TEMP "arclite_onefile_selfcheck.txt"
        if (Test-Path $SelfCheckOut) {
            Remove-Item $SelfCheckOut -Force
        }
        Write-Host "==> 正在执行单文件运行时自检 (--self-check)..."
        $proc = Start-Process -FilePath $ExePath -ArgumentList "--self-check", $SelfCheckOut -Wait -PassThru
        if ($proc.ExitCode -ne 0 -or -not (Test-Path $SelfCheckOut)) {
            throw "单文件自检失败，退出码: $($proc.ExitCode)"
        }
        $scContent = Get-Content $SelfCheckOut -Raw
        Write-Host $scContent
        if ($scContent -notmatch "(?m)^OK\r?$") {
            throw "单文件自检输出异常：$scContent"
        }
        Write-Host "==> 单文件便携版自检通过！"
        return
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
            throw "校验失败：缺少预期产物 $p"
        }
    }

    $WebEngineDlls = Get-ChildItem -Path $InternalDir -Recurse -Filter "*Qt6WebEngine*" -ErrorAction SilentlyContinue
    if ($WebEngineDlls) {
        throw "校验失败：打包目录中仍包含被排除的 QtWebEngine DLL！"
    }

    Write-Host "==> 目录版 PyInstaller 产物校验通过：$DistDir"

    $RedistExe = Join-Path $RepoRoot "redist\accessdatabaseengine_X64.exe"
    if (Test-Path $RedistExe) {
        $TargetRedist = Join-Path $DistDir "redist"
        New-Item -ItemType Directory -Force -Path $TargetRedist | Out-Null
        Copy-Item -Path $RedistExe -Destination (Join-Path $TargetRedist "accessdatabaseengine_X64.exe") -Force
        Write-Host "==> 已复制 redist\accessdatabaseengine_X64.exe 至 $TargetRedist"
    }

    if (-not $SkipInstaller) {
        $iscc = Get-Command iscc -ErrorAction SilentlyContinue
        if ($null -eq $iscc) {
            Write-Warning "未在 PATH 中检测到 Inno Setup (iscc)，跳过安装包编译。"
        } else {
            & $iscc.Source "packaging\setup.iss"
            if ($LASTEXITCODE -ne 0) {
                throw "Inno Setup 编译失败，退出码: $LASTEXITCODE"
            }
            Write-Host "==> Windows 安装包编译完成：release\ArcLite_Setup_v1.1.exe"
        }
    }
} finally {
    $env:ARCLITE_ONEFILE = $prevOneFile
    $env:ARCLITE_BUNDLE_REDIST = $prevBundleRedist
}
