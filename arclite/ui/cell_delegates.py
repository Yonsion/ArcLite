"""Typed Qt item delegates supporting Coded Domains, Dates, Numeric bounds, and NULL."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QDate, QDateTime, QModelIndex, Qt
from PySide6.QtGui import QDoubleValidator, QIntValidator
from PySide6.QtWidgets import QComboBox, QDateEdit, QDateTimeEdit, QLineEdit, QStyledItemDelegate, QWidget

from arclite.core.models import DomainType, LayerInfo, LogicalFieldType


class AttributeCellDelegate(QStyledItemDelegate):
    """Provides domain dropdowns, date pickers, and numeric validators for attribute cells."""

    def __init__(self, layer_info: LayerInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.layer_info = layer_info

    def update_layer_info(self, info: LayerInfo) -> None:
        self.layer_info = info

    def createEditor(self, parent: QWidget, option, index: QModelIndex) -> QWidget:
        fspec = self.layer_info.fields[index.column()]
        dom = self.layer_info.domains.get(fspec.domain_name) if fspec.domain_name else None
        if dom is not None and dom.domain_type == DomainType.CODED and dom.coded_values:
            combo = QComboBox(parent)
            if fspec.nullable:
                combo.addItem("<NULL>", None)
            for code, desc in dom.coded_values.items():
                combo.addItem(f"{code} - {desc}", code)
            return combo

        if fspec.field_type == LogicalFieldType.DATE:
            de = QDateEdit(parent)
            de.setCalendarPopup(True)
            de.setDisplayFormat("yyyy-MM-dd")
            return de

        if fspec.field_type == LogicalFieldType.DATETIME:
            dte = QDateTimeEdit(parent)
            dte.setCalendarPopup(True)
            dte.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
            return dte

        edit = QLineEdit(parent)
        if fspec.field_type == LogicalFieldType.SHORT:
            edit.setValidator(QIntValidator(-32768, 32767, edit))
        elif fspec.field_type == LogicalFieldType.LONG:
            edit.setValidator(QIntValidator(-2147483648, 2147483647, edit))
        elif fspec.field_type in (LogicalFieldType.FLOAT, LogicalFieldType.DOUBLE):
            edit.setValidator(QDoubleValidator(edit))
        elif fspec.field_type == LogicalFieldType.TEXT and fspec.width > 0:
            edit.setMaxLength(fspec.width)
        return edit

    def setEditorData(self, editor: QWidget, index: QModelIndex) -> None:
        val = index.model().data(index, Qt.ItemDataRole.EditRole)
        if isinstance(editor, QComboBox):
            idx = editor.findData(val)
            if idx >= 0:
                editor.setCurrentIndex(idx)
        elif isinstance(editor, QDateTimeEdit) and not isinstance(editor, QDateEdit):
            if val:
                dt = QDateTime.fromString(str(val)[:19].replace("T", " "), "yyyy-MM-dd HH:mm:ss")
                if dt.isValid():
                    editor.setDateTime(dt)
        elif isinstance(editor, QDateEdit):
            if val:
                d = QDate.fromString(str(val)[:10], "yyyy-MM-dd")
                if d.isValid():
                    editor.setDate(d)
        elif isinstance(editor, QLineEdit):
            editor.setText("" if val is None else str(val))

    def setModelData(self, editor: QWidget, model, index: QModelIndex) -> None:
        val: Any
        if isinstance(editor, QComboBox):
            val = editor.currentData()
        elif isinstance(editor, QDateTimeEdit) and not isinstance(editor, QDateEdit):
            val = editor.dateTime().toString("yyyy-MM-dd HH:mm:ss")
        elif isinstance(editor, QDateEdit):
            val = editor.date().toString("yyyy-MM-dd")
        elif isinstance(editor, QLineEdit):
            txt = editor.text()
            val = None if txt == "" else txt
        else:
            val = None
        model.setData(index, val, Qt.ItemDataRole.EditRole)
