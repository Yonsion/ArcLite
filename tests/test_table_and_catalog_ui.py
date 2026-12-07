"""Tests for Light/Dark QSS theme, CatalogTreeWidget, LogConsole, and VirtualPageTableModel."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, Qt, QTimer

from arclite.core.datasource_worker import DataSourceWorker, TaskPriority
from arclite.core.edit_session import EditSession
from arclite.core.engine_ogr import OgrEngine
from arclite.core.models import CatalogNode, GeometryKind
from arclite.ui.attr_table_model import VirtualPageTableModel
from arclite.ui.catalog_tree import CatalogTreeWidget
from arclite.ui.log_console import LogConsoleWidget
from arclite.ui.theme import apply_theme, svg_icon


def _pump_until(qapp, pred, timeout_ms: int = 3000) -> None:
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
    assert pred(), "Timed out waiting for async Qt condition"


def test_theme_and_log_console(qapp):
    apply_theme(qapp, "light")
    assert "QTableView" in qapp.styleSheet()
    assert "check_light.svg" in qapp.styleSheet()
    assert "QScrollBar::add-page" in qapp.styleSheet()
    apply_theme(qapp, "dark")
    assert "QTableView" in qapp.styleSheet()
    assert "check_dark.svg" in qapp.styleSheet()
    assert not svg_icon("gdb").isNull()

    console = LogConsoleWidget()
    console.append_log("INFO", "测试日志信息")
    assert "测试日志信息" in console.text_edit.toPlainText()


def test_virtual_page_model_lazy_loads_pages_and_tracks_dirty_edits(qapp, sample_gdb: Path):
    worker = DataSourceWorker(lambda: OgrEngine(str(sample_gdb), "ds1"))
    worker.start()
    try:
        done = {}
        h = worker.submit(
            lambda eng, tok: (eng.get_layer_info("Parcels"), eng.query_fids("Parcels")),
            TaskPriority.HIGH,
            on_finished=lambda res: done.setdefault("res", res),
        )
        _pump_until(qapp, lambda: "res" in done)
        info, fids = done["res"]
        assert len(fids) == 3

        es = EditSession()
        model = VirtualPageTableModel(info, worker, es, page_size=2, max_cached_pages=1)
        model.set_fids(fids)
        assert model.rowCount() == 3

        dlbm_col = next(i for i, f in enumerate(info.fields) if f.name == "DLBM")
        # Request row 0 -> triggers page 0 fetch
        _ = model.data(model.index(0, dlbm_col), Qt.ItemDataRole.DisplayRole)
        _pump_until(qapp, lambda: model.data(model.index(0, dlbm_col), Qt.ItemDataRole.DisplayRole) == "0101")

        # Edit row 0 -> dirty amber highlight
        es.is_active = True
        assert model.setData(model.index(0, dlbm_col), "0201", Qt.ItemDataRole.EditRole)
        assert model.data(model.index(0, dlbm_col), Qt.ItemDataRole.BackgroundRole) is not None

        # Request row 2 (page 1) -> LRU max_cached_pages=1 evicts page 0
        _ = model.data(model.index(2, dlbm_col), Qt.ItemDataRole.DisplayRole)
        _pump_until(qapp, lambda: len(model.cached_page_keys()) <= 1 and 1 in model.cached_page_keys())

        # System column OBJECTID must be rejected by setData even when EditSession is active
        assert not model.setData(model.index(0, 0), 999, Qt.ItemDataRole.EditRole)

        # Epoch guard: reset fids immediately after triggering fetch -> stale page ignored
        model.invalidate_cache()
        _ = model.data(model.index(0, dlbm_col), Qt.ItemDataRole.DisplayRole)
        model.set_fids([])
        _pump_until(qapp, lambda: model.rowCount() == 0)
        assert model.cached_page_keys() == []
    finally:
        worker.shutdown()


def test_attr_table_selected_only_preserves_selection(qapp, sample_gdb: Path):
    from arclite.ui.attr_table_view import AttrTableView
    worker = DataSourceWorker(lambda: OgrEngine(str(sample_gdb), "ds1"))
    worker.start()
    try:
        done = {}
        worker.submit(
            lambda eng, tok: (eng.get_layer_info("Parcels"), eng.query_fids("Parcels")),
            TaskPriority.HIGH,
            on_finished=lambda res: done.setdefault("res", res),
        )
        _pump_until(qapp, lambda: "res" in done)
        info, fids = done["res"]
        view = AttrTableView(info, worker, EditSession())
        view.set_fids(fids)
        view.select_and_scroll_to_fids({fids[0], fids[2]})
        view.chk_selected_only.setChecked(True)
        assert view._last_selected_fids == {fids[0], fids[2]}
        assert view.model.rowCount() == 2
        view.chk_selected_only.setChecked(False)
        assert view.model.rowCount() == 3
    finally:
        worker.shutdown()


def test_catalog_tree_populates_datasets_layers_and_tables(qapp):
    tree = CatalogTreeWidget()
    root = CatalogNode(
        node_id="ds1",
        label="sample.gdb",
        kind="datasource",
        children=[
            CatalogNode(
                node_id="ds1::ds::FD_Base",
                label="FD_Base",
                kind="dataset",
                children=[
                    CatalogNode("ds1::Parcels", "Parcels", "layer", "Parcels", GeometryKind.POLYGON)
                ],
            ),
            CatalogNode("ds1::AttrOnly", "AttrOnly", "table", "AttrOnly", GeometryKind.NONE),
        ],
    )
    tree.set_datasource("ds1", root, r"C:\data\sample.gdb")
    assert tree.topLevelItemCount() == 1
    top = tree.topLevelItem(0)
    assert top.childCount() == 2
