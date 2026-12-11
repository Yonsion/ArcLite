"""Multi-format data export dialog (XLSX, CSV, GeoJSON, GPKG)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from arclite.core.data_exporter import ExportScope


class ExportDialog(QDialog):
    """Configures export format, scope, output path, and optional geometry summary."""

    def __init__(
        self,
        layer_name: str,
        has_filter: bool,
        selected_count: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._layer_name = layer_name
        self.setWindowTitle(f"导出数据 - {layer_name}")
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem("Excel 工作簿 (.xlsx)", "xlsx")
        self.fmt_combo.addItem("CSV 表格 (.csv UTF-8-SIG)", "csv")
        self.fmt_combo.addItem("Shapefile (.shp)", "shp")
        self.fmt_combo.addItem("File Geodatabase (.gdb)", "gdb")
        self.fmt_combo.addItem("Personal Geodatabase (.mdb)", "mdb")
        self.fmt_combo.addItem("GeoPackage (.gpkg)", "gpkg")
        self.fmt_combo.addItem("GeoJSON (.geojson WGS84)", "geojson")

        self.scope_combo = QComboBox()
        self.scope_combo.addItem("全部记录", ExportScope.ALL)
        if has_filter:
            self.scope_combo.addItem("当前 SQL 筛选结果", ExportScope.FILTERED)
        if selected_count > 0:
            self.scope_combo.addItem(f"当前选中记录 ({selected_count} 条)", ExportScope.SELECTED)

        self.out_edit = QLineEdit(str(Path.home() / f"{layer_name}.xlsx"))
        btn_browse = QPushButton("浏览...")
        btn_browse.clicked.connect(self._browse)
        out_row = QHBoxLayout()
        out_row.addWidget(self.out_edit, 1)
        out_row.addWidget(btn_browse)

        self.shp_enc_combo = QComboBox()
        self.shp_enc_combo.addItem("UTF-8（默认，附 .cpg）", "UTF-8")
        self.shp_enc_combo.addItem("GB18030（兼容老版本 ArcMap）", "GB18030")
        self._lbl_shp_enc = QLabel("SHP 编码:")

        self.geom_chk = QCheckBox("附加几何面积/长度/WKT 列 (仅 XLSX/CSV)")
        self.fmt_combo.currentIndexChanged.connect(self._sync_ext)

        form.addRow("导出格式:", self.fmt_combo)
        form.addRow("导出范围:", self.scope_combo)
        form.addRow("输出路径:", out_row)
        form.addRow(self._lbl_shp_enc, self.shp_enc_combo)
        form.addRow("", self.geom_chk)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._sync_ext()

    def _sync_ext(self) -> None:
        """切换导出格式时同步输出后缀及格式专属选项可见性。"""
        fmt = self.selected_format()
        p = Path(self.out_edit.text().strip() or f"{self._layer_name}.{fmt}")
        self.out_edit.setText(str(p.with_suffix(f".{fmt}")))
        self.geom_chk.setEnabled(fmt in ("xlsx", "csv"))
        is_shp = fmt == "shp"
        self._lbl_shp_enc.setVisible(is_shp)
        self.shp_enc_combo.setVisible(is_shp)

    def _browse(self) -> None:
        """按目标格式弹出对应的保存对话框或目录选择框。"""
        fmt = self.selected_format()
        if fmt == "gdb":
            chosen = QFileDialog.getExistingDirectory(self, "选择输出父目录")
            if chosen:
                name = Path(self.out_edit.text().strip() or f"{self._layer_name}.gdb").name
                if not name.lower().endswith(".gdb"):
                    name = Path(name).stem + ".gdb"
                self.out_edit.setText(str(Path(chosen) / name))
            return
        fp, _ = QFileDialog.getSaveFileName(self, "导出文件", self.out_edit.text(), f"*.{fmt}")
        if fp:
            self.out_edit.setText(fp)

    def selected_format(self) -> Literal["xlsx", "csv", "geojson", "gpkg", "shp", "gdb", "mdb"]:
        """返回选中的目标导出格式。"""
        return self.fmt_combo.currentData()

    def shp_encoding(self) -> Literal["UTF-8", "GB18030"]:
        """返回 Shapefile 导出字符编码设置。"""
        return self.shp_enc_combo.currentData()

    def selected_scope(self) -> ExportScope:
        return self.scope_combo.currentData()

    def output_path(self) -> Path:
        return Path(self.out_edit.text().strip())

    def include_geom_summary(self) -> bool:
        return self.geom_chk.isEnabled() and self.geom_chk.isChecked()
