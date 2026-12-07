"""Paginated attribute table view widget with OID jump, selection sync, and context actions."""

from __future__ import annotations

from PySide6.QtCore import QItemSelectionModel, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from arclite.core.datasource_worker import DataSourceWorker
from arclite.core.edit_session import EditSession
from arclite.core.models import LayerInfo
from arclite.ui.attr_table_model import VirtualPageTableModel
from arclite.ui.cell_delegates import AttributeCellDelegate


class AttrTableView(QWidget):
    """Attribute table wrapper with virtual model, footer controls, and map linking signals."""

    selection_fids_changed = Signal(set)
    locate_fid_requested = Signal(int)
    feature_detail_requested = Signal(int)
    dirty_state_changed = Signal()

    def __init__(
        self,
        layer_info: LayerInfo,
        worker: DataSourceWorker,
        edit_session: EditSession,
        page_size: int = 1000,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._layer_info = layer_info
        self._edit_session = edit_session
        self._syncing_selection = False
        self._last_selected_fids: set[int] = set()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self.model = VirtualPageTableModel(layer_info, worker, edit_session, page_size=page_size, parent=self)
        self.delegate = AttributeCellDelegate(layer_info, self)

        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegate(self.delegate)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.setAlternatingRowColors(True)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        layout.addWidget(self.table, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(4, 2, 4, 2)
        self.chk_selected_only = QCheckBox("仅看选中")
        self.chk_selected_only.toggled.connect(self._on_selected_only_toggled)
        footer.addWidget(self.chk_selected_only)

        footer.addSpacing(12)
        footer.addWidget(QLabel("跳转 OID:"))
        self.jump_input = QLineEdit()
        self.jump_input.setFixedWidth(90)
        self.jump_input.setPlaceholderText("输入 OID")
        self.jump_input.returnPressed.connect(self._jump_to_oid)
        footer.addWidget(self.jump_input)
        btn_jump = QPushButton("定位")
        btn_jump.clicked.connect(self._jump_to_oid)
        footer.addWidget(btn_jump)

        footer.addStretch()
        self.lbl_count = QLabel("记录数: 0")
        footer.addWidget(self.lbl_count)
        layout.addLayout(footer)

        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.table.doubleClicked.connect(self._on_double_click)
        self.table.customContextMenuRequested.connect(self._on_context_menu)
        self.model.dataChanged.connect(lambda *_: self.dirty_state_changed.emit())

    def update_layer_info(self, info: LayerInfo) -> None:
        self._layer_info = info
        self.model.update_layer_info(info)
        self.delegate.update_layer_info(info)

    def set_fids(self, fids: list[int]) -> None:
        self.model.set_fids(fids)
        self.lbl_count.setText(f"记录数: {len(fids)}")

    def select_and_scroll_to_fids(self, fids: set[int]) -> None:
        self._last_selected_fids = set(fids)
        if self.chk_selected_only.isChecked():
            self.model.set_selected_only(sorted(fids))
        self._syncing_selection = True
        try:
            sel_model = self.table.selectionModel()
            sel_model.clearSelection()
            first_row: int | None = None
            for fid in sorted(fids):
                row = self.model.row_for_fid(fid)
                if row is not None:
                    if first_row is None:
                        first_row = row
                    sel_model.select(
                        self.model.index(row, 0),
                        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                    )
            if first_row is not None:
                self.table.scrollTo(self.model.index(first_row, 0))
        finally:
            self._syncing_selection = False

    def _on_selected_only_toggled(self, checked: bool) -> None:
        self._syncing_selection = True
        try:
            self.model.set_selected_only(sorted(self._last_selected_fids) if checked else None)
            if self._last_selected_fids:
                sel_model = self.table.selectionModel()
                for fid in sorted(self._last_selected_fids):
                    row = self.model.row_for_fid(fid)
                    if row is not None:
                        sel_model.select(
                            self.model.index(row, 0),
                            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                        )
        finally:
            self._syncing_selection = False

    def _on_selection_changed(self) -> None:
        if self._syncing_selection:
            return
        rows = {idx.row() for idx in self.table.selectionModel().selectedRows()}
        fids = {fid for r in rows if (fid := self.model.fid_for_row(r)) is not None}
        self._last_selected_fids = fids
        self.selection_fids_changed.emit(fids)

    def _on_double_click(self, index) -> None:
        if self._edit_session.is_active:
            return
        fid = self.model.fid_for_row(index.row())
        if fid is not None:
            self.locate_fid_requested.emit(fid)

    def _jump_to_oid(self) -> None:
        txt = self.jump_input.text().strip()
        if not txt.isdigit():
            return
        row = self.model.row_for_fid(int(txt))
        if row is not None:
            self.table.selectRow(row)
            self.table.scrollTo(self.model.index(row, 0))

    def _on_context_menu(self, pos) -> None:
        idx = self.table.indexAt(pos)
        if not idx.isValid():
            return
        fid = self.model.fid_for_row(idx.row())
        menu = QMenu(self)
        if fid is not None:
            act_loc = menu.addAction("在画布中定位并高亮")
            act_det = menu.addAction("查看要素几何详情")
            act_loc.triggered.connect(lambda: self.locate_fid_requested.emit(fid))
            act_det.triggered.connect(lambda: self.feature_detail_requested.emit(fid))
        act_copy = menu.addAction("复制单元格文本")
        act_copy.triggered.connect(lambda: QApplication.clipboard().setText(str(self.model.data(idx) or "")))
        if self._edit_session.is_active:
            fspec = self._layer_info.fields[idx.column()]
            if not fspec.is_system and fspec.field_type.value != "BLOB":
                act_null = menu.addAction("设为 NULL")
                act_null.triggered.connect(lambda: self.model.setData(idx, None))
            if self._layer_info.capabilities.delete_features and self._last_selected_fids:
                act_del = menu.addAction(f"标记删除选中行 ({len(self._last_selected_fids)})")
                act_del.triggered.connect(self._mark_selected_deleted)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _mark_selected_deleted(self) -> None:
        self._edit_session.mark_deleted(self._last_selected_fids)
        self.model.invalidate_cache()
        self.dirty_state_changed.emit()
