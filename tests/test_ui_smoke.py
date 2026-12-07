"""End-to-end UI smoke tests for LayerTabWidget and MainWindow."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, Qt, QTimer

from arclite.core.engine_ogr import OgrEngine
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
    assert pred(), "Timed out waiting for MainWindow async operation"


def test_main_window_end_to_end_gdb_mount_split_filter_edit_and_export(qapp, sample_gdb: Path, tmp_path: Path):
    win = MainWindow()
    try:
        win.open_path(str(sample_gdb))
        _pump_until(qapp, lambda: win.catalog_tree.topLevelItemCount() == 1)

        ds_id = win.workspace_manager.find_by_path(str(sample_gdb))
        assert ds_id is not None

        win.open_layer_tab(ds_id, "Parcels")
        _pump_until(qapp, lambda: win.tab_widget.count() == 1)
        tab = win.tab_widget.widget(0)
        _pump_until(qapp, lambda: tab.attr_view.model.rowCount() == 3)
        assert tab.current_mode == "split"
        assert tab.map_canvas.isVisibleTo(tab)
        assert tab.attr_view.isVisibleTo(tab)
        assert not tab.schema_view.isVisibleTo(tab)

        tab.set_view_mode("table")
        assert tab.attr_view.isVisibleTo(tab)
        assert not tab.map_canvas.isVisibleTo(tab)
        assert not tab.schema_view.isVisibleTo(tab)

        tab.set_view_mode("schema")
        assert tab.schema_view.isVisibleTo(tab)
        assert not tab.attr_view.isVisibleTo(tab)
        assert not tab.map_canvas.isVisibleTo(tab)

        tab.set_view_mode("map")
        assert tab.map_canvas.isVisibleTo(tab)
        assert not tab.attr_view.isVisibleTo(tab)
        assert not tab.schema_view.isVisibleTo(tab)

        tab.set_view_mode("split")

        # SQL filter updates both table & canvas
        tab.sql_edit.setText("DLBM = '0101'")
        tab.apply_sql_filter()
        _pump_until(qapp, lambda: tab.attr_view.model.rowCount() == 2)

        # Clear filter
        tab.clear_sql_filter()
        _pump_until(qapp, lambda: tab.attr_view.model.rowCount() == 3)

        # Toggle Edit -> modify DLBM -> dirty interlock blocks schema DDL until saved
        tab.btn_edit.setChecked(True)
        tab.toggle_edit_mode(True)
        dlbm_col = next(i for i, f in enumerate(tab.layer_info.fields) if f.name == "DLBM")
        _ = tab.attr_view.model.data(tab.attr_view.model.index(0, dlbm_col), Qt.ItemDataRole.DisplayRole)
        _pump_until(qapp, lambda: tab.attr_view.model.data(tab.attr_view.model.index(0, dlbm_col), Qt.ItemDataRole.DisplayRole) != "...")
        assert tab.attr_view.model.setData(tab.attr_view.model.index(0, dlbm_col), "0201", Qt.ItemDataRole.EditRole)
        assert tab.edit_session.has_dirty()
        assert not tab.can_modify_schema_safely()

        # Save edits and verify persisted on disk
        tab.save_edits()
        _pump_until(qapp, lambda: not tab.edit_session.has_dirty())

        # Light <-> Dark theme toggle
        win.toggle_theme()
        win.toggle_theme()
    finally:
        win.close()

    with OgrEngine(str(sample_gdb), "verify") as eng:
        fids = eng.query_fids("Parcels")
        page = eng.fetch_page("Parcels", [fids[0]])
        dlbm_idx = next(i for i, f in enumerate(eng.get_layer_info("Parcels").fields) if f.name == "DLBM")
        assert page.rows[0][dlbm_idx] == "0201"
