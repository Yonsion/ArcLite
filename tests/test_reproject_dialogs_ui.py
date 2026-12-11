"""坐标系选择器、重投影配置弹窗及主窗口菜单/ToolRegistry 挂载 UI 冒烟测试。"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer

from arclite.core.crs_catalog import build_crs_info_from_epsg
from arclite.core.data_exporter import ExportScope
from arclite.core.models import (
    EngineCapabilities,
    FieldSpec,
    GeometryKind,
    LayerInfo,
    LogicalFieldType,
)
from arclite.ui.dialogs.crs_picker_dialog import CrsPickerDialog
from arclite.ui.dialogs.reproject_dialog import ReprojectDialog
from arclite.ui.main_window import MainWindow


def _pump_until(qapp, pred, timeout_ms: int = 4000) -> None:
    if pred():
        return
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: loop.quit() if pred() else None)
    timer.start()
    QTimer.singleShot(timeout_ms, loop.quit)
    loop.exec()
    timer.stop()
    assert pred(), "等待主窗口异步操作超时"


def _make_layer_info(has_crs: bool = True, geom_kind: GeometryKind = GeometryKind.POLYGON) -> LayerInfo:
    caps = EngineCapabilities(
        True, True, True, True, True, True, True, True, True, False, False, False, "OGRSQL"
    )
    crs = build_crs_info_from_epsg(4526) if has_crs else None
    return LayerInfo(
        "ds1",
        "Parcels",
        "宗地",
        "FD_Base",
        geom_kind,
        True,
        False,
        10,
        "OBJECTID",
        "Shape",
        (38500000.0, 3400000.0, 38500100.0, 34000100.0),
        crs,
        [FieldSpec("OBJECTID", LogicalFieldType.LONG, is_system=True, nullable=False)],
        {},
        caps,
    )


def test_crs_picker_search_wkt_and_custom_gk(qapp):
    c4490 = build_crs_info_from_epsg(4490)
    dlg = CrsPickerDialog(initial_crs=c4490)
    assert dlg.selected_crs() is not None and dlg.selected_crs().epsg == 4490

    dlg.search_edit.setText("4526")
    assert dlg.crs_tree.topLevelItemCount() >= 1

    # 自定义中央经线高斯投影生成
    dlg.gk_cm_spin.setValue(115.5)
    dlg._fill_3deg_zone_false_easting()
    assert dlg.gk_fe_spin.value() == 38500000.0
    dlg._on_generate_custom_gk()
    sel = dlg.selected_crs()
    assert sel is not None and sel.is_projected is True

    # WKT 导入解析
    dlg.custom_wkt_edit.setPlainText(c4490.wkt)
    dlg._on_parse_wkt_clicked()
    assert dlg.selected_crs() is not None and dlg.selected_crs().epsg == 4490


def test_reproject_dialog_layer_and_datasource_modes(qapp, tmp_path: Path):
    # 缺失源 CRS 时自动勾选手动覆盖
    missing_info = _make_layer_info(has_crs=False)
    dlg_missing = ReprojectDialog(
        mode="layer",
        source_path=str(tmp_path / "src.gdb"),
        layer_info=missing_info,
        has_filter=True,
        selected_count=2,
    )
    assert dlg_missing.chk_override_src.isChecked() is True
    assert dlg_missing.scope_combo.count() == 3

    # 正常图层试算与七参数开关
    normal_info = _make_layer_info(has_crs=True)
    dlg_layer = ReprojectDialog(
        mode="layer",
        source_path=str(tmp_path / "src.gdb"),
        layer_info=normal_info,
        has_filter=False,
        selected_count=0,
    )
    dlg_layer._apply_target_crs(build_crs_info_from_epsg(4490))
    assert "坐标试算预览" in dlg_layer.lbl_preview.text()
    assert "4490" in str(dlg_layer.output_path())
    assert dlg_layer.selected_scope() == ExportScope.ALL

    dlg_layer.grp_datum.setChecked(True)
    dlg_layer.sp_dx.setValue(10.0)
    assert dlg_layer.datum_params().is_active() is True

    # 整库模式（GDB / MDB / GPKG 三种多图层库格式）
    tbl_info = _make_layer_info(has_crs=False, geom_kind=GeometryKind.NONE)
    dlg_ds = ReprojectDialog(
        mode="datasource",
        source_path=str(tmp_path / "src.gdb"),
        layer_infos=[normal_info, tbl_info],
    )
    assert len(dlg_ds.selected_layers()) == 2
    assert dlg_ds.fmt_combo.count() == 3
    assert dlg_ds.target_format() == "gdb"


def test_reproject_dialog_supports_mdb_and_auto_selects_for_mdb_source(qapp, tmp_path: Path):
    """验证源为 .mdb 时单层与整库坐标系转化弹窗默认自动预选 .mdb 并展示引擎状态提示。"""
    normal_info = _make_layer_info(has_crs=True)
    tbl_info = _make_layer_info(has_crs=False, geom_kind=GeometryKind.NONE)

    dlg_layer = ReprojectDialog(
        mode="layer",
        source_path=str(tmp_path / "legacy.mdb"),
        layer_info=normal_info,
    )
    assert dlg_layer.target_format() == "mdb"
    assert str(dlg_layer.output_path()).lower().endswith(".mdb")
    assert "MDB 写入引擎" in dlg_layer.lbl_mdb_hint.text()

    dlg_ds = ReprojectDialog(
        mode="datasource",
        source_path=str(tmp_path / "legacy.mdb"),
        layer_infos=[normal_info, tbl_info],
    )
    assert dlg_ds.target_format() == "mdb"
    assert str(dlg_ds.output_path()).lower().endswith(".mdb")
    assert "MDB 写入引擎" in dlg_ds.lbl_mdb_hint.text()


def test_main_window_mounts_reproject_tool_and_menu(qapp, sample_gdb: Path):
    win = MainWindow()
    try:
        menu_titles = [act.text() for act in win.menuBar().actions()]
        assert any("工具" in t for t in menu_titles)
        assert any(s.tool_id == "reproject_layer" for s in win.tool_registry.list_tools())

        win.open_path(str(sample_gdb))
        _pump_until(qapp, lambda: win.catalog_tree.topLevelItemCount() == 1)
        ds_id = win.workspace_manager.find_by_path(str(sample_gdb))
        assert ds_id is not None

        # 空间图层应挂载“坐标系转化...”工具按钮
        win.open_layer_tab(ds_id, "Parcels")
        _pump_until(qapp, lambda: win.tab_widget.count() == 1)
        parcels_tab = win.tab_widget.widget(0)
        _pump_until(qapp, lambda: parcels_tab.attr_view.model.rowCount() == 3)
        assert "reproject_layer" in parcels_tab._tool_buttons

        # 纯属性表不应挂载“坐标系转化...”工具按钮
        win.open_layer_tab(ds_id, "AttrOnly")
        _pump_until(qapp, lambda: win.tab_widget.count() == 2)
        attr_tab = win.tab_widget.widget(1)
        _pump_until(qapp, lambda: attr_tab.attr_view.model.rowCount() == 2)
        assert "reproject_layer" not in attr_tab._tool_buttons
    finally:
        win.close()
