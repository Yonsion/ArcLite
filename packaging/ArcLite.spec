# -*- mode: python ; coding: utf-8 -*-
"""ArcLite PyInstaller 打包配置文件，支持目录版（--onedir）与单文件便携版（--onefile）。"""

import glob
import importlib.util
import os

root_dir = os.path.abspath(os.path.join(SPECPATH, ".."))

conda_prefix = os.environ.get("CONDA_PREFIX")
if not conda_prefix:
    raise RuntimeError("请先激活 arclite_build Conda 环境后再执行 PyInstaller 打包。")

# 加载同目录下的打包瘦身过滤模块，避免与第三方 packaging 包名冲突
_filter_path = os.path.join(SPECPATH, "pack_filters.py")
_filter_spec = importlib.util.spec_from_file_location("arclite_pack_filters", _filter_path)
if _filter_spec is None or _filter_spec.loader is None:
    raise RuntimeError(f"无法加载打包过滤模块: {_filter_path}")
_pack_filters = importlib.util.module_from_spec(_filter_spec)
_filter_spec.loader.exec_module(_pack_filters)

is_onefile = os.environ.get("ARCLITE_ONEFILE", "0").strip() == "1"
bundle_redist = os.environ.get("ARCLITE_BUNDLE_REDIST", "0").strip() == "1"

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

# 单文件模式下按需内嵌 64 位 Access 驱动（默认不内嵌，避免增加约 80MB 体积与解压耗时）
if is_onefile and bundle_redist:
    _redist_exe = os.path.join(root_dir, "redist", "accessdatabaseengine_X64.exe")
    if os.path.isfile(_redist_exe):
        gis_datas.append((_redist_exe, "redist"))
    else:
        print(f"[警告] 已启用 ARCLITE_BUNDLE_REDIST=1，但未找到驱动文件: {_redist_exe}")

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
        "PySide6.Qt3DRender",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.QtQuick",
        "PySide6.QtQuickWidgets",
        "PySide6.QtQml",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.QtCharts",
        "PySide6.QtGraphs",
        "PySide6.QtDesigner",
        "PySide6.QtVirtualKeyboard",
        "PySide6.QtBluetooth",
        "PySide6.QtSensors",
        "PySide6.QtWebSockets",
        "PySide6.QtSql",
        "PySide6.QtHelp",
        "PySide6.QtTest",
        "tkinter",
        "matplotlib",
    ],
    noarchive=False,
)

# 执行重复 DLL 去重、剔除冗余 Qt/软件渲染组件以及非中英文翻译文件
a.binaries = _pack_filters.filter_binaries(a.binaries)
a.datas = _pack_filters.filter_datas(a.datas)

# 检测是否仍混入 500MB+ 的 Intel MKL 动态库并提示使用 OpenBLAS 重建构建环境
_mkl_hits = _pack_filters.detect_mkl_binaries(a.binaries)
if _mkl_hits:
    print(
        f"[警告] 检测到 {len(_mkl_hits)} 个 Intel MKL 动态库（如 {_mkl_hits[0]}），"
        "将显著增大安装包体积并拖慢单文件启动速度。"
        "建议在 arclite_build 环境中安装 'libblas=*=*openblas' 替代 MKL。"
    )

pyz = PYZ(a.pure)

if is_onefile:
    # 单文件便携模式：所有二进制与数据统一打入单个 ArcLite.exe
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.zipfiles,
        a.datas,
        [],
        name="ArcLite",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        icon=os.path.join(root_dir, "assets", "app.ico"),
    )
else:
    # 目录模式：配合 Inno Setup 安装包或目录版分发使用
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
