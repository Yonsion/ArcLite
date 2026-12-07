"""Single feature geometry & attribute detail dialog."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from arclite.core.models import GeometryInfo


class FeatureInfoDialog(QDialog):
    """Displays geometry metrics, WKT preview, and key-value attributes for one feature."""

    def __init__(
        self,
        fid: int,
        geom_info: GeometryInfo | None,
        attrs: dict[str, Any],
        unit_name: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"要素详情 - OID {fid}")
        self.resize(520, 540)

        layout = QVBoxLayout(self)

        geom_box = QGroupBox("几何信息")
        gl = QVBoxLayout(geom_box)
        if geom_info is None:
            gl.addWidget(QLabel("无几何信息（纯属性记录或空几何）"))
        else:
            u = f" ({unit_name})" if unit_name else ""
            area_s = f"{geom_info.area:.4f}" if geom_info.area is not None else "-"
            len_s = f"{geom_info.length:.4f}" if geom_info.length is not None else "-"
            summary = (
                f"类型: {geom_info.geom_type}  |  Z: {'是' if geom_info.has_z else '否'}  |  M: {'是' if geom_info.has_m else '否'}\n"
                f"部件数: {geom_info.part_count}  |  顶点数: {geom_info.vertex_count}\n"
                f"面积{u}: {area_s}  |  长度/周长{u}: {len_s}\n"
                f"外包框: {geom_info.bbox}"
            )
            gl.addWidget(QLabel(summary))
            wkt_edit = QPlainTextEdit(geom_info.wkt_preview)
            wkt_edit.setReadOnly(True)
            wkt_edit.setMaximumHeight(90)
            gl.addWidget(wkt_edit)
        layout.addWidget(geom_box)

        attr_box = QGroupBox("属性键值")
        al = QVBoxLayout(attr_box)
        tbl = QTableWidget(len(attrs), 2)
        tbl.setHorizontalHeaderLabels(["字段", "值"])
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        tbl.horizontalHeader().setStretchLastSection(True)
        tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for r, (k, v) in enumerate(attrs.items()):
            tbl.setItem(r, 0, QTableWidgetItem(str(k)))
            tbl.setItem(r, 1, QTableWidgetItem("<NULL>" if v is None else str(v)))
        al.addWidget(tbl)
        layout.addWidget(attr_box, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
