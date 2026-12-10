# ArcLite Packaging Guide

## 1. Create Isolated Conda Build Environment (OpenBLAS Slim Build)

也可直接使用 `conda env create -f packaging/environment.yml` 创建，或手动执行以下命令：

```powershell
conda create -n arclite_build --override-channels -c conda-forge python=3.11 "libblas=*=*openblas" "gdal>=3.8" "shapely>=2.0" "pyodbc>=5.0" pip -y
D:\miniconda3\envs\arclite_build\python.exe -m pip install "PySide6==6.8.3" "openpyxl>=3.1" "pyinstaller>=6.0" "pytest>=8.0"
```

> **Note:**
> - 指定 `"libblas=*=*openblas"` 可避免 `numpy` 拉入 500MB+ 的 Intel MKL DLL，大幅缩小单文件与目录版体积。
> - `packaging/pack_filters.py` 会自动对重复的 `gdal_dlls/`、未使用的 Qt6 模块（如 `QtQuick` / `QtQml` / `QtPdf` / `opengl32sw.dll`）及非中英文翻译文件进行裁剪，并在检测到 MKL 残留时发出构建提醒。
> - Never install Conda `qt6-main` into `arclite_build`; PySide6 ships its own Qt6 DLLs.

## 2. Build Single-File Portable EXE (`dist\ArcLite.exe`)

```powershell
# 推荐：轻量单文件便携版（约 92 MB；不含 79MB 微软驱动，缺驱动时自动引导下载或读取同级 redist\）
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -OneFile

# 可选：同时将 redist\accessdatabaseengine_X64.exe 内嵌进单个 exe（体积增加约 80MB）
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -OneFile -BundleRedist
```

构建完成后，脚本会自动执行 `dist\ArcLite.exe --self-check` 验证单文件内嵌的 GDAL、PROJ、Shapely、OpenPyXL 与 pyodbc 运行正常。

## 3. Build Portable Folder (`dist\ArcLite`)

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -SkipInstaller
```

## 4. Build Windows Installer (`release\ArcLite_Setup_v1.0.exe`)

1. Download Microsoft's free **Microsoft Access Database Engine 2016 Redistributable (64-bit)** (`accessdatabaseengine_X64.exe`) and place it in `redist\accessdatabaseengine_X64.exe`.
2. Install **Inno Setup 6** (`iscc` on PATH).
3. Run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
   ```
