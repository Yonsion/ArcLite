"""Add/Alter field dialog with live name & format capability validation."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from arclite.core.models import EngineCapabilities, FieldSpec, LogicalFieldType
from arclite.core.validator import validate_field_spec


class FieldDialog(QDialog):
    """Dialog for creating a new field or altering an existing field."""

    def __init__(
        self,
        capabilities: EngineCapabilities,
        existing_names: set[str],
        initial_spec: FieldSpec | None = None,
        existing_fields_order: list[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._caps = capabilities
        self._is_alter = initial_spec is not None
        self._initial_name = initial_spec.name if initial_spec else None
        self._existing = {n for n in existing_names if not (initial_spec and n.lower() == initial_spec.name.lower())}
        self.setWindowTitle("修改字段" if self._is_alter else "新增字段")
        self.setMinimumWidth(400)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.name_edit = QLineEdit(initial_spec.name if initial_spec else "")
        self.alias_edit = QLineEdit(initial_spec.alias if initial_spec else "")
        if not capabilities.read_aliases:
            # SHP / GeoJSON 等格式本身不支持字段别名，禁用输入以免静默失效
            self.alias_edit.setEnabled(False)
            self.alias_edit.setPlaceholderText("当前格式不支持字段别名")
            self.alias_edit.setToolTip("当前格式（如 SHP / GeoJSON）不支持字段别名，如需维护别名请导出为 GDB 或 GPKG。")
        elif not capabilities.alter_fields or capabilities.sql_dialect == "Access SQL":
            # MDB 物理 DDL 无法修改 ArcGIS 10.x GDB_Items XML 别名
            self.alias_edit.setEnabled(False)
            self.alias_edit.setToolTip("MDB 仅支持增删普通物理列，如需维护别名请先一键升级为 GDB。")

        self.type_combo = QComboBox()
        for ft in (
            LogicalFieldType.TEXT,
            LogicalFieldType.LONG,
            LogicalFieldType.SHORT,
            LogicalFieldType.DOUBLE,
            LogicalFieldType.FLOAT,
            LogicalFieldType.DATE,
            LogicalFieldType.DATETIME,
            LogicalFieldType.BIGINT,
            LogicalFieldType.GUID,
        ):
            self.type_combo.addItem(ft.value, ft)
        if initial_spec:
            idx = self.type_combo.findData(initial_spec.field_type)
            if idx >= 0:
                self.type_combo.setCurrentIndex(idx)
            self.type_combo.setEnabled(False)

        self.width_spin = QSpinBox()
        max_w = max(capabilities.max_text_width, initial_spec.width if initial_spec else 0)
        self.width_spin.setRange(0, max_w)
        self.width_spin.setValue(initial_spec.width if initial_spec else 50)

        self.precision_spin = QSpinBox()
        self.precision_spin.setRange(0, 18)
        self.precision_spin.setValue(initial_spec.precision if initial_spec else 0)

        self.nullable_chk = QCheckBox("允许为空 (Nullable)")
        self.nullable_chk.setChecked(initial_spec.nullable if initial_spec else True)

        self.insert_combo = QComboBox()
        self.insert_combo.addItem("表末尾 (默认)", None)
        for fn in (existing_fields_order or []):
            self.insert_combo.addItem(f"在 {fn} 之后", fn)
        if self._is_alter or not capabilities.reorder_fields:
            self.insert_combo.setEnabled(False)
            if not self._is_alter and not capabilities.reorder_fields:
                self.insert_combo.setToolTip("当前格式仅支持在末尾追加字段，如需插入指定位置请先一键升级为 GDB。")

        form.addRow("字段名*:", self.name_edit)
        form.addRow("别名:", self.alias_edit)
        form.addRow("数据类型:", self.type_combo)
        form.addRow("长度 (Text):", self.width_spin)
        form.addRow("小数精度:", self.precision_spin)
        if not self._is_alter:
            form.addRow("插入位置:", self.insert_combo)
        form.addRow("", self.nullable_chk)
        layout.addLayout(form)

        self.err_label = QLabel("")
        self.err_label.setStyleSheet("color: #EF4444;")
        self.err_label.setWordWrap(True)
        layout.addWidget(self.err_label)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.name_edit.textChanged.connect(self._revalidate)
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)
        self.width_spin.valueChanged.connect(self._revalidate)
        self._on_type_changed()
        self._revalidate()

    def _on_type_changed(self) -> None:
        ft: LogicalFieldType = self.type_combo.currentData()
        self.width_spin.setEnabled(ft == LogicalFieldType.TEXT)
        self.precision_spin.setEnabled(ft in (LogicalFieldType.FLOAT, LogicalFieldType.DOUBLE))
        self._revalidate()

    def insert_after(self) -> str | None:
        if not self.insert_combo.isEnabled():
            return None
        return self.insert_combo.currentData()

    def build_field_spec(self) -> FieldSpec:
        ft: LogicalFieldType = self.type_combo.currentData()
        return FieldSpec(
            name=self.name_edit.text().strip(),
            field_type=ft,
            alias=self.alias_edit.text().strip() if self.alias_edit.isEnabled() else "",
            width=self.width_spin.value() if ft == LogicalFieldType.TEXT else 0,
            precision=self.precision_spin.value() if ft in (LogicalFieldType.FLOAT, LogicalFieldType.DOUBLE) else 0,
            nullable=self.nullable_chk.isChecked(),
        )

    def _revalidate(self) -> None:
        """实时校验表单字段配置并同步更新确定按钮状态。"""
        spec = self.build_field_spec()
        errs = validate_field_spec(spec, self._existing, self._caps, unchanged_name=self._initial_name)
        if errs:
            self.err_label.setText("\n".join(errs))
            self.ok_btn.setEnabled(False)
        else:
            self.err_label.setText("")
            self.ok_btn.setEnabled(True)
