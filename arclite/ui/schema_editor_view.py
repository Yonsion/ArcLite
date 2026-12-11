"""Schema designer view with capability gating, system field locks, and Excel actions."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from arclite.core.models import FieldSpec, LayerInfo
from arclite.core.validator import is_system_field


class SchemaEditorView(QWidget):
    """Displays layer fields and provides capability-gated DDL + Excel dictionary actions."""

    add_field_requested = Signal()
    alter_field_requested = Signal(object)   # FieldSpec
    delete_fields_requested = Signal(list)   # list[str]
    export_dict_requested = Signal()
    download_template_requested = Signal()
    import_excel_requested = Signal()
    upgrade_requested = Signal()

    def __init__(self, layer_info: LayerInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layer_info = layer_info

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        bar = QHBoxLayout()
        self.btn_add = QPushButton("新增字段")
        self.btn_alter = QPushButton("修改字段")
        self.btn_select_all = QPushButton("全选 / 取消")
        self.btn_delete = QPushButton("删除选中字段")
        self.btn_export_dict = QPushButton("导出 Excel 字典")
        self.btn_template = QPushButton("下载建表模板")
        self.btn_import_excel = QPushButton("从 Excel 批量建字段")

        self.btn_add.clicked.connect(self.add_field_requested.emit)
        self.btn_alter.clicked.connect(self._on_alter)
        self.btn_select_all.clicked.connect(self._on_toggle_select_all)
        self.btn_delete.clicked.connect(self._on_delete)
        self.btn_export_dict.clicked.connect(self.export_dict_requested.emit)
        self.btn_template.clicked.connect(self.download_template_requested.emit)
        self.btn_import_excel.clicked.connect(self.import_excel_requested.emit)

        for b in (
            self.btn_add,
            self.btn_alter,
            self.btn_select_all,
            self.btn_delete,
            self.btn_export_dict,
            self.btn_template,
            self.btn_import_excel,
        ):
            bar.addWidget(b)
        bar.addStretch()
        layout.addLayout(bar)

        self.upgrade_banner = QWidget()
        banner_lay = QHBoxLayout(self.upgrade_banner)
        banner_lay.setContentsMargins(8, 4, 8, 4)
        self.upgrade_banner.setStyleSheet("background-color: #FEF3C7; border: 1px solid #F59E0B; border-radius: 4px; color: #92400E;")
        banner_lay.addWidget(QLabel("当前格式（MDB）仅支持增删普通物理列；如需维护别名、值域或改名，请一键无损升级为 GDB。"))
        btn_up = QPushButton("一键转 GDB")
        btn_up.clicked.connect(self.upgrade_requested.emit)
        banner_lay.addWidget(btn_up)
        layout.addWidget(self.upgrade_banner)

        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(
            ["选择", "字段名", "别名", "类型", "长度", "精度", "可空", "系统锁定", "值域 / 默认值"]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 56)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        layout.addWidget(self.table, 1)

        self.set_layer_info(layer_info)

    def set_layer_info(self, info: LayerInfo) -> None:
        self._layer_info = info
        caps = info.capabilities
        self.btn_add.setEnabled(caps.add_fields)
        self.btn_alter.setEnabled(caps.alter_fields)
        self.btn_delete.setEnabled(caps.delete_fields)
        self.btn_import_excel.setEnabled(caps.add_fields)
        self.upgrade_banner.setVisible(not caps.alter_fields)

        self.table.setRowCount(len(info.fields))
        for r, f in enumerate(info.fields):
            locked = f.is_system or is_system_field(f.name)
            chk = QTableWidgetItem()
            if locked or not caps.delete_fields:
                chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            else:
                chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
                chk.setCheckState(Qt.CheckState.Unchecked)
            self.table.setItem(r, 0, chk)
            self.table.setItem(r, 1, QTableWidgetItem(f.name))
            self.table.setItem(r, 2, QTableWidgetItem(f.alias))
            self.table.setItem(r, 3, QTableWidgetItem(f.field_type.value))
            self.table.setItem(r, 4, QTableWidgetItem(str(f.width or "")))
            self.table.setItem(r, 5, QTableWidgetItem(str(f.precision or "")))
            self.table.setItem(r, 6, QTableWidgetItem("是" if f.nullable else "否"))
            self.table.setItem(r, 7, QTableWidgetItem("锁定" if locked else "可删"))
            extra = []
            if f.domain_name:
                extra.append(f"值域:{f.domain_name}")
            if f.default_value is not None:
                extra.append(f"默认:{f.default_value}")
            self.table.setItem(r, 8, QTableWidgetItem(" | ".join(extra)))

    def _on_cell_double_clicked(self, row: int, _col: int) -> None:
        """双击非系统字段行时快捷触发修改字段弹窗。

        参数：
            row (int): 被双击的行索引。
            _col (int): 被双击的列索引。

        返回：
            None
        """
        if not self._layer_info.capabilities.alter_fields:
            return
        if 0 <= row < len(self._layer_info.fields):
            f = self._layer_info.fields[row]
            if not (f.is_system or is_system_field(f.name)):
                self.alter_field_requested.emit(f)

    def _on_alter(self) -> None:
        """响应“修改字段”按钮点击，校验选中行后发出修改请求。"""
        row = self.table.currentRow()
        if not (0 <= row < len(self._layer_info.fields)):
            QMessageBox.information(self, "未选择字段", "请先选中要修改的非系统字段行。")
            return
        f = self._layer_info.fields[row]
        if f.is_system or is_system_field(f.name):
            QMessageBox.information(self, "系统字段锁定", f"字段 '{f.name}' 为系统字段，禁止修改。")
            return
        self.alter_field_requested.emit(f)

    def _on_toggle_select_all(self) -> None:
        checkable_rows = []
        for r in range(self.table.rowCount()):
            chk = self.table.item(r, 0)
            if chk and (chk.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                checkable_rows.append(chk)
        if not checkable_rows:
            return
        all_checked = all(chk.checkState() == Qt.CheckState.Checked for chk in checkable_rows)
        target_state = Qt.CheckState.Unchecked if all_checked else Qt.CheckState.Checked
        for chk in checkable_rows:
            chk.setCheckState(target_state)

    def _on_delete(self) -> None:
        selected: list[str] = []
        for r in range(self.table.rowCount()):
            chk = self.table.item(r, 0)
            if chk and chk.checkState() == Qt.CheckState.Checked:
                selected.append(self._layer_info.fields[r].name)
        if not selected:
            for idx in self.table.selectionModel().selectedRows():
                r = idx.row()
                if 0 <= r < len(self._layer_info.fields):
                    f = self._layer_info.fields[r]
                    if not (f.is_system or is_system_field(f.name)):
                        selected.append(f.name)
        if selected:
            self.delete_fields_requested.emit(selected)
        else:
            QMessageBox.information(self, "未选择字段", "请先勾选左侧复选框，或选中要删除的非系统字段行。")
