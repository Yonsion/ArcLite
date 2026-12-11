"""Tests for per-datasource serialized worker, EditSession, WorkspaceManager, and ToolRegistry."""

from __future__ import annotations

import gc
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QEventLoop, QTimer

from arclite.core.datasource_worker import DataSourceWorker, TaskPriority
from arclite.core.edit_session import EditSession
from arclite.core.engine_ogr import OgrEngine
from arclite.core.errors import CancelledError, ValidationError
from arclite.core.models import (
    EngineCapabilities,
    FieldSpec,
    GeometryKind,
    LayerInfo,
    LogicalFieldType,
)
from arclite.core.tool_registry import ToolRegistry, ToolSpec


def _wait_handle(qapp, handle, timeout_s: float = 5.0):
    if handle.is_done:
        if handle.error is not None:
            raise handle.error
        return handle.result

    loop = QEventLoop()
    handle.finished.connect(loop.quit)
    handle.failed.connect(loop.quit)
    QTimer.singleShot(int(timeout_s * 1000), loop.quit)
    if not handle.is_done:
        loop.exec()
    assert handle.is_done, "Timed out waiting for TaskHandle"
    if handle.error is not None:
        raise handle.error
    return handle.result


def test_worker_executes_all_engine_calls_on_single_thread_and_high_preempts_low(qapp, sample_gdb: Path):
    worker = DataSourceWorker(lambda: OgrEngine(str(sample_gdb), "ds1"))
    worker.start()
    main_tid = threading.get_ident()
    observed_tids: list[int] = []
    order: list[str] = []
    gate = threading.Event()

    def low1(eng, token):
        observed_tids.append(threading.get_ident())
        gate.set()
        time.sleep(0.08)
        order.append("low1")
        return eng.get_catalog().label

    def low2(eng, token):
        observed_tids.append(threading.get_ident())
        order.append("low2")
        return "low2"

    def high1(eng, token):
        observed_tids.append(threading.get_ident())
        order.append("high1")
        return len(eng.query_fids("Parcels"))

    h_low1 = worker.submit(low1, priority=TaskPriority.LOW)
    assert gate.wait(timeout=2.0)
    h_low2 = worker.submit(low2, priority=TaskPriority.LOW)
    h_high = worker.submit(high1, priority=TaskPriority.HIGH)

    assert _wait_handle(qapp, h_low1) == "sample.gdb"
    assert _wait_handle(qapp, h_high) == 3
    assert _wait_handle(qapp, h_low2) == "low2"
    assert order == ["low1", "high1", "low2"]
    assert len(set(observed_tids)) == 1 and observed_tids[0] != main_tid
    worker.shutdown()


def test_worker_cancellation_stops_streaming_and_releases_handle(qapp, sample_gdb: Path):
    worker = DataSourceWorker(lambda: OgrEngine(str(sample_gdb), "ds1"))
    worker.start()
    started = threading.Event()

    def long_stream(eng, token):
        started.set()
        for _ in range(50):
            token.check()
            time.sleep(0.02)
        return "completed"

    h = worker.submit(long_stream, priority=TaskPriority.LOW)
    assert started.wait(timeout=2.0)
    h.cancel()
    with pytest.raises(CancelledError):
        _wait_handle(qapp, h)
    worker.shutdown()


def test_edit_session_dirty_interlock_and_partial_commit_reconciliation():
    caps = EngineCapabilities(
        True, True, True, True, True, True, True, True, True, False, False, False, "OGRSQL"
    )
    info = LayerInfo(
        datasource_id="ds1",
        name="Parcels",
        alias="Parcels",
        dataset_name="FD",
        geometry_kind=GeometryKind.POLYGON,
        has_z=False,
        has_m=False,
        feature_count=2,
        fid_column="OBJECTID",
        geom_column="SHAPE",
        extent=None,
        crs=None,
        fields=[
            FieldSpec("OBJECTID", LogicalFieldType.LONG, nullable=False, is_system=True),
            FieldSpec("MJ", LogicalFieldType.DOUBLE, nullable=True),
        ],
        domains={},
        capabilities=caps,
    )
    es = EditSession()
    es.is_active = True
    es.set_cell(1, "MJ", 10.0, "25.5")
    es.set_cell(2, "MJ", 20.0, "not_a_number")
    assert es.has_dirty() and es.dirty_count() == 2

    with pytest.raises(ValidationError):
        es.assert_clean_for_schema_change()

    errs = es.validate_all(info)
    assert len(errs) == 1 and errs[0][0] == 2

    # Fix FID 2, mark FID 3 for delete, test partial commit reconciliation
    es.set_cell(2, "MJ", 20.0, "30.0")
    es.mark_deleted([3])
    batch = es.build_batch(info)
    assert batch.updates == {1: {"MJ": 25.5}, 2: {"MJ": 30.0}}
    assert batch.deletes == [3]

    es.reconcile_partial_commit([1])
    assert es.get_cell_override(1, "MJ") == (False, None)
    assert es.get_cell_override(2, "MJ") == (True, "30.0")
    es.revert_all()
    assert not es.has_dirty()


def test_worker_retains_unreferenced_task_handles_until_callbacks_run(qapp, sample_gdb: Path):
    """验证未保存 TaskHandle 返回值时，连续提交任务的完成回调不会被 GC 丢弃。"""
    worker = DataSourceWorker(lambda: OgrEngine(str(sample_gdb), "ds1"))
    worker.start()
    try:
        fired: list[int] = []
        for idx in range(20):
            worker.submit(
                lambda eng, token, i=idx: i,
                priority=TaskPriority.HIGH,
                on_finished=lambda val: fired.append(val),
            )
        gc.collect()
        deadline = time.time() + 3.0
        while len(fired) < 20 and time.time() < deadline:
            gc.collect()
            qapp.processEvents()
            time.sleep(0.01)
        assert sorted(fired) == list(range(20))
    finally:
        worker.shutdown()


def test_tool_registry_registration():
    reg = ToolRegistry()
    reg.register(ToolSpec("qc", "一键质检", "check", lambda ctx: None, requires_geometry=True))
    assert len(reg.list_tools()) == 1 and reg.list_tools()[0].tool_id == "qc"
