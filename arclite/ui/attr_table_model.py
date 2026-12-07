"""Virtual paginated QAbstractTableModel with LRU page cache and dirty cell highlighting."""

from __future__ import annotations

from collections import OrderedDict
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor, QFont

from arclite.core.datasource_worker import DataSourceWorker, TaskPriority
from arclite.core.edit_session import EditSession
from arclite.core.models import FeaturePage, LayerInfo
from arclite.core.validator import is_system_field


class VirtualPageTableModel(QAbstractTableModel):
    """Handles 100k-500k rows by caching only visible 1000-row pages on demand."""

    page_load_failed = Signal(str)

    def __init__(
        self,
        layer_info: LayerInfo,
        worker: DataSourceWorker,
        edit_session: EditSession,
        page_size: int = 1000,
        max_cached_pages: int = 10,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.layer_info = layer_info
        self._worker = worker
        self._edit_session = edit_session
        self.page_size = max(1, page_size)
        self.max_cached_pages = max(1, max_cached_pages)
        self._all_fids: list[int] = []
        self._visible_fids: list[int] = []
        self._fid_to_row: dict[int, int] = {}
        self._pages: OrderedDict[int, FeaturePage] = OrderedDict()
        self._pending_pages: set[int] = set()
        self._selected_only_fids: list[int] | None = None
        self._epoch: int = 0

    def cached_page_keys(self) -> list[int]:
        return list(self._pages.keys())

    def update_layer_info(self, info: LayerInfo) -> None:
        self.beginResetModel()
        self._epoch += 1
        self.layer_info = info
        self._pages.clear()
        self._pending_pages.clear()
        self.endResetModel()

    def set_fids(self, fids: list[int]) -> None:
        self.beginResetModel()
        self._epoch += 1
        self._all_fids = list(fids)
        self._rebuild_visible_fids()
        self._pages.clear()
        self._pending_pages.clear()
        self.endResetModel()

    def set_selected_only(self, selected_fids: list[int] | None) -> None:
        self.beginResetModel()
        self._epoch += 1
        self._selected_only_fids = list(selected_fids) if selected_fids is not None else None
        self._rebuild_visible_fids()
        self._pages.clear()
        self._pending_pages.clear()
        self.endResetModel()

    def _rebuild_visible_fids(self) -> None:
        if self._selected_only_fids is None:
            self._visible_fids = list(self._all_fids)
        else:
            sel_set = set(self._selected_only_fids)
            self._visible_fids = [f for f in self._all_fids if f in sel_set]
        self._fid_to_row = {fid: idx for idx, fid in enumerate(self._visible_fids)}

    def invalidate_cache(self) -> None:
        self.beginResetModel()
        self._epoch += 1
        self._pages.clear()
        self._pending_pages.clear()
        self.endResetModel()

    def row_for_fid(self, fid: int) -> int | None:
        return self._fid_to_row.get(fid)

    def fid_for_row(self, row: int) -> int | None:
        if 0 <= row < len(self._visible_fids):
            return self._visible_fids[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._visible_fids)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self.layer_info.fields)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role == Qt.ItemDataRole.DisplayRole:
            if orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.layer_info.fields):
                f = self.layer_info.fields[section]
                return f"{f.name}\n({f.alias})" if f.alias and f.alias != f.name else f.name
            if orientation == Qt.Orientation.Vertical:
                return str(section + 1)
        if role == Qt.ItemDataRole.ToolTipRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self.layer_info.fields):
                f = self.layer_info.fields[section]
                return f"{f.name} | {f.field_type.value} | {'系统字段' if f.is_system else '可编辑'}"
        return None

    def _request_page(self, page_idx: int) -> None:
        if page_idx in self._pending_pages:
            return
        start = page_idx * self.page_size
        end = min(len(self._visible_fids), start + self.page_size)
        if start >= end:
            return
        fids_slice = self._visible_fids[start:end]
        self._pending_pages.add(page_idx)
        lname = self.layer_info.name
        req_epoch = self._epoch

        def _on_ok(page: FeaturePage) -> None:
            if req_epoch != self._epoch:
                return
            self._pending_pages.discard(page_idx)
            self._pages[page_idx] = page
            self._pages.move_to_end(page_idx)
            while len(self._pages) > self.max_cached_pages:
                self._pages.popitem(last=False)
            if self.rowCount() > 0 and self.columnCount() > 0:
                tl = self.index(start, 0)
                br = self.index(min(end - 1, self.rowCount() - 1), self.columnCount() - 1)
                self.dataChanged.emit(tl, br)

        def _on_err(exc: Exception) -> None:
            self._pending_pages.discard(page_idx)
            self.page_load_failed.emit(str(exc))

        self._worker.submit(
            lambda eng, tok, ln=lname, fs=fids_slice: eng.fetch_page(ln, fs),
            priority=TaskPriority.HIGH,
            on_finished=_on_ok,
            on_failed=_on_err,
        )

    def _get_cached_row(self, row: int) -> tuple[int, list[Any] | None]:
        fid = self._visible_fids[row]
        page_idx = row // self.page_size
        offset = row % self.page_size
        page = self._pages.get(page_idx)
        if page is None:
            self._request_page(page_idx)
            return fid, None
        self._pages.move_to_end(page_idx)
        if offset < len(page.rows):
            return fid, page.rows[offset]
        return fid, None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        if not (0 <= row < len(self._visible_fids) and 0 <= col < len(self.layer_info.fields)):
            return None

        fid, row_vals = self._get_cached_row(row)
        fspec = self.layer_info.fields[col]
        is_dirty, dirty_val = self._edit_session.get_cell_override(fid, fspec.name)
        is_del = self._edit_session.is_deleted(fid)

        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if is_dirty:
                val = dirty_val
            elif row_vals is None:
                return "..." if role == Qt.ItemDataRole.DisplayRole else None
            else:
                val = row_vals[col]
            if role == Qt.ItemDataRole.DisplayRole:
                return "<NULL>" if val is None else str(val)
            return val

        if role == Qt.ItemDataRole.BackgroundRole:
            if is_del:
                return QColor(239, 68, 68, 55)
            if is_dirty:
                return QColor(245, 158, 11, 70)
            return None

        if role == Qt.ItemDataRole.ForegroundRole:
            if row_vals is not None and not is_dirty and row_vals[col] is None:
                return QColor("#94A3B8")
            return None

        if role == Qt.ItemDataRole.FontRole and is_del:
            font = QFont()
            font.setStrikeOut(True)
            return font

        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if not index.isValid():
            return base
        fspec = self.layer_info.fields[index.column()]
        if (
            self._edit_session.is_active
            and self.layer_info.capabilities.edit_attributes
            and not fspec.is_system
            and not is_system_field(fspec.name)
            and fspec.field_type.value != "BLOB"
        ):
            return base | Qt.ItemFlag.ItemIsEditable
        return base

    def setData(self, index: QModelIndex, value: Any, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if role != Qt.ItemDataRole.EditRole or not index.isValid():
            return False
        row, col = index.row(), index.column()
        fspec = self.layer_info.fields[col]
        if fspec.is_system or is_system_field(fspec.name) or fspec.field_type.value == "BLOB":
            return False
        fid, row_vals = self._get_cached_row(row)
        if row_vals is None:
            return False
        self._edit_session.set_cell(fid, fspec.name, row_vals[col], value)
        self.dataChanged.emit(index, index)
        return True
