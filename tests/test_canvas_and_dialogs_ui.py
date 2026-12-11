"""Tests for SchemaEditorView, VectorCanvasWidget, and dialogs."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from shapely.geometry import Polygon

from arclite.core.models import (
    EngineCapabilities,
    FieldSpec,
    GeometryKind,
    LayerInfo,
    LogicalFieldType,
)
from arclite.render.spatial_index import SpatialIndex
from arclite.ui.dialogs.field_dialog import FieldDialog
from arclite.ui.map_canvas import VectorCanvasWidget
from arclite.ui.schema_editor_view import SchemaEditorView


def _mdb_layer_info() -> LayerInfo:
    caps = EngineCapabilities(
        True, True, True, True, True, False, True, True, False, False, True, False, "Access SQL"
    )
    return LayerInfo(
        "ds_mdb",
        "Parcels",
        "宗地",
        "FD",
        GeometryKind.POLYGON,
        False,
        False,
        10,
        "OBJECTID",
        "Shape",
        (0, 0, 100, 100),
        None,
        [
            FieldSpec("OBJECTID", LogicalFieldType.LONG, is_system=True, nullable=False),
            FieldSpec("DLBM", LogicalFieldType.TEXT, width=20, is_system=False),
        ],
        {},
        caps,
    )


def test_schema_editor_locks_system_fields_and_respects_mdb_capabilities(qapp):
    info = _mdb_layer_info()
    view = SchemaEditorView(info)
    assert not view.btn_alter.isEnabled()
    assert view.upgrade_banner.isVisibleTo(view) or not view.upgrade_banner.isHidden()
    chk_sys = view.table.item(0, 0)
    assert not (chk_sys.flags() & Qt.ItemFlag.ItemIsUserCheckable)

    # Row-selection fallback when checkbox is not ticked
    emitted: list[list[str]] = []
    view.delete_fields_requested.connect(lambda names: emitted.append(names))
    view.table.selectRow(1)
    view._on_delete()
    assert emitted == [["DLBM"]]


def test_field_dialog_disables_alias_for_mdb_and_blocks_invalid_names(qapp):
    info = _mdb_layer_info()
    dlg = FieldDialog(info.capabilities, {f.name for f in info.fields}, existing_fields_order=[f.name for f in info.fields])
    assert not dlg.alias_edit.isEnabled()
    assert not dlg.insert_combo.isEnabled()
    assert dlg.insert_after() is None
    dlg.name_edit.setText("123BAD")
    assert not dlg.ok_btn.isEnabled()
    dlg.name_edit.setText("BZ")
    assert dlg.ok_btn.isEnabled()
    spec = dlg.build_field_spec()
    assert spec.name == "BZ"

    gdb_caps = EngineCapabilities(
        True, True, True, True, True, True, True, True, True, False, False, False, "OGRSQL", reorder_fields=True
    )
    gdb_dlg = FieldDialog(gdb_caps, {"OBJECTID", "DLBM"}, existing_fields_order=["OBJECTID", "DLBM"])
    assert gdb_dlg.insert_combo.isEnabled()
    gdb_dlg.insert_combo.setCurrentIndex(1)
    assert gdb_dlg.insert_after() == "OBJECTID"


def test_field_dialog_disables_alias_for_shp_and_allows_reserved_name_alter(qapp):
    """验证 SHP/GeoJSON 禁用别名输入，且修改已有 SQL 保留字字段别名时允许提交。"""
    shp_caps = EngineCapabilities(
        False, False, False, False, True, True, True, True, True, False, False, False, "OGRSQL",
        max_field_name_bytes=10, max_text_width=254, reorder_fields=True,
    )
    shp_spec = FieldSpec("NAME", LogicalFieldType.TEXT, alias="", width=50)
    shp_dlg = FieldDialog(shp_caps, {"FID", "NAME"}, initial_spec=shp_spec)
    assert not shp_dlg.alias_edit.isEnabled()
    assert "不支持" in shp_dlg.alias_edit.toolTip()

    gdb_caps = EngineCapabilities(
        True, True, True, True, True, True, True, True, True, False, False, False, "OGRSQL", reorder_fields=True
    )
    reserved_spec = FieldSpec("DATE", LogicalFieldType.TEXT, alias="", width=20)
    gdb_dlg = FieldDialog(gdb_caps, {"OBJECTID", "DATE"}, initial_spec=reserved_spec)
    assert gdb_dlg.alias_edit.isEnabled()
    gdb_dlg.alias_edit.setText("调查日期")
    assert gdb_dlg.ok_btn.isEnabled()
    assert gdb_dlg.build_field_spec().alias == "调查日期"


def test_schema_editor_double_click_requests_alter_for_non_system_field(qapp):
    """验证表结构视图双击非系统字段行时能直接触发修改字段信号。"""
    gdb_caps = EngineCapabilities(
        True, True, True, True, True, True, True, True, True, False, False, False, "OGRSQL", reorder_fields=True
    )
    info = LayerInfo(
        "ds_gdb", "Parcels", "宗地", "FD", GeometryKind.POLYGON, False, False, 3,
        "OBJECTID", "Shape", (0, 0, 10, 10), None,
        [
            FieldSpec("OBJECTID", LogicalFieldType.LONG, is_system=True, nullable=False),
            FieldSpec("DLBM", LogicalFieldType.TEXT, alias="地类编码", width=20, is_system=False),
        ],
        {}, gdb_caps,
    )
    view = SchemaEditorView(info)
    emitted: list[FieldSpec] = []
    view.alter_field_requested.connect(lambda spec: emitted.append(spec))
    # 双击系统字段不触发修改
    view.table.cellDoubleClicked.emit(0, 2)
    assert emitted == []
    # 双击普通字段（别名列）触发修改
    view.table.cellDoubleClicked.emit(1, 2)
    assert len(emitted) == 1 and emitted[0].name == "DLBM"


def test_vector_canvas_zoom_select_and_pulse_signals(qapp):
    canvas = VectorCanvasWidget()
    canvas.resize(400, 400)
    idx = SpatialIndex()
    p1 = Polygon([(0, 0), (40, 0), (40, 40), (0, 40)])
    p2 = Polygon([(60, 60), (100, 60), (100, 100), (60, 100)])
    idx.add_batch([(1, p1.wkb), (2, p2.wkb)])
    canvas.set_spatial_index(idx)
    canvas.zoom_to_full()

    emitted: list[set[int]] = []
    canvas.selection_changed.connect(lambda s: emitted.append(set(s)))
    canvas.set_tool_mode("select")
    sx, sy = canvas.viewport.world_to_screen(20, 20)
    ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(sx, sy),
        QPointF(sx, sy),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    canvas.canvas_view.mousePressEvent(ev)
    assert emitted and emitted[-1] == {1}
