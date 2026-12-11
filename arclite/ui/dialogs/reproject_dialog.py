"""单图层与整库批量坐标系转化配置对话框。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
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
from arclite.core.crs_catalog import CrsRecommendation, recommend_cgcs2000_zones
from arclite.core.data_exporter import ExportScope
from arclite.core.models import CrsInfo, GeometryKind, LayerInfo
from arclite.core.reprojector import (
    DatumTransformParams,
    MissingSourceCrsMode,
    preview_transform_point,
)
from arclite.ui.dialogs.crs_picker_dialog import CrsPickerDialog


def _format_crs_label(crs: CrsInfo | None) -> str:
    """将 `CrsInfo` 格式化为简洁可读的单行文本。

    参数：
        crs (CrsInfo | None): 坐标系对象。

    返回：
        str: 格式化后的名称与 EPSG 说明。
    """
    if crs is None:
        return "未定义坐标系"
    tag = f"EPSG:{crs.epsg}" if crs.epsg else "自定义"
    return f"{crs.name} ({tag})"


def _geom_kind_cn(kind: GeometryKind) -> str:
    """将几何类型枚举转换为中文短标签。

    参数：
        kind (GeometryKind): 几何类型枚举。

    返回：
        str: 中文类型标签。
    """
    return {
        GeometryKind.NONE: "纯表",
        GeometryKind.POINT: "点",
        GeometryKind.MULTIPOINT: "多点",
        GeometryKind.LINESTRING: "线",
        GeometryKind.POLYGON: "面",
    }.get(kind, "空间")


class ReprojectDialog(QDialog):
    """坐标系转化配置对话框（同时支持单图层模式与整库批量模式）。

    用途：
        让用户确认或覆盖源坐标系、通过分层选择器选取目标坐标系（含智能分带推荐与实时试算预览）、
        可选配置七参数/三参数 Helmert 转换，并设置输出范围、格式与路径。
    用法：
        - 单图层模式：`ReprojectDialog("layer", source_path=..., layer_info=..., has_filter=..., selected_count=...)`
        - 整库模式：`ReprojectDialog("datasource", source_path=..., layer_infos=...)`
    """

    def __init__(
        self,
        mode: Literal["layer", "datasource"],
        source_path: str,
        layer_info: LayerInfo | None = None,
        layer_infos: list[LayerInfo] | None = None,
        has_filter: bool = False,
        selected_count: int = 0,
        recent_crs: list[dict[str, Any]] | None = None,
        workspace_layers: list[tuple[str, CrsInfo]] | None = None,
        arcgis_python_path: str = "",
        parent: QWidget | None = None,
    ) -> None:
        """初始化坐标系转化配置对话框。

        参数：
            mode (Literal["layer", "datasource"]): 弹窗工作模式，`"layer"` 为单图层，`"datasource"` 为整库批量。
            source_path (str): 源数据源路径。
            layer_info (LayerInfo | None): 单图层模式下的目标图层元数据。
            layer_infos (list[LayerInfo] | None): 整库模式下的全部图层元数据列表。
            has_filter (bool): 单图层当前是否激活 SQL 筛选。
            selected_count (int): 单图层当前选中要素数。
            recent_crs (list[dict[str, Any]] | None): 历史最近使用的坐标系列表。
            workspace_layers (list[tuple[str, CrsInfo]] | None): 当前工作区已打开的带坐标系图层列表。
            parent (QWidget | None): 父级窗口组件。

        返回：
            None
        """
        super().__init__(parent)
        self._mode = mode
        self._source_path = source_path
        self._layer_info = layer_info
        self._layer_infos = list(layer_infos or ([] if layer_info is None else [layer_info]))
        self._recent_crs = list(recent_crs or [])
        self._workspace_layers = list(workspace_layers or [])
        self._arcgis_python_path = arcgis_python_path or ""

        self._target_crs: CrsInfo | None = None
        self._src_override_crs: CrsInfo | None = None
        self._default_src_crs: CrsInfo | None = None
        self._recommendations: list[CrsRecommendation] = []
        self._out_path_edited = False

        if mode == "layer" and layer_info is not None:
            self.setWindowTitle(f"坐标系转化 - {layer_info.name}")
            self.resize(620, 620)
        else:
            self.setWindowTitle(f"批量坐标系转化 - {Path(source_path).name}")
            self.resize(660, 680)

        root = QVBoxLayout(self)
        root.addWidget(self._build_source_group())
        root.addWidget(self._build_target_group())
        root.addWidget(self._build_datum_group())
        root.addWidget(self._build_output_group(has_filter, selected_count))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.btn_start = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.btn_start.setText("开始转化")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._refresh_recommendations()
        self._refresh_preview()

    def _build_source_group(self) -> QGroupBox:
        """构建源数据与源坐标系配置分组框。

        返回：
            QGroupBox: 源数据配置区域。
        """
        grp = QGroupBox("源数据与源坐标系")
        lay = QVBoxLayout(grp)

        if self._mode == "layer" and self._layer_info is not None:
            src_crs = self._layer_info.crs
            self.lbl_detected_src = QLabel()
            if src_crs is None:
                self.lbl_detected_src.setText("当前识别源坐标系: 未定义（缺失空间参考，请下方手动指定）")
                self.lbl_detected_src.setStyleSheet("color: #D97706; font-weight: 600;")
            else:
                self.lbl_detected_src.setText(f"当前识别源坐标系: {_format_crs_label(src_crs)}")
            lay.addWidget(self.lbl_detected_src)

            ov_row = QHBoxLayout()
            self.chk_override_src = QCheckBox("手动指定 / 覆盖源坐标系:")
            self.src_crs_edit = QLineEdit()
            self.src_crs_edit.setReadOnly(True)
            self.src_crs_edit.setPlaceholderText("未选择源坐标系...")
            self.btn_pick_src = QPushButton("选择源坐标系...")
            self.btn_pick_src.clicked.connect(self._pick_source_override_crs)
            ov_row.addWidget(self.chk_override_src)
            ov_row.addWidget(self.src_crs_edit, 1)
            ov_row.addWidget(self.btn_pick_src)
            lay.addLayout(ov_row)

            self.chk_override_src.toggled.connect(self._sync_src_override_enabled)
            if src_crs is None:
                self.chk_override_src.setChecked(True)
            self._sync_src_override_enabled(self.chk_override_src.isChecked())
            return grp

        # 整库批量模式
        top_row = QHBoxLayout()
        top_row.addWidget(QLabel(f"共检测到 {len(self._layer_infos)} 个图层/表（纯属性表将自动无损保留）:"))
        top_row.addStretch()
        btn_all = QPushButton("全选")
        btn_none = QPushButton("全不选")
        btn_all.clicked.connect(lambda: self._set_all_layers_checked(True))
        btn_none.clicked.connect(lambda: self._set_all_layers_checked(False))
        top_row.addWidget(btn_all)
        top_row.addWidget(btn_none)
        lay.addLayout(top_row)

        self.layer_list = QListWidget()
        self.layer_list.setMaximumHeight(145)
        for info in self._layer_infos:
            kind_cn = _geom_kind_cn(info.geometry_kind)
            if info.geometry_kind == GeometryKind.NONE:
                text = f"{info.name}  [纯属性表]"
            else:
                text = f"{info.name}  [{kind_cn} · {_format_crs_label(info.crs)}]"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, info.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.layer_list.addItem(item)
        lay.addWidget(self.layer_list)

        miss_row = QHBoxLayout()
        miss_row.addWidget(QLabel("缺失源 CRS 图层:"))
        self.missing_mode_combo = QComboBox()
        self.missing_mode_combo.addItem("跳过无坐标系图层", MissingSourceCrsMode.SKIP)
        self.missing_mode_combo.addItem("使用统一默认源坐标系", MissingSourceCrsMode.USE_DEFAULT)
        self.default_src_edit = QLineEdit()
        self.default_src_edit.setReadOnly(True)
        self.default_src_edit.setPlaceholderText("选择默认源坐标系...")
        self.btn_pick_default_src = QPushButton("选择...")
        self.btn_pick_default_src.clicked.connect(self._pick_default_source_crs)
        miss_row.addWidget(self.missing_mode_combo)
        miss_row.addWidget(self.default_src_edit, 1)
        miss_row.addWidget(self.btn_pick_default_src)
        lay.addLayout(miss_row)

        self.missing_mode_combo.currentIndexChanged.connect(self._sync_missing_mode_enabled)
        self._sync_missing_mode_enabled()

        ov_all_row = QHBoxLayout()
        self.chk_override_all_src = QCheckBox("强制覆盖全部空间图层的源 CRS:")
        self.src_crs_edit = QLineEdit()
        self.src_crs_edit.setReadOnly(True)
        self.src_crs_edit.setPlaceholderText("可选，仅在原库坐标定义写错时启用")
        self.btn_pick_src = QPushButton("选择...")
        self.btn_pick_src.clicked.connect(self._pick_source_override_crs)
        ov_all_row.addWidget(self.chk_override_all_src)
        ov_all_row.addWidget(self.src_crs_edit, 1)
        ov_all_row.addWidget(self.btn_pick_src)
        lay.addLayout(ov_all_row)
        self.chk_override_all_src.toggled.connect(self._sync_src_override_enabled)
        self._sync_src_override_enabled(False)
        return grp

    def _build_target_group(self) -> QGroupBox:
        """构建目标坐标系选择、智能推荐与试算预览分组框。

        返回：
            QGroupBox: 目标坐标系区域。
        """
        grp = QGroupBox("目标坐标系与试算预览")
        lay = QVBoxLayout(grp)

        self.rec_hint_label = QLabel()
        self.rec_hint_label.setWordWrap(True)
        self.rec_hint_label.setStyleSheet("color: #D97706;")
        self.rec_hint_label.setVisible(False)
        lay.addWidget(self.rec_hint_label)

        self.rec_row = QHBoxLayout()
        lay.addLayout(self.rec_row)

        tgt_row = QHBoxLayout()
        tgt_row.addWidget(QLabel("目标坐标系:"))
        self.target_crs_edit = QLineEdit()
        self.target_crs_edit.setReadOnly(True)
        self.target_crs_edit.setPlaceholderText("请选择目标坐标系（支持预设 / 离线 EPSG 搜索 / PRJ / 自定义高斯）...")
        self.btn_pick_target = QPushButton("选择坐标系...")
        self.btn_pick_target.clicked.connect(self._pick_target_crs)
        tgt_row.addWidget(self.target_crs_edit, 1)
        tgt_row.addWidget(self.btn_pick_target)
        lay.addLayout(tgt_row)

        self.lbl_preview = QLabel("坐标试算预览: 请先选择目标坐标系")
        self.lbl_preview.setWordWrap(True)
        lay.addWidget(self.lbl_preview)
        return grp

    def _build_datum_group(self) -> QGroupBox:
        """构建可折叠的三参数/七参数 Helmert 高级参数分组框。

        返回：
            QGroupBox: 高级转换参数区域。
        """
        self.grp_datum = QGroupBox("高级转换参数（三参数 / 七参数 Helmert，跨基准面精确转换时启用）")
        self.grp_datum.setCheckable(True)
        self.grp_datum.setChecked(False)
        outer = QVBoxLayout(self.grp_datum)

        self.datum_body = QWidget()
        grid = QGridLayout(self.datum_body)
        grid.setContentsMargins(0, 4, 0, 0)

        def _make_spin(rng: float, dec: int, suffix: str) -> QDoubleSpinBox:
            sp = QDoubleSpinBox()
            sp.setRange(-rng, rng)
            sp.setDecimals(dec)
            sp.setSuffix(suffix)
            sp.valueChanged.connect(self._refresh_preview)
            return sp

        self.sp_dx = _make_spin(10000.0, 4, " m")
        self.sp_dy = _make_spin(10000.0, 4, " m")
        self.sp_dz = _make_spin(10000.0, 4, " m")
        self.sp_rx = _make_spin(3600.0, 6, ' "')
        self.sp_ry = _make_spin(3600.0, 6, ' "')
        self.sp_rz = _make_spin(3600.0, 6, ' "')
        self.sp_ds = _make_spin(1000.0, 6, " ppm")

        grid.addWidget(QLabel("ΔX (m):"), 0, 0)
        grid.addWidget(self.sp_dx, 0, 1)
        grid.addWidget(QLabel("ΔY (m):"), 0, 2)
        grid.addWidget(self.sp_dy, 0, 3)
        grid.addWidget(QLabel("ΔZ (m):"), 0, 4)
        grid.addWidget(self.sp_dz, 0, 5)

        grid.addWidget(QLabel('Rx ("):'), 1, 0)
        grid.addWidget(self.sp_rx, 1, 1)
        grid.addWidget(QLabel('Ry ("):'), 1, 2)
        grid.addWidget(self.sp_ry, 1, 3)
        grid.addWidget(QLabel('Rz ("):'), 1, 4)
        grid.addWidget(self.sp_rz, 1, 5)

        grid.addWidget(QLabel("尺度 dS (ppm):"), 2, 0)
        grid.addWidget(self.sp_ds, 2, 1)
        grid.addWidget(QLabel("旋转约定:"), 2, 2)
        self.convention_combo = QComboBox()
        self.convention_combo.addItem("位置矢量 (Position Vector / 布尔莎)", "position_vector")
        self.convention_combo.addItem("坐标框架 (Coordinate Frame)", "coordinate_frame")
        self.convention_combo.currentIndexChanged.connect(self._refresh_preview)
        grid.addWidget(self.convention_combo, 2, 3, 1, 2)

        btn_reset = QPushButton("归零")
        btn_reset.clicked.connect(self._reset_datum_params)
        grid.addWidget(btn_reset, 2, 5)

        outer.addWidget(self.datum_body)
        self.datum_body.setVisible(False)
        self.grp_datum.toggled.connect(self._on_datum_toggled)
        return self.grp_datum

    def _build_output_group(self, has_filter: bool, selected_count: int) -> QGroupBox:
        """构建转换范围、输出格式与输出路径分组框。

        参数：
            has_filter (bool): 单图层是否有 SQL 筛选。
            selected_count (int): 单图层选中要素数。

        返回：
            QGroupBox: 输出配置区域。
        """
        grp = QGroupBox("范围与输出")
        form = QFormLayout(grp)

        if self._mode == "layer":
            self.scope_combo = QComboBox()
            self.scope_combo.addItem("全部记录", ExportScope.ALL)
            if has_filter:
                self.scope_combo.addItem("当前 SQL 筛选结果", ExportScope.FILTERED)
            if selected_count > 0:
                self.scope_combo.addItem(f"当前选中记录 ({selected_count} 条)", ExportScope.SELECTED)
            form.addRow("转换范围:", self.scope_combo)

        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem("File Geodatabase (.gdb)", "gdb")
        self.fmt_combo.addItem("Personal Geodatabase (.mdb)", "mdb")
        self.fmt_combo.addItem("GeoPackage (.gpkg)", "gpkg")
        if self._mode == "layer":
            self.fmt_combo.addItem("Shapefile (.shp)", "shp")
            self.fmt_combo.addItem("GeoJSON (.geojson)", "geojson")
        # 源数据本身为 .mdb 时默认自动预选 .mdb，其余格式默认 .gdb
        if self._source_path.lower().endswith(".mdb"):
            mdb_idx = self.fmt_combo.findData("mdb")
            if mdb_idx >= 0:
                self.fmt_combo.setCurrentIndex(mdb_idx)
        self.fmt_combo.currentIndexChanged.connect(self._on_format_changed)
        form.addRow("输出格式:", self.fmt_combo)

        default_out = self._build_default_output_path()
        self.out_edit = QLineEdit(str(default_out))
        self.out_edit.textEdited.connect(self._on_output_edited)
        btn_browse = QPushButton("浏览...")
        btn_browse.clicked.connect(self._browse_output)
        out_row = QHBoxLayout()
        out_row.addWidget(self.out_edit, 1)
        out_row.addWidget(btn_browse)
        form.addRow("输出路径:", out_row)

        self.lbl_geojson_warn = QLabel("提示：GeoJSON 规范推荐使用 WGS 84 (EPSG:4326)，当前目标坐标系为非 4326。")
        self.lbl_geojson_warn.setStyleSheet("color: #D97706;")
        self.lbl_geojson_warn.setVisible(False)
        form.addRow("", self.lbl_geojson_warn)

        self.lbl_mdb_hint = QLabel("")
        self.lbl_mdb_hint.setWordWrap(True)
        form.addRow("", self.lbl_mdb_hint)
        self._update_mdb_hint()

        self.overwrite_chk = QCheckBox("若目标路径已存在则覆盖")
        form.addRow("", self.overwrite_chk)
        return grp

    def _build_default_output_path(self) -> Path:
        """根据源路径、格式与目标 CRS 生成默认建议输出路径。

        返回：
            Path: 默认输出路径。
        """
        src = Path(self._source_path)
        parent = src.parent if src.parent.exists() else Path.home()
        base_stem = self._layer_info.name if (self._mode == "layer" and self._layer_info) else src.stem
        suffix_tag = f"EPSG{self._target_crs.epsg}" if (self._target_crs and self._target_crs.epsg) else "reprojected"
        fmt = self.fmt_combo.currentData() if hasattr(self, "fmt_combo") else "gdb"
        return parent / f"{base_stem}_{suffix_tag}.{fmt}"

    def _set_all_layers_checked(self, checked: bool) -> None:
        """批量勾选或取消勾选整库图层列表。

        参数：
            checked (bool): True 全选，False 全不选。

        返回：
            None
        """
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.layer_list.count()):
            self.layer_list.item(i).setCheckState(state)

    def _sync_src_override_enabled(self, checked: bool) -> None:
        """同步手动覆盖源坐标系输入框与按钮的启用状态。

        参数：
            checked (bool): 是否勾选覆盖源坐标系。

        返回：
            None
        """
        self.src_crs_edit.setEnabled(checked)
        self.btn_pick_src.setEnabled(checked)
        if hasattr(self, "rec_row"):
            self._refresh_recommendations()
            self._refresh_preview()

    def _sync_missing_mode_enabled(self) -> None:
        """同步整库模式下默认源坐标系选择控件的启用状态。

        返回：
            None
        """
        use_def = self.missing_mode_combo.currentData() == MissingSourceCrsMode.USE_DEFAULT
        self.default_src_edit.setEnabled(use_def)
        self.btn_pick_default_src.setEnabled(use_def)

    def _on_datum_toggled(self, checked: bool) -> None:
        """展开或折叠高级七参数/三参数面板并刷新试算。

        参数：
            checked (bool): 是否启用高级转换参数。

        返回：
            None
        """
        self.datum_body.setVisible(checked)
        self._refresh_preview()

    def _reset_datum_params(self) -> None:
        """将七参数数值全部归零。

        返回：
            None
        """
        for sp in (self.sp_dx, self.sp_dy, self.sp_dz, self.sp_rx, self.sp_ry, self.sp_rz, self.sp_ds):
            sp.setValue(0.0)
        self._refresh_preview()

    def _pick_source_override_crs(self) -> None:
        """弹出坐标系选择器设置手动源坐标系。

        返回：
            None
        """
        dlg = CrsPickerDialog(
            initial_crs=self._src_override_crs,
            recent_crs=self._recent_crs,
            workspace_layers=self._workspace_layers,
            parent=self,
        )
        dlg.setWindowTitle("选择源坐标系")
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_crs() is not None:
            self._src_override_crs = dlg.selected_crs()
            self.src_crs_edit.setText(_format_crs_label(self._src_override_crs))
            self._refresh_recommendations()
            self._refresh_preview()

    def _pick_default_source_crs(self) -> None:
        """弹出坐标系选择器设置缺失图层的统一默认源坐标系。

        返回：
            None
        """
        dlg = CrsPickerDialog(
            initial_crs=self._default_src_crs,
            recent_crs=self._recent_crs,
            workspace_layers=self._workspace_layers,
            parent=self,
        )
        dlg.setWindowTitle("选择默认源坐标系")
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_crs() is not None:
            self._default_src_crs = dlg.selected_crs()
            self.default_src_edit.setText(_format_crs_label(self._default_src_crs))

    def _pick_target_crs(self) -> None:
        """弹出分层坐标系选择器选取目标坐标系。

        返回：
            None
        """
        dlg = CrsPickerDialog(
            initial_crs=self._target_crs,
            recent_crs=self._recent_crs,
            workspace_layers=self._workspace_layers,
            recommendations=self._recommendations,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_crs() is not None:
            self._apply_target_crs(dlg.selected_crs())

    def _apply_target_crs(self, crs: CrsInfo | None) -> None:
        """应用目标坐标系并同步输出路径建议与试算预览。

        参数：
            crs (CrsInfo | None): 选中的目标坐标系。

        返回：
            None
        """
        self._target_crs = crs
        if crs is not None:
            self.target_crs_edit.setText(_format_crs_label(crs))
            if not self._out_path_edited:
                self.out_edit.setText(str(self._build_default_output_path()))
        self._update_geojson_hint()
        self._refresh_preview()

    def _refresh_recommendations(self) -> None:
        """根据当前有效源坐标系与图层范围刷新智能分带推荐按钮。

        返回：
            None
        """
        while self.rec_row.count():
            item = self.rec_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        sample_layer = self._effective_sample_layer()
        if sample_layer is None:
            self._recommendations = []
            self.rec_hint_label.setVisible(False)
            return

        eff_src = self.source_crs_override() or sample_layer.crs
        recs, hint = recommend_cgcs2000_zones(sample_layer.extent, eff_src)
        self._recommendations = recs
        if hint:
            self.rec_hint_label.setText(hint)
            self.rec_hint_label.setVisible(True)
        else:
            self.rec_hint_label.setVisible(False)

        if recs:
            self.rec_row.addWidget(QLabel("智能推荐:"))
            for rec in recs:
                btn = QPushButton(rec.label)
                btn.setToolTip(rec.reason)
                btn.clicked.connect(lambda _=False, c=rec.crs: self._apply_target_crs(c))
                self.rec_row.addWidget(btn)
            self.rec_row.addStretch()

    def _effective_sample_layer(self) -> LayerInfo | None:
        """获取用于智能推荐与坐标试算的代表性空间图层。

        返回：
            LayerInfo | None: 单图层模式返回自身，整库模式返回首个含范围的空间图层。
        """
        if self._mode == "layer":
            return self._layer_info
        for info in self._layer_infos:
            if info.geometry_kind != GeometryKind.NONE and info.extent is not None:
                return info
        for info in self._layer_infos:
            if info.geometry_kind != GeometryKind.NONE:
                return info
        return None

    def _refresh_preview(self) -> None:
        """使用样本点执行实时坐标试算并更新预览文本。

        返回：
            None
        """
        if self._target_crs is None:
            self.lbl_preview.setText("坐标试算预览: 请先选择目标坐标系")
            self.lbl_preview.setStyleSheet("")
            return

        sample = self._effective_sample_layer()
        eff_src = self.source_crs_override() or (sample.crs if sample else None)
        if eff_src is None:
            self.lbl_preview.setText("坐标试算预览: 缺少源坐标系，无法试算")
            self.lbl_preview.setStyleSheet("color: #D97706;")
            return

        if sample is not None and sample.extent is not None:
            xmin, ymin, xmax, ymax = sample.extent
            sx, sy = (xmin + xmax) * 0.5, (ymin + ymax) * 0.5
        elif eff_src.is_projected:
            sx, sy = 38500000.0, 3400000.0
        else:
            sx, sy = 114.0, 30.0

        try:
            nx, ny = preview_transform_point(sx, sy, eff_src, self._target_crs, datum_params=self.datum_params())
            src_fmt = f"({sx:.3f}, {sy:.3f})" if eff_src.is_projected else f"({sx:.6f}, {sy:.6f})"
            dst_fmt = f"({nx:.3f}, {ny:.3f})" if self._target_crs.is_projected else f"({nx:.6f}, {ny:.6f})"
            self.lbl_preview.setText(f"坐标试算预览: 样本点 {src_fmt}  →  {dst_fmt}")
            self.lbl_preview.setStyleSheet("color: #059669;")
        except Exception as exc:
            self.lbl_preview.setText(f"坐标试算失败: {exc}")
            self.lbl_preview.setStyleSheet("color: #DC2626;")

    def _on_output_edited(self) -> None:
        """标记用户已手动编辑过输出路径。

        返回：
            None
        """
        self._out_path_edited = True

    def _on_format_changed(self) -> None:
        """切换输出格式时同步路径后缀、GeoJSON 提示与 MDB 引擎状态提示。

        返回：
            None
        """
        fmt = self.target_format()
        p = Path(self.out_edit.text().strip() or f"reprojected.{fmt}")
        self.out_edit.setText(str(p.with_suffix(f".{fmt}")))
        self._update_geojson_hint()
        self._update_mdb_hint()

    def _update_mdb_hint(self) -> None:
        """当输出格式为 MDB 时展示当前自动选用的双引擎探测状态。

        返回：
            None
        """
        is_mdb = self.target_format() == "mdb"
        if is_mdb:
            info = detect_arcgis10_python(self._arcgis_python_path or None)
            if info is not None:
                self.lbl_mdb_hint.setStyleSheet("color: #15803D;")
                self.lbl_mdb_hint.setText(
                    f"MDB 写入引擎：自动（已检测到本机 ArcGIS {info.version} arcpy，将原生写入 .mdb）"
                )
            else:
                self.lbl_mdb_hint.setStyleSheet("color: #B45309;")
                self.lbl_mdb_hint.setText(
                    "MDB 写入引擎：自动（未检测到 ArcGIS 10.x，将自动回退内置空白模板 + pyodbc 写入）"
                )
        self.lbl_mdb_hint.setVisible(is_mdb)

    def _update_geojson_hint(self) -> None:
        """当输出格式为 GeoJSON 且目标非 EPSG:4326 时显示兼容性提示。

        返回：
            None
        """
        show = (
            self.target_format() == "geojson"
            and self._target_crs is not None
            and self._target_crs.epsg != 4326
        )
        self.lbl_geojson_warn.setVisible(show)

    def _browse_output(self) -> None:
        """弹出文件或目录选择框设置输出路径。

        返回：
            None
        """
        fmt = self.target_format()
        if fmt == "gdb":
            chosen = QFileDialog.getExistingDirectory(self, "选择输出父目录")
            if chosen:
                name = Path(self.out_edit.text().strip() or "reprojected.gdb").name
                if not name.lower().endswith(".gdb"):
                    name = Path(name).stem + ".gdb"
                self.out_edit.setText(str(Path(chosen) / name))
                self._out_path_edited = True
        else:
            filters = {
                "mdb": "Personal Geodatabase (*.mdb)",
                "gpkg": "GeoPackage (*.gpkg)",
                "shp": "ESRI Shapefile (*.shp)",
                "geojson": "GeoJSON (*.geojson)",
            }
            chosen, _ = QFileDialog.getSaveFileName(self, "选择输出文件", self.out_edit.text(), filters[fmt])
            if chosen:
                self.out_edit.setText(chosen)
                self._out_path_edited = True

    def _on_accept(self) -> None:
        """提交前执行完整表单参数校验。

        返回：
            None
        """
        if self._target_crs is None:
            QMessageBox.warning(self, "缺少目标坐标系", "请先选择目标坐标系。")
            return
        if self._mode == "layer":
            if self._layer_info is not None and self._layer_info.crs is None and self.source_crs_override() is None:
                QMessageBox.warning(self, "缺少源坐标系", "当前图层未识别到源坐标系，请先手动指定源坐标系。")
                return
            if self.chk_override_src.isChecked() and self._src_override_crs is None:
                QMessageBox.warning(self, "未选择源坐标系", "已勾选覆盖源坐标系，请先选择具体的源坐标系。")
                return
        else:
            if not self.selected_layers():
                QMessageBox.warning(self, "未选择图层", "请至少勾选一个要处理的图层或表。")
                return
            if self.missing_crs_mode() == MissingSourceCrsMode.USE_DEFAULT and self.default_source_crs() is None:
                QMessageBox.warning(self, "缺少默认源坐标系", "已选择使用统一默认源坐标系，请先选择默认源坐标系。")
                return
            if self.chk_override_all_src.isChecked() and self._src_override_crs is None:
                QMessageBox.warning(self, "未选择源坐标系", "已勾选覆盖全部空间图层的源坐标系，请先选择源坐标系。")
                return

        if not self.out_edit.text().strip():
            QMessageBox.warning(self, "缺少输出路径", "请指定输出路径。")
            return
        self.accept()

    def target_crs(self) -> CrsInfo | None:
        """获取选定的目标坐标系。

        返回：
            CrsInfo | None: 目标坐标系信息。
        """
        return self._target_crs

    def source_crs_override(self) -> CrsInfo | None:
        """获取手动指定或覆盖的源坐标系（未勾选启用时返回 None）。

        返回：
            CrsInfo | None: 覆盖源坐标系或 None。
        """
        chk = self.chk_override_src if self._mode == "layer" else self.chk_override_all_src
        return self._src_override_crs if chk.isChecked() else None

    def missing_crs_mode(self) -> MissingSourceCrsMode:
        """获取整库模式下缺失源坐标系的处理策略。

        返回：
            MissingSourceCrsMode: 跳过或使用默认源坐标系枚举。
        """
        if self._mode != "datasource":
            return MissingSourceCrsMode.SKIP
        return self.missing_mode_combo.currentData()

    def default_source_crs(self) -> CrsInfo | None:
        """获取整库模式下为缺失图层设置的统一默认源坐标系。

        返回：
            CrsInfo | None: 默认源坐标系或 None。
        """
        return self._default_src_crs

    def datum_params(self) -> DatumTransformParams:
        """读取用户配置的七参数 / 三参数 Helmert 转换参数。

        返回：
            DatumTransformParams: 基准面转换参数对象。
        """
        return DatumTransformParams(
            enabled=self.grp_datum.isChecked(),
            dx=self.sp_dx.value(),
            dy=self.sp_dy.value(),
            dz=self.sp_dz.value(),
            rx=self.sp_rx.value(),
            ry=self.sp_ry.value(),
            rz=self.sp_rz.value(),
            ds=self.sp_ds.value(),
            convention=self.convention_combo.currentData(),
        )

    def selected_scope(self) -> ExportScope:
        """获取单图层模式下的转换记录范围。

        返回：
            ExportScope: 全部、筛选或选中范围枚举。
        """
        if self._mode != "layer":
            return ExportScope.ALL
        return self.scope_combo.currentData()

    def selected_layers(self) -> list[str]:
        """获取整库模式下用户勾选的图层名称列表。

        返回：
            list[str]: 选中的图层名列表。
        """
        if self._mode != "datasource":
            return [self._layer_info.name] if self._layer_info else []
        return [
            self.layer_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.layer_list.count())
            if self.layer_list.item(i).checkState() == Qt.CheckState.Checked
        ]

    def target_format(self) -> Literal["gdb", "gpkg", "mdb", "shp", "geojson"]:
        """获取输出文件或数据库格式标识。

        返回：
            Literal["gdb", "gpkg", "mdb", "shp", "geojson"]: 目标格式代码。
        """
        return self.fmt_combo.currentData()

    def output_path(self) -> Path:
        """获取输出路径。

        返回：
            Path: 输出文件或 `.gdb` 目录路径。
        """
        return Path(self.out_edit.text().strip())

    def overwrite(self) -> bool:
        """获取是否覆盖已存在目标路径的选项。

        返回：
            bool: 允许覆盖时返回 True。
        """
        return self.overwrite_chk.isChecked()
