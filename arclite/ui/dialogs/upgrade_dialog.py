"""MDB -> GDB/GPKG lossless upgrade configuration dialog."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class UpgradeDialog(QDialog):
    """Configures target format (.gdb / .gpkg), output path, and layers to migrate."""

    def __init__(self, layer_names: list[str], source_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("一键无损升级 / 转换整库")
        self.resize(520, 420)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem("File Geodatabase (.gdb)", "gdb")
        self.fmt_combo.addItem("GeoPackage (.gpkg)", "gpkg")

        src = Path(source_path)
        self.out_edit = QLineEdit(str(src.with_suffix(".gdb")))
        btn_browse = QPushButton("选择...")
        btn_browse.clicked.connect(self._browse)
        out_row = QHBoxLayout()
        out_row.addWidget(self.out_edit, 1)
        out_row.addWidget(btn_browse)

        self.overwrite_chk = QCheckBox("若目标已存在则覆盖")
        self.fmt_combo.currentIndexChanged.connect(self._sync_ext)

        form.addRow("目标格式:", self.fmt_combo)
        form.addRow("输出路径:", out_row)
        form.addRow("", self.overwrite_chk)
        layout.addLayout(form)

        self.layer_list = QListWidget()
        for ln in layer_names:
            it = QListWidgetItem(ln)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            self.layer_list.addItem(it)
        layout.addWidget(self.layer_list, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _sync_ext(self) -> None:
        fmt = self.target_format()
        p = Path(self.out_edit.text().strip() or "upgraded")
        self.out_edit.setText(str(p.with_suffix(f".{fmt}")))

    def _browse(self) -> None:
        fmt = self.target_format()
        if fmt == "gdb":
            chosen = QFileDialog.getExistingDirectory(self, "选择输出父目录")
            if chosen:
                name = Path(self.out_edit.text().strip() or "upgraded.gdb").name
                if not name.lower().endswith(".gdb"):
                    name += ".gdb"
                self.out_edit.setText(str(Path(chosen) / name))
        else:
            chosen, _ = QFileDialog.getSaveFileName(self, "保存 GeoPackage", self.out_edit.text(), "GeoPackage (*.gpkg)")
            if chosen:
                self.out_edit.setText(chosen)

    def target_format(self) -> Literal["gdb", "gpkg"]:
        return self.fmt_combo.currentData()

    def target_path(self) -> Path:
        return Path(self.out_edit.text().strip())

    def overwrite(self) -> bool:
        return self.overwrite_chk.isChecked()

    def selected_layers(self) -> list[str]:
        return [
            self.layer_list.item(i).text()
            for i in range(self.layer_list.count())
            if self.layer_list.item(i).checkState() == Qt.CheckState.Checked
        ]
