"""Layer simple symbology (fill/stroke/opacity/point size) & label field dialog."""

from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from arclite.render.renderer import LayerStyle


class StyleLabelDialog(QDialog):
    """Configures vector layer fill/stroke/opacity/point size and optional label field."""

    def __init__(
        self,
        current_style: LayerStyle,
        field_names: list[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("图层配色与标注")
        self.setMinimumWidth(360)
        self._fill = current_style.fill_color
        self._stroke = current_style.stroke_color

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.btn_fill = QPushButton(self._fill)
        self.btn_fill.clicked.connect(self._pick_fill)
        self.btn_stroke = QPushButton(self._stroke)
        self.btn_stroke.clicked.connect(self._pick_stroke)

        self.opacity_spin = QDoubleSpinBox()
        self.opacity_spin.setRange(0.05, 1.0)
        self.opacity_spin.setSingleStep(0.05)
        self.opacity_spin.setValue(current_style.fill_opacity)

        self.width_spin = QDoubleSpinBox()
        self.width_spin.setRange(0.5, 8.0)
        self.width_spin.setSingleStep(0.5)
        self.width_spin.setValue(current_style.stroke_width)

        self.point_spin = QDoubleSpinBox()
        self.point_spin.setRange(1.5, 16.0)
        self.point_spin.setSingleStep(0.5)
        self.point_spin.setValue(current_style.point_radius)

        self.label_combo = QComboBox()
        self.label_combo.addItem("<关闭标注>", None)
        for fn in field_names:
            self.label_combo.addItem(fn, fn)
        if current_style.label_field:
            idx = self.label_combo.findData(current_style.label_field)
            if idx >= 0:
                self.label_combo.setCurrentIndex(idx)

        form.addRow("填充颜色:", self.btn_fill)
        form.addRow("边线颜色:", self.btn_stroke)
        form.addRow("填充透明度:", self.opacity_spin)
        form.addRow("线宽 (px):", self.width_spin)
        form.addRow("点半径 (px):", self.point_spin)
        form.addRow("标注字段:", self.label_combo)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _pick_fill(self) -> None:
        c = QColorDialog.getColor(QColor(self._fill), self, "选择填充色")
        if c.isValid():
            self._fill = c.name()
            self.btn_fill.setText(self._fill)

    def _pick_stroke(self) -> None:
        c = QColorDialog.getColor(QColor(self._stroke), self, "选择边线色")
        if c.isValid():
            self._stroke = c.name()
            self.btn_stroke.setText(self._stroke)

    def build_style(self) -> LayerStyle:
        return LayerStyle(
            fill_color=self._fill,
            fill_opacity=self.opacity_spin.value(),
            stroke_color=self._stroke,
            stroke_width=self.width_spin.value(),
            point_radius=self.point_spin.value(),
            label_field=self.label_combo.currentData(),
        )
