"""Per-datasource serialized QThread worker with priority queue and cooperative cancellation."""

from __future__ import annotations

import itertools
import queue
import threading
from enum import IntEnum
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Signal

from arclite.core.engine_base import BaseGeoEngine, CancellationToken
from arclite.core.errors import CancelledError


class TaskPriority(IntEnum):
    HIGH = 0
    LOW = 10


class TaskHandle(QObject):
    """Handle returned to UI callers to observe completion, errors, progress, and cancel."""

    finished = Signal(object)
    failed = Signal(object)
    progress = Signal(int, int, str)

    def __init__(self, token: CancellationToken, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.token = token
        self._lock = threading.Lock()
        self._state = "pending"
        self._result: Any = None
        self._error: Exception | None = None

    @property
    def is_done(self) -> bool:
        with self._lock:
            return self._state != "pending"

    @property
    def result(self) -> Any:
        with self._lock:
            return self._result

    @property
    def error(self) -> Exception | None:
        with self._lock:
            return self._error

    def _mark_finished(self, res: Any) -> None:
        with self._lock:
            self._result = res
            self._state = "finished"
        self.finished.emit(res)

    def _mark_failed(self, exc: Exception) -> None:
        with self._lock:
            self._error = exc
            self._state = "failed"
        self.failed.emit(exc)

    def cancel(self) -> None:
        self.token.cancel()


class DataSourceWorker(QThread):
    """Owns exactly one BaseGeoEngine instance on a dedicated serialized worker thread."""

    def __init__(self, engine_factory: Callable[[], BaseGeoEngine], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._engine_factory = engine_factory
        self._queue: queue.PriorityQueue[tuple[int, int, Any]] = queue.PriorityQueue()
        self._seq = itertools.count()
        self._stopping = False
        self._active_token: CancellationToken | None = None
        self._init_error: Exception | None = None
        # 持有在途任务句柄的强引用，防止跨线程信号送达主线程前被 Python GC 提前回收
        self._active_handles: set[TaskHandle] = set()

    def _release_handle(self, handle: TaskHandle) -> None:
        """在主线程回调执行完毕后释放对应任务句柄引用。

        参数：
            handle (TaskHandle): 已完成或已失败的任务句柄。

        返回：
            None
        """
        self._active_handles.discard(handle)
        handle.deleteLater()

    def submit(
        self,
        fn: Callable[..., Any],
        priority: TaskPriority = TaskPriority.HIGH,
        with_progress: bool = False,
        on_finished: Callable[[Any], None] | None = None,
        on_failed: Callable[[Exception], None] | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> TaskHandle:
        token = CancellationToken()
        handle = TaskHandle(token)
        self._active_handles.add(handle)
        if on_finished is not None:
            handle.finished.connect(on_finished)
        if on_failed is not None:
            handle.failed.connect(on_failed)
        if on_progress is not None:
            handle.progress.connect(on_progress)
        # 在业务回调之后挂载释放槽，确保所有 UI 槽函数执行完毕后再释放句柄
        handle.finished.connect(lambda _res, h=handle: self._release_handle(h))
        handle.failed.connect(lambda _exc, h=handle: self._release_handle(h))

        if self._init_error is not None:
            handle._mark_failed(self._init_error)
            return handle
        if self._stopping:
            handle._mark_failed(CancelledError("Worker is shutting down."))
            return handle
        seq = next(self._seq)
        self._queue.put((int(priority), seq, (fn, token, handle, with_progress)))
        return handle

    def run(self) -> None:
        engine: BaseGeoEngine | None = None
        try:
            engine = self._engine_factory()
            engine.open()
            while not self._stopping:
                item = self._queue.get()
                _, _, payload = item
                if payload is None:
                    break
                fn, token, handle, with_progress = payload
                if token.is_cancelled or self._stopping:
                    handle._mark_failed(CancelledError("Task cancelled before start."))
                    continue
                self._active_token = token
                try:
                    if with_progress:
                        res = fn(engine, token, lambda c, t, m: handle.progress.emit(c, t, m))
                    else:
                        res = fn(engine, token)
                    if token.is_cancelled:
                        handle._mark_failed(CancelledError("Task cancelled."))
                    else:
                        handle._mark_finished(res)
                except Exception as exc:
                    handle._mark_failed(exc)
                finally:
                    self._active_token = None
        except Exception as init_exc:
            self._init_error = init_exc
            while not self._queue.empty():
                _, _, payload = self._queue.get_nowait()
                if payload is not None:
                    _, _, handle, _ = payload
                    handle._mark_failed(init_exc)
        finally:
            if engine is not None:
                try:
                    engine.close()
                except Exception:
                    pass

    def shutdown(self, timeout_ms: int = 5000) -> None:
        self._stopping = True
        if self._active_token is not None:
            self._active_token.cancel()
        while not self._queue.empty():
            try:
                _, _, payload = self._queue.get_nowait()
                if payload is not None:
                    _, token, handle, _ = payload
                    token.cancel()
                    handle._mark_failed(CancelledError("Datasource closed."))
            except queue.Empty:
                break
        self._queue.put((-1, next(self._seq), None))
        if self.isRunning():
            self.wait(timeout_ms)
        self._active_handles.clear()
