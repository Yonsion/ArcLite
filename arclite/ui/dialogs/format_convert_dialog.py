"""统一矢量格式转换配置弹窗（支持 GDB / MDB / Shapefile / GPKG 互转及免打开磁盘文件批处理）。"""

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
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from arclite.core.arcgis_locator import detect_arcgis10_python
from arclite.core.format_converter import (
    ConversionInputItem,
    ConversionOptions,
    SourceLayerCandidate,
    TargetFormat,
    inspect_conversion_sources,
)


class FormatConvertDialog(QDialog):
    """统一矢量格式转换配置窗口。

    用途：
        同时支持“已挂载数据源/单图层直转”与“免打开直接选择磁盘文件/文件夹批量互转”两种模式，
        配置目标格式（GDB / MDB / SHP / GPKG）、覆盖策略、Shapefile 编码、目标要素数据集
        以及 MDB 双引擎写入选项。
    用法：
        - 已挂载模式：传入 `mounted_source_path` 与 `mounted_layers`（及可选 `preselected_layers`）。
        - 磁盘批处理模式：不传 `mounted_source_path`，由用户在界面中添加 GDB / MDB / SHP / 文件夹。
    """

    def __init__(
        self,
        *,
        mounted_source_path: str | None = None,
        mounted_layers: list[str] | None = None,
        preselected_layers: list[str] | None = None,
        default_target_format: TargetFormat | None = None,
        arcgis_python_path: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._is_mounted_mode = bool(mounted_source_path and mounted_layers is not None)
        self._mounted_source_path = mounted_source_path or ""
        self._disk_candidates: list[SourceLayerCandidate] = []
        self._disk_keys: set[tuple[str, str]] = set()

        self.setWindowTitle("矢量格式转换 (GDB / MDB / Shapefile / GPKG)")
        self.resize(640, 560)

        root = QVBoxLayout(self)
        root.setSpacing(8)

        # 1. 源数据区域
        src_group = QGroupBox("1. 源数据与待转换图层")
        src_lay = QVBoxLayout(src_group)
        if self._is_mounted_mode:
            src_lay.addWidget(QLabel(f"当前数据源: {self._mounted_source_path}"))
        else:
            btn_row = QHBoxLayout()
            self.btn_add_gdb = QPushButton("添加 GDB 文件夹...")
            self.btn_add_files = QPushButton("添加 MDB / SHP / GPKG...")
            self.btn_add_shp_dir = QPushButton("添加 SHP 文件夹...")
            self.btn_clear_src = QPushButton("清空")
            self.btn_add_gdb.clicked.connect(self._browse_add_gdb)
            self.btn_add_files.clicked.connect(self._browse_add_files)
            self.btn_add_shp_dir.clicked.connect(self._browse_add_shp_dir)
            self.btn_clear_src.clicked.connect(self._clear_disk_sources)
            for b in (self.btn_add_gdb, self.btn_add_files, self.btn_add_shp_dir, self.btn_clear_src):
                btn_row.addWidget(b)
            btn_row.addStretch()
            src_lay.addLayout(btn_row)

        sel_bar = QHBoxLayout()
        self.btn_sel_all = QPushButton("全选")
        self.btn_sel_none = QPushButton("全不选")
        self.btn_sel_all.clicked.connect(lambda: self._set_all_checked(True))
        self.btn_sel_none.clicked.connect(lambda: self._set_all_checked(False))
        sel_bar.addWidget(self.btn_sel_all)
        sel_bar.addWidget(self.btn_sel_none)
        sel_bar.addStretch()
        self.lbl_layer_hint = QLabel("勾选需要转换的图层或属性表（严格预检，不静默改名或截断字段）")
        self.lbl_layer_hint.setStyleSheet("color: #64748B;")
        sel_bar.addWidget(self.lbl_layer_hint)
        src_lay.addLayout(sel_bar)

        self.layer_list = QListWidget()
        self.layer_list.itemChanged.connect(lambda _: self._sync_output_controls())
        src_lay.addWidget(self.layer_list, 1)
        root.addWidget(src_group, 1)

        if self._is_mounted_mode:
            pre_set = set(preselected_layers) if preselected_layers is not None else set(mounted_layers or [])
            for lname in mounted_layers or []:
                it = QListWidgetItem(lname)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked if lname in pre_set else Qt.CheckState.Unchecked)
                it.setData(Qt.ItemDataRole.UserRole, lname)
                self.layer_list.addItem(it)

        # 2. 目标格式与路径区域
        dst_group = QGroupBox("2. 目标格式与输出设置")
        form = QFormLayout(dst_group)

        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem("File Geodatabase (.gdb)", "gdb")
        self.fmt_combo.addItem("Personal Geodatabase (.mdb)", "mdb")
        self.fmt_combo.addItem("Shapefile (.shp)", "shp")
        self.fmt_combo.addItem("GeoPackage (.gpkg)", "gpkg")

        init_fmt = default_target_format or self._infer_default_target_format()
        fmt_idx = self.fmt_combo.findData(init_fmt)
        if fmt_idx >= 0:
            self.fmt_combo.setCurrentIndex(fmt_idx)

        self.out_edit = QLineEdit(self._suggest_default_output_path(init_fmt))
        btn_browse_out = QPushButton("浏览...")
        btn_browse_out.clicked.connect(self._browse_output)
        out_row = QHBoxLayout()
        out_row.addWidget(self.out_edit, 1)
        out_row.addWidget(btn_browse_out)

        self.overwrite_chk = QCheckBox("若目标已存在则原子覆盖（失败自动保留原文件）")
        self.dataset_edit = QLineEdit()
        self.dataset_edit.setPlaceholderText("可选：多 SHP 合并时指定统一要素数据集名，留空则保留原分组/放根目录")

        self.shp_encoding_combo = QComboBox()
        self.shp_encoding_combo.addItem("UTF-8（默认，自动生成 .cpg）", "UTF-8")
        self.shp_encoding_combo.addItem("GB18030（兼容老版本 ArcMap）", "GB18030")
        self._lbl_shp_enc = QLabel("SHP 编码:")
        self._lbl_dataset = QLabel("目标要素数据集:")

        form.addRow("目标格式:", self.fmt_combo)
        form.addRow("输出路径:", out_row)
        form.addRow("", self.overwrite_chk)
        form.addRow(self._lbl_dataset, self.dataset_edit)
        form.addRow(self._lbl_shp_enc, self.shp_encoding_combo)
        root.addWidget(dst_group)

        # 3. MDB 写入引擎区域（仅目标为 .mdb 时显示）
        self.mdb_group = QGroupBox("3. MDB 写入引擎设置")
        mdb_form = QFormLayout(self.mdb_group)
        self.mdb_mode_combo = QComboBox()
        self.mdb_mode_combo.addItem("自动（优先本机 ArcMap 10.x，缺失自动回退免 ArcGIS）", "auto")
        self.mdb_mode_combo.addItem("仅使用本机 ArcMap 10.x (arcpy)", "arcpy")
        self.mdb_mode_combo.addItem("仅使用免 ArcGIS 模板引擎 (pyodbc)", "pyodbc")

        self.arcpy_edit = QLineEdit(arcgis_python_path)
        self.arcpy_edit.setPlaceholderText("留空自动探测本机 ArcGIS 10.x 32 位 python.exe")
        btn_browse_py = QPushButton("指定...")
        btn_browse_py.clicked.connect(self._browse_arcpy_python)
        py_row = QHBoxLayout()
        py_row.addWidget(self.arcpy_edit, 1)
        py_row.addWidget(btn_browse_py)

        self.lbl_arcpy_status = QLabel("")
        self.lbl_arcpy_status.setWordWrap(True)

        mdb_form.addRow("写入引擎:", self.mdb_mode_combo)
        mdb_form.addRow("ArcGIS 10.x Python:", py_row)
        mdb_form.addRow("环境探测:", self.lbl_arcpy_status)
        root.addWidget(self.mdb_group)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("开始转换")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.fmt_combo.currentIndexChanged.connect(self._on_format_changed)
        self.arcpy_edit.textChanged.connect(self._refresh_arcpy_status)
        self._refresh_arcpy_status()
        self._sync_output_controls()

    def _infer_default_target_format(self) -> TargetFormat:
        """根据源路径类型智能推荐默认目标格式。

        返回：
            TargetFormat: 推荐目标格式标识。
        """
        low = self._mounted_source_path.lower()
        if low.endswith(".mdb") or low.endswith(".shp"):
            return "gdb"
        if low.endswith(".gdb"):
            return "shp"
        return "gdb"

    def _suggest_default_output_path(self, fmt: TargetFormat) -> str:
        """生成默认输出文件或目录路径建议。

        参数：
            fmt (TargetFormat): 目标格式。

        返回：
            str: 建议输出路径文本。
        """
        if self._mounted_source_path:
            base = Path(self._mounted_source_path)
            stem = base.stem
            parent = base.parent
        else:
            parent = Path.home()
            stem = "converted"

        if fmt == "shp":
            checked = self._checked_count()
            if checked == 1:
                only_name = self._first_checked_layer_name() or stem
                return str(parent / f"{only_name}.shp")
            return str(parent / f"{stem}_shp")
        return str(parent / f"{stem}_converted.{fmt}")

    def _checked_count(self) -> int:
        """统计当前勾选的图层数量。

        返回：
            int: 已勾选条目数。
        """
        return sum(
            1
            for i in range(self.layer_list.count())
            if self.layer_list.item(i).checkState() == Qt.CheckState.Checked
        )

    def _first_checked_layer_name(self) -> str | None:
        """获取首个被勾选图层的名称。

        返回：
            str | None: 图层名，无勾选时返回 None。
        """
        for i in range(self.layer_list.count()):
            it = self.layer_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                data = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(data, SourceLayerCandidate):
                    return data.layer_name
                if isinstance(data, str):
                    return data
        return None

    def _set_all_checked(self, checked: bool) -> None:
        """批量勾选或取消勾选列表中所有图层项。

        参数：
            checked (bool): True 为全选，False 为全不选。

        返回：
            None
        """
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.layer_list.count()):
            self.layer_list.item(i).setCheckState(state)

    def add_disk_paths(self, paths: list[Path]) -> None:
        """扫描并向磁盘批处理模式列表追加源路径（支持 GDB/MDB/SHP/GPKG/文件夹）。

        参数：
            paths (list[Path]): 源文件或文件夹路径列表。

        返回：
            None
        """
        cands = inspect_conversion_sources(paths)
        for cand in cands:
            key = (str(cand.source_path.resolve()).lower(), cand.layer_name.lower())
            if key in self._disk_keys:
                continue
            self._disk_keys.add(key)
            self._disk_candidates.append(cand)
            ds_tag = f" [{cand.dataset_name}]" if cand.dataset_name else ""
            label = f"{cand.display_name}{ds_tag}  ({cand.geometry_kind.value}, {cand.feature_count} 条, {cand.crs_name})"
            it = QListWidgetItem(label)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            it.setData(Qt.ItemDataRole.UserRole, cand)
            self.layer_list.addItem(it)

        if cands and not self._mounted_source_path:
            first_parent = cands[0].source_path.parent
            fmt = self.target_format()
            if not self.out_edit.text().strip() or Path(self.out_edit.text().strip()).parent == Path.home():
                if fmt == "shp":
                    self.out_edit.setText(str(first_parent / "exported_shp"))
                else:
                    self.out_edit.setText(str(first_parent / f"converted.{fmt}"))
        self._sync_output_controls()

    def _clear_disk_sources(self) -> None:
        """清空磁盘模式下已添加的全部源图层。"""
        self._disk_candidates.clear()
        self._disk_keys.clear()
        self.layer_list.clear()
        self._sync_output_controls()

    def _browse_add_gdb(self) -> None:
        """弹出目录选择框添加 File Geodatabase (.gdb) 文件夹。"""
        folder = QFileDialog.getExistingDirectory(self, "选择 File Geodatabase (.gdb) 文件夹")
        if folder:
            try:
                self.add_disk_paths([Path(folder)])
            except Exception as exc:
                QMessageBox.warning(self, "扫描数据源失败", str(exc))

    def _browse_add_files(self) -> None:
        """弹出多选文件框添加 MDB / SHP / GPKG / GeoJSON 文件。"""
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择源文件（可多选 Shapefile）",
            "",
            "GIS 数据 (*.mdb *.shp *.gpkg *.geojson *.json)",
        )
        if files:
            try:
                self.add_disk_paths([Path(f) for f in files])
            except Exception as exc:
                QMessageBox.warning(self, "扫描源文件失败", str(exc))

    def _browse_add_shp_dir(self) -> None:
        """弹出目录选择框递归扫描文件夹下的全部 Shapefile。"""
        folder = QFileDialog.getExistingDirectory(self, "选择包含 Shapefile 的文件夹")
        if folder:
            try:
                self.add_disk_paths([Path(folder)])
            except Exception as exc:
                QMessageBox.warning(self, "扫描文件夹失败", str(exc))

    def _browse_arcpy_python(self) -> None:
        """手动选择本机 ArcGIS 10.x 32 位 python.exe 路径。"""
        fp, _ = QFileDialog.getOpenFileName(
            self,
            "选择 ArcGIS 10.x Python 解释器 (python.exe)",
            self.arcpy_edit.text().strip() or r"C:\Python27",
            "Python (python.exe)",
        )
        if fp:
            self.arcpy_edit.setText(fp)

    def _refresh_arcpy_status(self) -> None:
        """实时检测并刷新本机 ArcGIS 10.x 环境状态提示文本。"""
        custom = self.arcpy_edit.text().strip() or None
        info = detect_arcgis10_python(custom)
        if info is not None:
            self.lbl_arcpy_status.setStyleSheet("color: #15803D;")
            self.lbl_arcpy_status.setText(f"已就绪：ArcGIS {info.version} ({info.source}) -> {info.python_exe}")
        elif custom:
            self.lbl_arcpy_status.setStyleSheet("color: #B91C1C;")
            self.lbl_arcpy_status.setText("自定义路径无效或为 64 位解释器（MDB 需 32 位 ArcGIS 10.x Python）。")
        else:
            self.lbl_arcpy_status.setStyleSheet("color: #B45309;")
            self.lbl_arcpy_status.setText("未检测到本机 ArcGIS 10.x，自动模式下将使用内置模板 + pyodbc 免 ArcGIS 写入。")

    def _on_format_changed(self) -> None:
        """响应目标格式切换，自动调整默认输出扩展名与关联配置项可见性。"""
        fmt = self.target_format()
        cur_txt = self.out_edit.text().strip()
        if cur_txt:
            p = Path(cur_txt)
            if fmt == "shp":
                if self._checked_count() == 1:
                    only_name = self._first_checked_layer_name() or p.stem
                    self.out_edit.setText(str(p.parent / f"{only_name}.shp"))
                else:
                    self.out_edit.setText(str(p.parent / f"{p.stem}_shp"))
            else:
                base_stem = p.stem if p.suffix else p.name
                self.out_edit.setText(str(p.parent / f"{base_stem}.{fmt}"))
        self._sync_output_controls()

    def _sync_output_controls(self) -> None:
        """按当前目标格式同步各配置控件的显示/启用状态。"""
        fmt = self.target_format()
        is_shp = fmt == "shp"
        is_mdb = fmt == "mdb"
        is_db_with_ds = fmt in ("gdb", "mdb")

        self._lbl_shp_enc.setVisible(is_shp)
        self.shp_encoding_combo.setVisible(is_shp)
        self._lbl_dataset.setVisible(is_db_with_ds)
        self.dataset_edit.setVisible(is_db_with_ds)
        self.mdb_group.setVisible(is_mdb)

    def _browse_output(self) -> None:
        """按目标格式弹出对应的文件保存框或目录选择框。"""
        fmt = self.target_format()
        cur = self.out_edit.text().strip()
        if fmt == "gdb":
            chosen = QFileDialog.getExistingDirectory(self, "选择输出父目录")
            if chosen:
                name = Path(cur or "converted.gdb").name
                if not name.lower().endswith(".gdb"):
                    name = Path(name).stem + ".gdb"
                self.out_edit.setText(str(Path(chosen) / name))
        elif fmt == "shp":
            if self._checked_count() == 1:
                fp, _ = QFileDialog.getSaveFileName(self, "保存 Shapefile", cur, "Shapefile (*.shp)")
                if fp:
                    self.out_edit.setText(fp)
            else:
                chosen = QFileDialog.getExistingDirectory(self, "选择 Shapefile 批量输出目录")
                if chosen:
                    self.out_edit.setText(chosen)
        elif fmt == "mdb":
            fp, _ = QFileDialog.getSaveFileName(self, "保存 Personal Geodatabase", cur, "Personal Geodatabase (*.mdb)")
            if fp:
                self.out_edit.setText(fp)
        else:
            fp, _ = QFileDialog.getSaveFileName(self, "保存 GeoPackage", cur, "GeoPackage (*.gpkg)")
            if fp:
                self.out_edit.setText(fp)

    def _on_accept(self) -> None:
        """提交前校验基础表单完整性（至少勾选一个图层且输出路径非空）。"""
        if self._checked_count() == 0:
            QMessageBox.warning(self, "未选择图层", "请至少勾选一个需要转换的图层或属性表。")
            return
        if not self.out_edit.text().strip():
            QMessageBox.warning(self, "缺少输出路径", "请指定转换后的输出文件或目录路径。")
            return
        self.accept()

    def is_mounted_mode(self) -> bool:
        """返回当前窗口是否处于已挂载数据源直转模式。

        返回：
            bool: True 表示操作已挂载数据源，False 表示磁盘免打开模式。
        """
        return self._is_mounted_mode

    def target_format(self) -> TargetFormat:
        """获取当前选中的目标格式标识。

        返回：
            TargetFormat: `"gdb"`、`"mdb"`、`"shp"` 或 `"gpkg"`。
        """
        return self.fmt_combo.currentData()

    def target_path(self) -> Path:
        """获取用户填写的目标输出路径。

        返回：
            Path: 输出文件或目录路径对象。
        """
        return Path(self.out_edit.text().strip())

    def custom_arcgis_python(self) -> str:
        """获取用户自定义的 ArcGIS 10.x Python 解释器路径文本。

        返回：
            str: 自定义路径，留空返回 `""`。
        """
        return self.arcpy_edit.text().strip()

    def selected_mounted_layers(self) -> list[str]:
        """在已挂载模式下返回被勾选的图层名称列表。

        返回：
            list[str]: 勾选的图层/表名称列表。
        """
        res: list[str] = []
        for i in range(self.layer_list.count()):
            it = self.layer_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                data = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(data, str):
                    res.append(data)
        return res

    def selected_disk_items(self) -> list[ConversionInputItem]:
        """在磁盘免打开模式下返回被勾选的转换输入任务项列表。

        返回：
            list[ConversionInputItem]: 勾选的磁盘源图层转换项列表。
        """
        items: list[ConversionInputItem] = []
        for i in range(self.layer_list.count()):
            it = self.layer_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                cand = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(cand, SourceLayerCandidate):
                    items.append(
                        ConversionInputItem(
                            source_path=cand.source_path,
                            layer_name=cand.layer_name,
                        )
                    )
        return items

    def build_options(self) -> ConversionOptions:
        """根据当前表单控件构造 `ConversionOptions` 对象。

        返回：
            ConversionOptions: 格式转换执行配置选项。
        """
        ds_name = self.dataset_edit.text().strip() or None
        fmt = self.target_format()
        enc: Literal["UTF-8", "GB18030"] = self.shp_encoding_combo.currentData()
        mdb_mode: Literal["auto", "arcpy", "pyodbc"] = self.mdb_mode_combo.currentData()
        return ConversionOptions(
            target_format=fmt,
            overwrite=self.overwrite_chk.isChecked(),
            shp_encoding=enc,
            mdb_engine_mode=mdb_mode,
            arcgis_python_path=self.custom_arcgis_python() or None,
            target_dataset=ds_name if fmt in ("gdb", "mdb") else None,
        )
