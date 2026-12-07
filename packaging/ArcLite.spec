# -*- mode: python ; coding: utf-8 -*-
import glob
import os

root_dir = os.path.abspath(os.path.join(SPECPATH, ".."))

conda_prefix = os.environ.get("CONDA_PREFIX")
if not conda_prefix:
    raise RuntimeError("Please activate the arclite_build Conda environment before running PyInstaller.")

lib_bin = os.path.join(conda_prefix, "Library", "bin")
share_proj = os.path.join(conda_prefix, "Library", "share", "proj")
share_gdal = os.path.join(conda_prefix, "Library", "share", "gdal")
gdal_plugins = os.path.join(conda_prefix, "Library", "lib", "gdalplugins")

gdal_binaries = [(dll, "gdal_dlls") for dll in glob.glob(os.path.join(lib_bin, "*.dll"))]

gis_datas = [
    (share_proj, "proj_data"),
    (share_gdal, "gdal_data"),
    (os.path.join(root_dir, "assets"), "assets"),
]
if os.path.isdir(gdal_plugins):
    gis_datas.append((gdal_plugins, "gdal_plugins"))

a = Analysis(
    [os.path.join(root_dir, "main.py")],
    pathex=[root_dir],
    binaries=gdal_binaries,
    datas=gis_datas,
    hiddenimports=[
        "osgeo",
        "osgeo.gdal",
        "osgeo.ogr",
        "osgeo.osr",
        "pyodbc",
        "shapely",
        "openpyxl",
        "rthook_gis",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[os.path.join(root_dir, "rthook_gis.py")],
    excludes=[
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.Qt3DCore",
        "PySide6.QtMultimedia",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        "tkinter",
        "matplotlib",
    ],
    noarchive=False,
)

# Deduplicate DLLs already auto-collected into _internal root by PyInstaller
_root_dlls = {
    os.path.basename(dest).lower()
    for dest, _src, _kind in a.binaries
    if os.path.dirname(dest) == ""
}
a.binaries = [
    entry
    for entry in a.binaries
    if not (
        os.path.dirname(entry[0]).replace("\\", "/") == "gdal_dlls"
        and os.path.basename(entry[0]).lower() in _root_dlls
    )
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ArcLite",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=os.path.join(root_dir, "assets", "app.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ArcLite",
)
