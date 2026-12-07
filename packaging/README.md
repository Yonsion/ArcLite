# ArcLite Packaging Guide

## 1. Create Isolated Conda Build Environment

```powershell
conda create -n arclite_build --override-channels -c conda-forge python=3.11 "gdal>=3.8" "shapely>=2.0" "pyodbc>=5.0" pip -y
D:\miniconda3\envs\arclite_build\python.exe -m pip install "PySide6>=6.6,<6.10" "openpyxl>=3.1" "pyinstaller>=6.0" "pytest>=8.0"
```

> **Note:** Never install Conda `qt6-main` into `arclite_build`; PySide6 ships its own Qt6 DLLs.

## 2. Build Portable Folder (`dist\ArcLite`)

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -SkipInstaller
```

## 3. Build Windows Installer (`release\ArcLite_Setup_v1.0.exe`)

1. Download Microsoft's free **Microsoft Access Database Engine 2016 Redistributable (64-bit)** (`accessdatabaseengine_X64.exe`) and place it in `redist\accessdatabaseengine_X64.exe`.
2. Install **Inno Setup 6** (`iscc` on PATH).
3. Run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
   ```
