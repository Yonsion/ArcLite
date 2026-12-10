"""可复用的分层坐标系选择对话框（常用预设、最近使用、离线 EPSG 搜索、PRJ/WKT 导入与自定义高斯投影）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from arclite.core.crs_catalog import (
    CrsRecommendation,
    build_crs_info_from_epsg,
    build_custom_gauss_kruger_crs,
    get_common_presets,
    load_crs_from_prj,
    parse_crs_from_wkt,
    search_epsg_database,
)
from arclite.core.models import CrsInfo


class CrsPickerDialog(QDialog):
    """分层坐标系选择对话框。

    用途：
        提供常用预设、最近使用、智能分带推荐、离线 EPSG 全量检索、PRJ/WKT/已有图层导入
        以及自定义中央子午线高斯投影生成功能，输出标准化的 `CrsInfo` 对象。
    用法：
        实例化后调用 `exec()`，若返回 `Accepted`，通过 `selected_crs()` 获取用户选中的坐标系。
    """

    def __init__(
        self,
        initial_crs: CrsInfo | None = None,
        recent_crs: list[dict[str, Any]] | None = None,
        workspace_layers: list[tuple[str, CrsInfo]] | None = None,
        recommendations: list[CrsRecommendation] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """初始化坐标系选择对话框。

        参数：
            initial_crs (CrsInfo | None): 初始已选坐标系。
            recent_crs (list[dict[str, Any]] | None): 历史最近使用的坐标系字典列表。
            workspace_layers (list[tuple[str, CrsInfo]] | None): 当前工作区已有图层 `(名称, CrsInfo)` 列表。
            recommendations (list[CrsRecommendation] | None): 根据源图层范围生成的智能推荐列表。
            parent (QWidget | None): 父级窗口组件。

        返回：
            None
        """
        super().__init__(parent)
        self.setWindowTitle("选择目标坐标系")
        self.resize(700, 580)

        self._selected: CrsInfo | None = initial_crs
        self._recent_crs = list(recent_crs or [])
        self._workspace_layers = list(workspace_layers or [])
        self._recommendations = list(recommendations or [])

        root = QVBoxLayout(self)

        # 顶部搜索栏
        search_row = QHBoxLayout()
        search_row.addWidget(QLabel("搜索 EPSG / 名称:"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("输入 EPSG 编号（如 4526、4490）或关键词（如 CGCS2000、UTM 50N）")
        self.search_edit.textChanged.connect(self._on_search_changed)
        btn_clear_search = QPushButton("清除")
        btn_clear_search.clicked.connect(self.search_edit.clear)
        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(btn_clear_search)
        root.addLayout(search_row)

        # 中部多页签
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_catalog_tab(), "常用与搜索")
        self.tabs.addTab(self._build_import_tab(), "导入 PRJ / WKT / 现有图层")
        self.tabs.addTab(self._build_custom_gk_tab(), "自定义中央经线高斯投影")
        root.addWidget(self.tabs, 1)

        # 底部选中摘要与 WKT 预览
        self.lbl_selected = QLabel("当前未选择坐标系")
        self.lbl_selected.setStyleSheet("font-weight: 600;")
        self.wkt_preview = QPlainTextEdit()
        self.wkt_preview.setReadOnly(True)
        self.wkt_preview.setMaximumHeight(92)
        self.wkt_preview.setPlaceholderText("此处将显示所选坐标系的 WKT 详情...")
        root.addWidget(self.lbl_selected)
        root.addWidget(self.wkt_preview)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_btn.setText("确定")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._populate_catalog_tree("")
        self._apply_selected_crs(initial_crs)

    def _build_catalog_tab(self) -> QWidget:
        """构建“常用与搜索”选项卡界面。

        返回：
            QWidget: 选项卡容器组件。
        """
        tab = QWidget()
        lay = QVBoxLayout(tab)
        self.crs_tree = QTreeWidget()
        self.crs_tree.setHeaderLabels(["坐标系名称 / 分组", "EPSG", "类型 / 说明"])
        self.crs_tree.setColumnWidth(0, 360)
        self.crs_tree.setColumnWidth(1, 80)
        self.crs_tree.itemClicked.connect(self._on_tree_item_clicked)
        self.crs_tree.itemDoubleClicked.connect(self._on_tree_item_double_clicked)
        lay.addWidget(self.crs_tree, 1)
        return tab

    def _build_import_tab(self) -> QWidget:
        """构建“导入 PRJ / WKT / 现有图层”选项卡界面。

        返回：
            QWidget: 选项卡容器组件。
        """
        tab = QWidget()
        lay = QVBoxLayout(tab)

        # 从 .prj 导入
        prj_row = QHBoxLayout()
        prj_row.addWidget(QLabel("从 .prj 文件导入:"))
        self.prj_path_edit = QLineEdit()
        self.prj_path_edit.setReadOnly(True)
        self.prj_path_edit.setPlaceholderText("选择 Shapefile 配套的 .prj 空间参考文件...")
        btn_prj = QPushButton("浏览 .prj...")
        btn_prj.clicked.connect(self._on_browse_prj)
        prj_row.addWidget(self.prj_path_edit, 1)
        prj_row.addWidget(btn_prj)
        lay.addLayout(prj_row)

        # 从当前工作区现有图层复制
        ws_row = QHBoxLayout()
        ws_row.addWidget(QLabel("从已有图层复制:"))
        self.ws_layer_combo = QComboBox()
        if self._workspace_layers:
            for label, crs in self._workspace_layers:
                epsg_txt = f"EPSG:{crs.epsg}" if crs.epsg else "自定义"
                self.ws_layer_combo.addItem(f"{label} ({crs.name} · {epsg_txt})", crs)
        else:
            self.ws_layer_combo.addItem("（当前工作区暂无带坐标系的已打开图层）", None)
        btn_apply_ws = QPushButton("应用该图层坐标系")
        btn_apply_ws.setEnabled(bool(self._workspace_layers))
        btn_apply_ws.clicked.connect(self._on_apply_workspace_crs)
        ws_row.addWidget(self.ws_layer_combo, 1)
        ws_row.addWidget(btn_apply_ws)
        lay.addLayout(ws_row)

        # 粘贴 WKT
        lay.addWidget(QLabel("粘贴或编辑 WKT 文本（支持标准 WKT 与 Esri WKT）:"))
        self.custom_wkt_edit = QPlainTextEdit()
        self.custom_wkt_edit.setPlaceholderText('例如: GEOGCS["GCS_China_Geodetic_Coordinate_System_2000", ...]')
        lay.addWidget(self.custom_wkt_edit, 1)

        btn_parse_wkt = QPushButton("解析并应用 WKT")
        btn_parse_wkt.clicked.connect(self._on_parse_wkt_clicked)
        lay.addWidget(btn_parse_wkt, 0, Qt.AlignmentFlag.AlignRight)
        return tab

    def _build_custom_gk_tab(self) -> QWidget:
        """构建“自定义中央经线高斯投影”选项卡界面。

        返回：
            QWidget: 选项卡容器组件。
        """
        tab = QWidget()
        lay = QVBoxLayout(tab)
        form = QFormLayout()

        self.gk_datum_combo = QComboBox()
        self.gk_datum_combo.addItem("CGCS2000 (2000 国家大地坐标系)", "CGCS2000")
        self.gk_datum_combo.addItem("西安 80 (Xian 1980)", "XIAN80")
        self.gk_datum_combo.addItem("北京 54 (Beijing 1954)", "BEIJING54")

        self.gk_cm_spin = QDoubleSpinBox()
        self.gk_cm_spin.setRange(-180.0, 180.0)
        self.gk_cm_spin.setDecimals(6)
        self.gk_cm_spin.setValue(114.0)
        self.gk_cm_spin.setSuffix(" °")

        self.gk_fe_spin = QDoubleSpinBox()
        self.gk_fe_spin.setRange(-100_000_000.0, 100_000_000.0)
        self.gk_fe_spin.setDecimals(3)
        self.gk_fe_spin.setValue(500000.0)
        self.gk_fe_spin.setSuffix(" m")

        fe_row = QHBoxLayout()
        fe_row.addWidget(self.gk_fe_spin, 1)
        btn_fe_no_zone = QPushButton("设为 500000 (无带号)")
        btn_fe_no_zone.clicked.connect(lambda: self.gk_fe_spin.setValue(500000.0))
        btn_fe_3deg = QPushButton("按 3度带含带号计算")
        btn_fe_3deg.clicked.connect(self._fill_3deg_zone_false_easting)
        fe_row.addWidget(btn_fe_no_zone)
        fe_row.addWidget(btn_fe_3deg)

        self.gk_fn_spin = QDoubleSpinBox()
        self.gk_fn_spin.setRange(-100_000_000.0, 100_000_000.0)
        self.gk_fn_spin.setDecimals(3)
        self.gk_fn_spin.setValue(0.0)
        self.gk_fn_spin.setSuffix(" m")

        self.gk_scale_spin = QDoubleSpinBox()
        self.gk_scale_spin.setRange(0.5, 1.5)
        self.gk_scale_spin.setDecimals(8)
        self.gk_scale_spin.setValue(1.0)

        self.gk_name_edit = QLineEdit()
        self.gk_name_edit.setPlaceholderText("留空则自动生成，如 CGCS2000 / Gauss-Kruger CM 114E")

        form.addRow("大地基准面:", self.gk_datum_combo)
        form.addRow("中央子午线:", self.gk_cm_spin)
        form.addRow("东伪偏移 (False Easting):", fe_row)
        form.addRow("北伪偏移 (False Northing):", self.gk_fn_spin)
        form.addRow("比例因子 (Scale Factor):", self.gk_scale_spin)
        form.addRow("自定义名称 (可选):", self.gk_name_edit)
        lay.addLayout(form)

        btn_gen = QPushButton("生成并应用自定义高斯投影")
        btn_gen.clicked.connect(self._on_generate_custom_gk)
        lay.addWidget(btn_gen, 0, Qt.AlignmentFlag.AlignRight)
        lay.addStretch()
        return tab

    def _fill_3deg_zone_false_easting(self) -> None:
        """按当前中央子午线推算 3度带带号并填入含带号东伪偏移。

        返回：
            None
        """
        cm = self.gk_cm_spin.value()
        zone = max(1, round(cm / 3.0))
        self.gk_fe_spin.setValue(zone * 1_000_000.0 + 500_000.0)

    def _on_search_changed(self, text: str) -> None:
        """搜索框输入变化时刷新目录树。

        参数：
            text (str): 当前搜索关键词。

        返回：
            None
        """
        if self.tabs.currentIndex() != 0 and text.strip():
            self.tabs.setCurrentIndex(0)
        self._populate_catalog_tree(text)

    def _populate_catalog_tree(self, query: str) -> None:
        """按搜索词填充“常用与搜索”树控件。

        参数：
            query (str): 过滤关键词，空串时展示完整预设与推荐分组。

        返回：
            None
        """
        self.crs_tree.clear()
        q = (query or "").strip().lower()

        # 1. 智能推荐分组（无搜索词时展示）
        if not q and self._recommendations:
            rec_grp = QTreeWidgetItem(["★ 按当前图层范围智能推荐", "", ""])
            rec_grp.setFlags(rec_grp.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            for rec in self._recommendations:
                node = QTreeWidgetItem([rec.label, str(rec.crs.epsg or ""), rec.reason])
                node.setData(0, Qt.ItemDataRole.UserRole, ("crs_info", rec.crs))
                rec_grp.addChild(node)
            self.crs_tree.addTopLevelItem(rec_grp)
            rec_grp.setExpanded(True)

        # 2. 最近使用分组
        if not q and self._recent_crs:
            recent_grp = QTreeWidgetItem(["最近使用", "", ""])
            recent_grp.setFlags(recent_grp.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            for item in self._recent_crs:
                epsg = item.get("epsg")
                name = str(item.get("name", "未命名坐标系"))
                wkt = str(item.get("wkt", ""))
                node = QTreeWidgetItem([name, str(epsg or "自定义"), "历史记录"])
                node.setData(0, Qt.ItemDataRole.UserRole, ("dict", {"name": name, "epsg": epsg, "wkt": wkt}))
                recent_grp.addChild(node)
            self.crs_tree.addTopLevelItem(recent_grp)
            recent_grp.setExpanded(True)

        # 3. 国内常用预设分组（支持按关键词过滤）
        presets_by_cat: dict[str, list[Any]] = {}
        for item in get_common_presets():
            if q:
                hay = f"{item.epsg or ''} {item.name} {item.area_of_use}".lower()
                if not all(tok in hay for tok in q.split()):
                    continue
            presets_by_cat.setdefault(item.category, []).append(item)

        for cat, items in presets_by_cat.items():
            grp = QTreeWidgetItem([cat, "", ""])
            grp.setFlags(grp.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            for it in items:
                kind_txt = f"{'投影' if it.is_projected else '地理'} · {it.area_of_use or it.unit_name}"
                node = QTreeWidgetItem([it.name, str(it.epsg or ""), kind_txt])
                node.setData(0, Qt.ItemDataRole.UserRole, ("catalog_item", it))
                grp.addChild(node)
            self.crs_tree.addTopLevelItem(grp)
            grp.setExpanded(bool(q) or cat == "常用地理 / 通用投影")

        # 4. 离线 EPSG 全量检索结果（输入关键词时展开）
        if q:
            hits = search_epsg_database(q, limit=80)
            epsg_grp = QTreeWidgetItem([f"离线 EPSG 数据库匹配 ({len(hits)} 条)", "", ""])
            epsg_grp.setFlags(epsg_grp.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            for hit in hits:
                kind_txt = f"{'投影' if hit['is_projected'] else '地理'} · {hit['area_of_use']}"
                node = QTreeWidgetItem([hit["name"], str(hit["epsg"]), kind_txt])
                node.setData(0, Qt.ItemDataRole.UserRole, ("epsg", hit["epsg"]))
                epsg_grp.addChild(node)
            self.crs_tree.addTopLevelItem(epsg_grp)
            epsg_grp.setExpanded(True)

    def _resolve_tree_item_crs(self, item: QTreeWidgetItem) -> CrsInfo | None:
        """将目录树节点绑定数据解析为 `CrsInfo`。

        参数：
            item (QTreeWidgetItem): 被点击或双击的树节点。

        返回：
            CrsInfo | None: 解析成功返回坐标系信息，分组节点或失败返回 None。
        """
        payload = item.data(0, Qt.ItemDataRole.UserRole)
        if not payload:
            return None
        kind, val = payload
        if kind == "crs_info":
            return val
        if kind == "catalog_item":
            return CrsInfo(
                name=val.name,
                epsg=val.epsg,
                wkt=val.wkt,
                is_projected=val.is_projected,
                unit_name=val.unit_name,
            )
        if kind == "dict":
            wkt = val.get("wkt", "")
            epsg = val.get("epsg")
            try:
                info = parse_crs_from_wkt(wkt)
                return CrsInfo(
                    name=val.get("name") or info.name,
                    epsg=epsg if epsg is not None else info.epsg,
                    wkt=info.wkt,
                    is_projected=info.is_projected,
                    unit_name=info.unit_name,
                )
            except Exception:
                if epsg:
                    return build_crs_info_from_epsg(int(epsg))
                return None
        if kind == "epsg":
            try:
                return build_crs_info_from_epsg(int(val))
            except Exception as exc:
                QMessageBox.warning(self, "加载坐标系失败", str(exc))
                return None
        return None

    def _on_tree_item_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        """单击树节点时更新已选坐标系与 WKT 预览。

        参数：
            item (QTreeWidgetItem): 当前点击的树节点。
            _col (int): 列索引。

        返回：
            None
        """
        crs = self._resolve_tree_item_crs(item)
        if crs is not None:
            self._apply_selected_crs(crs)

    def _on_tree_item_double_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        """双击树节点时选中坐标系并直接确认关闭弹窗。

        参数：
            item (QTreeWidgetItem): 当前双击的树节点。
            _col (int): 列索引。

        返回：
            None
        """
        crs = self._resolve_tree_item_crs(item)
        if crs is not None:
            self._apply_selected_crs(crs)
            self.accept()

    def _on_browse_prj(self) -> None:
        """浏览并加载外部 `.prj` 坐标系文件。

        返回：
            None
        """
        fp, _ = QFileDialog.getOpenFileName(self, "选择空间参考文件 (.prj)", "", "空间参考文件 (*.prj);;所有文件 (*.*)")
        if not fp:
            return
        try:
            crs = load_crs_from_prj(Path(fp))
        except Exception as exc:
            QMessageBox.warning(self, "读取 PRJ 失败", str(exc))
            return
        self.prj_path_edit.setText(fp)
        self.custom_wkt_edit.setPlainText(crs.wkt)
        self._apply_selected_crs(crs)

    def _on_apply_workspace_crs(self) -> None:
        """应用下拉框中选定的工作区已有图层坐标系。

        返回：
            None
        """
        crs = self.ws_layer_combo.currentData()
        if isinstance(crs, CrsInfo):
            self.custom_wkt_edit.setPlainText(crs.wkt)
            self._apply_selected_crs(crs)

    def _on_parse_wkt_clicked(self) -> None:
        """解析并应用文本框中的 WKT 定义。

        返回：
            None
        """
        try:
            crs = parse_crs_from_wkt(self.custom_wkt_edit.toPlainText())
        except Exception as exc:
            QMessageBox.warning(self, "WKT 解析失败", str(exc))
            return
        self._apply_selected_crs(crs)

    def _on_generate_custom_gk(self) -> None:
        """生成并应用自定义中央子午线高斯-克吕格投影。

        返回：
            None
        """
        try:
            crs = build_custom_gauss_kruger_crs(
                datum=self.gk_datum_combo.currentData(),
                central_meridian=self.gk_cm_spin.value(),
                false_easting=self.gk_fe_spin.value(),
                false_northing=self.gk_fn_spin.value(),
                scale_factor=self.gk_scale_spin.value(),
                custom_name=self.gk_name_edit.text(),
            )
        except Exception as exc:
            QMessageBox.warning(self, "生成自定义投影失败", str(exc))
            return
        self._apply_selected_crs(crs)

    def _apply_selected_crs(self, crs: CrsInfo | None) -> None:
        """更新当前已选坐标系状态、摘要标签、WKT 预览与确定按钮状态。

        参数：
            crs (CrsInfo | None): 目标坐标系对象，为 None 时清空选择。

        返回：
            None
        """
        self._selected = crs
        if crs is None:
            self.lbl_selected.setText("当前未选择坐标系")
            self.wkt_preview.clear()
            self.ok_btn.setEnabled(False)
            return
        epsg_part = f"EPSG:{crs.epsg}" if crs.epsg else "自定义投影"
        kind_part = "投影坐标系" if crs.is_projected else "地理坐标系"
        self.lbl_selected.setText(f"已选: {crs.name}  [{epsg_part} · {kind_part} · 单位: {crs.unit_name or '未知'}]")
        self.wkt_preview.setPlainText(crs.wkt)
        self.ok_btn.setEnabled(True)

    def selected_crs(self) -> CrsInfo | None:
        """获取用户最终选择的坐标系。

        返回：
            CrsInfo | None: 已选中的 `CrsInfo` 对象，未选择时返回 None。
        """
        return self._selected
