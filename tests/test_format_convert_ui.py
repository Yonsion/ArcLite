"""格式转换弹窗、导出弹窗扩展及主窗口/目录树入口整合 UI 测试。"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from arclite.ui.dialogs.export_dialog import ExportDialog
from arclite.ui.dialogs.format_convert_dialog import FormatConvertDialog
from arclite.ui.main_window import MainWindow
from arclite.utils.settings import AppSettings


def test_format_convert_dialog_mounted_and_disk_modes(qapp, sample_gdb: Path, tmp_path: Path):
    """验证 FormatConvertDialog 支持已挂载图层模式与磁盘免打开扫描模式，并联动目标格式选项。"""
    # 1. 已挂载模式（预选单图层 Parcels）
    dlg = FormatConvertDialog(
        mounted_source_path=str(sample_gdb),
        mounted_layers=["Parcels", "AttrOnly"],
        preselected_layers=["Parcels"],
        default_target_format="shp",
    )
    assert dlg.selected_mounted_layers() == ["Parcels"]
    assert dlg.build_options().target_format == "shp"
    assert dlg.shp_encoding_combo.isVisibleTo(dlg) or not dlg.shp_encoding_combo.isHidden()

    # 切换目标格式为 MDB，验证 MDB 引擎配置区可见
    idx_mdb = dlg.fmt_combo.findData("mdb")
    assert idx_mdb >= 0
    dlg.fmt_combo.setCurrentIndex(idx_mdb)
    opts = dlg.build_options()
    assert opts.target_format == "mdb"
    assert opts.mdb_engine_mode == "auto"

    # 2. 磁盘免打开模式：直接加载磁盘 sample_gdb
    dlg_disk = FormatConvertDialog(default_target_format="gdb")
    dlg_disk.add_disk_paths([sample_gdb])
    items = dlg_disk.selected_disk_items()
    assert {it.layer_name for it in items} == {"Parcels", "AttrOnly"}


def test_export_dialog_supports_shp_gdb_and_mdb_formats(qapp):
    """验证单图层导出弹窗新增 SHP、GDB、MDB 格式且自动联动路径后缀与编码控件。"""
    dlg = ExportDialog("Parcels", has_filter=True, selected_count=2)
    available = {dlg.fmt_combo.itemData(i) for i in range(dlg.fmt_combo.count())}
    assert {"xlsx", "csv", "geojson", "gpkg", "shp", "gdb", "mdb"}.issubset(available)

    dlg.fmt_combo.setCurrentIndex(dlg.fmt_combo.findData("shp"))
    assert dlg.selected_format() == "shp"
    assert str(dlg.output_path()).lower().endswith(".shp")
    assert dlg.shp_encoding() == "UTF-8"

    dlg.fmt_combo.setCurrentIndex(dlg.fmt_combo.findData("gdb"))
    assert str(dlg.output_path()).lower().endswith(".gdb")

    dlg.fmt_combo.setCurrentIndex(dlg.fmt_combo.findData("mdb"))
    assert str(dlg.output_path()).lower().endswith(".mdb")


def test_main_window_exposes_format_convert_menu_and_catalog_signals(qapp):
    """验证主窗口工具菜单、工具栏及目录树均挂载了统一格式转换入口。"""
    win = MainWindow(settings=AppSettings())
    try:
        assert hasattr(win, "act_format_convert")
        assert "格式转换" in win.act_format_convert.text()
        assert hasattr(win.catalog_tree, "convert_datasource_requested")
        assert hasattr(win.catalog_tree, "convert_layer_requested")
    finally:
        win.close()
