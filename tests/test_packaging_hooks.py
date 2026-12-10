"""Tests for frozen GIS runtime hook isolating GDAL/PROJ from polluted host env."""

from __future__ import annotations

import os
from pathlib import Path

from rthook_gis import configure_frozen_gis_env


def test_rthook_overrides_polluted_host_proj_and_gdal_env(tmp_path: Path, monkeypatch):
    for sub in ("gdal_dlls", "proj_data", "gdal_data", "gdal_plugins"):
        (tmp_path / sub).mkdir()
    monkeypatch.setenv("PROJ_LIB", r"C:\FakeOldArcGIS\proj")
    monkeypatch.setenv("PROJ_DATA", r"C:\FakeOldPostGIS\proj")
    monkeypatch.setenv("PROJ_NETWORK", "ON")
    monkeypatch.setenv("GDAL_DATA", os.environ.get("GDAL_DATA", ""))
    monkeypatch.setenv("GDAL_DRIVER_PATH", os.environ.get("GDAL_DRIVER_PATH", ""))
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))

    applied = configure_frozen_gis_env(str(tmp_path))
    assert os.environ["PROJ_DATA"] == str(tmp_path / "proj_data")
    assert os.environ["PROJ_LIB"] == str(tmp_path / "proj_data")
    assert os.environ["GDAL_DATA"] == str(tmp_path / "gdal_data")
    assert os.environ["GDAL_DRIVER_PATH"] == str(tmp_path / "gdal_plugins")
    assert os.environ["PROJ_NETWORK"] == "OFF"
    assert applied["PROJ_DATA"] == str(tmp_path / "proj_data")


def test_find_redist_installer_checks_exe_dir_then_meipass(tmp_path: Path, monkeypatch):
    """验证单文件/目录冻结模式下 find_redist_installer 的查找优先级。

    用法：
        模拟 frozen 运行环境，分别验证仅存在 _MEIPASS/redist 时可回退找到驱动，
        以及 exe 同级目录存在 redist 时优先返回同级目录驱动。

    参数：
        tmp_path (Path): pytest 临时目录。
        monkeypatch: pytest monkeypatch 夹具。

    返回：
        None
    """
    import sys

    from arclite.utils import odbc_checker

    exe_dir = tmp_path / "portable"
    meipass_dir = tmp_path / "_mei"
    exe_dir.mkdir()
    meipass_dir.mkdir()

    fake_exe = exe_dir / "ArcLite.exe"
    fake_exe.write_bytes(b"exe")
    mei_redist = meipass_dir / "redist" / "accessdatabaseengine_X64.exe"
    mei_redist.parent.mkdir(parents=True)
    mei_redist.write_bytes(b"mei")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass_dir), raising=False)

    # 1. exe 同级无 redist 时，回退到 _MEIPASS/redist（支持内嵌单文件）
    assert odbc_checker.find_redist_installer() == mei_redist

    # 2. exe 同级存在 redist 时，优先使用 exe 同级目录中的驱动
    exe_redist = exe_dir / "redist" / "accessdatabaseengine_X64.exe"
    exe_redist.parent.mkdir(parents=True)
    exe_redist.write_bytes(b"exe_dir")
    assert odbc_checker.find_redist_installer() == exe_redist


def test_pack_filters_prune_bloat_and_detect_mkl():
    """验证单文件打包瘦身过滤器能剔除冗余 Qt 组件并保留核心 GIS/Qt 依赖，同时检测 MKL 残留。

    用法：
        构造模拟 PyInstaller binaries 与 datas 列表，校验过滤结果与 MKL 告警检测。

    参数：
        无。

    返回：
        None
    """
    import importlib.util

    filter_path = Path(__file__).resolve().parents[1] / "packaging" / "pack_filters.py"
    spec = importlib.util.spec_from_file_location("arclite_pack_filters", filter_path)
    assert spec is not None and spec.loader is not None
    pack_filters = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pack_filters)

    detect_mkl_binaries = pack_filters.detect_mkl_binaries
    filter_binaries = pack_filters.filter_binaries
    filter_datas = pack_filters.filter_datas

    sample_binaries = [
        ("gdal.dll", "C:/env/gdal.dll", "BINARY"),
        ("gdal_dlls/gdal.dll", "C:/env/gdal.dll", "BINARY"),
        ("gdal_dlls/proj_9.dll", "C:/env/proj_9.dll", "BINARY"),
        ("PySide6/Qt6Core.dll", "C:/env/Qt6Core.dll", "BINARY"),
        ("PySide6/Qt6Gui.dll", "C:/env/Qt6Gui.dll", "BINARY"),
        ("PySide6/Qt6Widgets.dll", "C:/env/Qt6Widgets.dll", "BINARY"),
        ("PySide6/Qt6Svg.dll", "C:/env/Qt6Svg.dll", "BINARY"),
        ("PySide6/opengl32sw.dll", "C:/env/opengl32sw.dll", "BINARY"),
        ("PySide6/Qt6Quick.dll", "C:/env/Qt6Quick.dll", "BINARY"),
        ("PySide6/Qt6Qml.dll", "C:/env/Qt6Qml.dll", "BINARY"),
        ("PySide6/Qt6Pdf.dll", "C:/env/Qt6Pdf.dll", "BINARY"),
        ("PySide6/plugins/imageformats/qpdf.dll", "C:/env/qpdf.dll", "BINARY"),
        ("PySide6/plugins/platforms/qwindows.dll", "C:/env/qwindows.dll", "BINARY"),
        ("mkl_core.3.dll", "C:/env/mkl_core.3.dll", "BINARY"),
    ]
    kept = filter_binaries(sample_binaries)
    kept_dests = {entry[0].replace("\\", "/") for entry in kept}

    # 必须保留的核心 DLL（含去重后的根目录 gdal.dll，去掉 gdal_dlls 下重复的 gdal.dll）
    assert "gdal.dll" in kept_dests
    assert "gdal_dlls/gdal.dll" not in kept_dests
    assert "gdal_dlls/proj_9.dll" in kept_dests
    assert "PySide6/Qt6Core.dll" in kept_dests
    assert "PySide6/Qt6Svg.dll" in kept_dests
    assert "PySide6/plugins/platforms/qwindows.dll" in kept_dests

    # 必须剔除的冗余 Qt/OpenGL 软件渲染组件
    assert "PySide6/opengl32sw.dll" not in kept_dests
    assert "PySide6/Qt6Quick.dll" not in kept_dests
    assert "PySide6/Qt6Qml.dll" not in kept_dests
    assert "PySide6/Qt6Pdf.dll" not in kept_dests
    assert "PySide6/plugins/imageformats/qpdf.dll" not in kept_dests

    # 不暴力删除正在被链接的 MKL（防止运行时崩溃），但必须能准确检出用于构建期警告
    mkl_found = detect_mkl_binaries(kept)
    assert mkl_found == ["mkl_core.3.dll"]

    sample_datas = [
        ("PySide6/translations/qtbase_zh_CN.qm", "C:/env/qtbase_zh_CN.qm", "DATA"),
        ("PySide6/translations/qtbase_en.qm", "C:/env/qtbase_en.qm", "DATA"),
        ("PySide6/translations/qtbase_fr.qm", "C:/env/qtbase_fr.qm", "DATA"),
        ("PySide6/translations/qtbase_ja.qm", "C:/env/qtbase_ja.qm", "DATA"),
        ("proj_data/proj.db", "C:/env/proj.db", "DATA"),
    ]
    kept_datas = filter_datas(sample_datas)
    kept_data_dests = {entry[0].replace("\\", "/") for entry in kept_datas}
    assert "PySide6/translations/qtbase_zh_CN.qm" in kept_data_dests
    assert "PySide6/translations/qtbase_en.qm" in kept_data_dests
    assert "proj_data/proj.db" in kept_data_dests
    assert "PySide6/translations/qtbase_fr.qm" not in kept_data_dests
    assert "PySide6/translations/qtbase_ja.qm" not in kept_data_dests

