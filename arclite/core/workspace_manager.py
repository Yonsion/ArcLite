"""Multi-datasource lifecycle coordinator owning DataSourceWorker instances."""

from __future__ import annotations

import uuid
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from arclite.core.datasource_worker import DataSourceWorker, TaskHandle, TaskPriority
from arclite.core.engine_base import BaseGeoEngine
from arclite.core.engine_mdb import MdbEngine
from arclite.core.engine_ogr import OgrEngine
from arclite.core.models import CatalogNode


class WorkspaceManager(QObject):
    """Manages mounted datasources, their dedicated worker threads, and UI refresh signals."""

    datasource_mounted = Signal(str, object)  # (ds_id, CatalogNode)
    datasource_closed = Signal(str)
    datasource_failed = Signal(str, object)   # (path, Exception)
    layer_schema_changed = Signal(str, str)   # (ds_id, layer_name)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._workers: dict[str, DataSourceWorker] = {}
        self._paths: dict[str, str] = {}

    def _create_engine(self, path: str, ds_id: str) -> BaseGeoEngine:
        if Path(path).suffix.lower() == ".mdb":
            return MdbEngine(path, ds_id)
        return OgrEngine(path, ds_id)

    def find_by_path(self, path: str) -> str | None:
        norm = str(Path(path).resolve()).lower()
        for ds_id, p in self._paths.items():
            if str(Path(p).resolve()).lower() == norm:
                return ds_id
        return None

    def mount_datasource(self, path: str) -> tuple[str, TaskHandle]:
        existing = self.find_by_path(path)
        if existing is not None:
            worker = self._workers[existing]
            handle = worker.submit(
                lambda eng, tok: eng.get_catalog(),
                TaskPriority.HIGH,
                on_finished=lambda cat, d=existing: self.datasource_mounted.emit(d, cat),
                on_failed=lambda exc, p=path: self.datasource_failed.emit(p, exc),
            )
            return existing, handle

        ds_id = uuid.uuid4().hex[:8]
        worker = DataSourceWorker(lambda p=path, d=ds_id: self._create_engine(p, d), self)
        self._workers[ds_id] = worker
        self._paths[ds_id] = path
        worker.start()

        def _on_mount_fail(exc: Exception, d: str = ds_id, p: str = path) -> None:
            self.close_datasource(d)
            self.datasource_failed.emit(p, exc)

        handle = worker.submit(
            lambda eng, tok: eng.get_catalog(),
            TaskPriority.HIGH,
            on_finished=lambda cat, d=ds_id: self.datasource_mounted.emit(d, cat),
            on_failed=_on_mount_fail,
        )
        return ds_id, handle

    def get_worker(self, ds_id: str) -> DataSourceWorker:
        return self._workers[ds_id]

    def get_path(self, ds_id: str) -> str | None:
        return self._paths.get(ds_id)

    def close_datasource(self, ds_id: str) -> None:
        worker = self._workers.pop(ds_id, None)
        self._paths.pop(ds_id, None)
        if worker is not None:
            worker.shutdown()
            self.datasource_closed.emit(ds_id)

    def close_all(self) -> None:
        for ds_id in list(self._workers.keys()):
            self.close_datasource(ds_id)
