"""Excel batch field import preview dialog."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from arclite.core.excel_schema import ExcelImportRow, preview_excel_fields
from arclite.core.models import FieldSpec, LayerInfo


class ExcelImportDialog(QDialog):
    """Previews an Excel field template and returns validated FieldSpec items to add."""

    def __init__(self, layer_info: LayerInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layer_info = layer_info
        self._rows: list[ExcelImportRow] = []
        self.setWindowTitle("从 Excel 批量新增字段")
        self.resize(740, 460)

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("选择 .xlsx 字段模板文件...")
        btn_browse = QPushButton("浏览...")
        btn_browse.clicked.connect(self._browse)
        top.addWidget(self.path_edit, 1)
        top.addWidget(btn_browse)
        layout.addLayout(top)

        self.summary_label = QLabel("请选择 Excel 文件以预览校验结果。")
        layout.addWidget(self.summary_label)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Excel 行", "字段名", "类型", "宽度", "状态", "说明"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_btn.setText("确认批量新增")
        self.ok_btn.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(self, "选择 Excel 模板", "", "Excel (*.xlsx)")
        if fp:
            self.load_file(Path(fp))

    def load_file(self, path: Path) -> None:
        self.path_edit.setText(str(path))
        try:
            self._rows = preview_excel_fields(path, self._layer_info.fields, self._layer_info.capabilities)
        except Exception as exc:
            QMessageBox.critical(self, "读取 Excel 失败", f"无法解析模板文件:\n{exc}")
            self._rows = []
            self.table.setRowCount(0)
            self.ok_btn.setEnabled(False)
            return
        self.table.setRowCount(len(self._rows))
        add_cnt = 0
        skip_cnt = 0
        err_cnt = 0
        for r, item in enumerate(self._rows):
            self.table.setItem(r, 0, QTableWidgetItem(str(item.row_index)))
            self.table.setItem(r, 1, QTableWidgetItem(item.spec.name if item.spec else ""))
            self.table.setItem(r, 2, QTableWidgetItem(item.spec.field_type.value if item.spec else ""))
            self.table.setItem(r, 3, QTableWidgetItem(str(item.spec.width) if item.spec else ""))
            st_item = QTableWidgetItem(item.status)
            if item.status == "ADD":
                add_cnt += 1
                st_item.setForeground(QColor("#16A34A"))
            elif item.status == "SKIP_EXISTING":
                skip_cnt += 1
                st_item.setForeground(QColor("#D97706"))
            else:
                err_cnt += 1
                st_item.setForeground(QColor("#DC2626"))
            self.table.setItem(r, 4, st_item)
            self.table.setItem(r, 5, QTableWidgetItem(item.message))
        self.summary_label.setText(f"可新增: {add_cnt} | 跳过已有: {skip_cnt} | 校验错误: {err_cnt}")
        self.ok_btn.setEnabled(add_cnt > 0)

    def valid_fields_to_add(self) -> list[FieldSpec]:
        return [r.spec for r in self._rows if r.status == "ADD" and r.spec is not None]
