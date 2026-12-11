"""Main IDE-style desktop window coordinating CatalogTree, LayerTabs, LogConsole, and StatusBar."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QTabWidget,
    QWidget,
)

from arclite.core.datasource_worker import TaskPriority
from arclite.core.engine_base import CancellationToken
from arclite.core.errors import CancelledError
from arclite.core.excel_schema import export_schema_to_excel
from arclite.core.format_converter import (
    ConversionInputItem,
    ConversionOptions,
    ConversionReport,
    TargetFormat,
    convert_engine_layers,
    convert_sources,
)
from arclite.core.models import CatalogNode, CrsInfo, GeometryKind, LayerInfo
from arclite.core.reprojector import ReprojectReport, reproject_datasource, reproject_layer
from arclite.core.tool_registry import LayerToolContext, ToolRegistry, ToolSpec
from arclite.core.workspace_manager import WorkspaceManager
from arclite.ui.catalog_tree import CatalogTreeWidget
from arclite.ui.dialogs.format_convert_dialog import FormatConvertDialog
from arclite.ui.dialogs.reproject_dialog import ReprojectDialog
from arclite.ui.layer_tab import LayerTabWidget
from arclite.ui.log_console import LogConsoleWidget
from arclite.ui.theme import apply_theme, current_theme, svg_icon
from arclite.utils.logger import get_logger, subscribe_logs, unsubscribe_logs
from arclite.utils.odbc_checker import (
    find_redist_installer,
    install_access_driver_quiet,
    is_access_driver_ready,
)
from arclite.utils.settings import AppSettings

_LOG = get_logger("arclite.ui.main_window")


class _DiskConvertThread(QThread):
    """独立后台线程，用于执行免挂载磁盘文件批量格式转换并汇报进度。

    用途：
        在用户通过顶部菜单直接选择磁盘文件/文件夹进行格式互转时，避免阻塞 UI 主线程。
    """

    progress = Signal(int, int, str)
    finished_report = Signal(object)
    failed_error = Signal(object)

    def __init__(
        self,
        items: list[ConversionInputItem],
        target_path: Path,
        options: ConversionOptions,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._items = items
        self._target_path = target_path
        self._options = options
        self.token = CancellationToken()

    def cancel(self) -> None:
        """请求协作取消当前磁盘格式转换任务。"""
        self.token.cancel()

    def run(self) -> None:
        """在后台线程中调用 `convert_sources()` 并通过信号回传进度或结果。"""
        try:
            rep = convert_sources(
                self._items,
                self._target_path,
                self._options,
                progress_cb=lambda c, t, m: self.progress.emit(c, t, m),
                token=self.token,
            )
            self.finished_report.emit(rep)
        except Exception as exc:
            self.failed_error.emit(exc)


class MainWindow(QMainWindow):
    """ArcLite main desktop window."""

    def __init__(self, settings: AppSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings or AppSettings.load()
        self.workspace_manager = WorkspaceManager(self)
        self.tool_registry = ToolRegistry()
        self.tool_registry.register(
            ToolSpec(
                tool_id="reproject_layer",
                title="坐标系转化...",
                icon_name="reproject",
                callback=self._on_reproject_tool,
                requires_geometry=True,
            )
        )
        self._open_tabs: dict[tuple[str, str], LayerTabWidget] = {}
        self._bg_convert_threads: set[_DiskConvertThread] = set()

        self.setWindowTitle("ArcLite - 轻量地理数据台")
        self.resize(self.settings.window_width, self.settings.window_height)
        if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
            ico_path = Path(sys._MEIPASS) / "assets" / "app.ico"
        else:
            ico_path = Path(__file__).resolve().parents[2] / "assets" / "app.ico"
        if ico_path.exists():
            self.setWindowIcon(QIcon(str(ico_path)))

        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, "dark" if self.settings.theme == "dark" else "light")

        self.catalog_tree = CatalogTreeWidget(self)
        self.catalog_dock = QDockWidget("数据源目录", self)
        self.catalog_dock.setWidget(self.catalog_tree)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.catalog_dock)

        self.tab_widget = QTabWidget(self)
        self.tab_widget.setTabsClosable(True)
        self.tab_widget.setMovable(True)
        self.setCentralWidget(self.tab_widget)

        self.log_console = LogConsoleWidget(self)
        self.log_dock = QDockWidget("运行日志", self)
        self.log_dock.setWidget(self.log_console)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.log_dock)
        subscribe_logs(self.log_console.append_log)

        self.lbl_crs = QLabel("就绪")
        self.lbl_counts = QLabel("")
        self.lbl_coords = QLabel("")
        self.lbl_edit = QLabel("")
        sb = self.statusBar()
        sb.addWidget(self.lbl_crs, 1)
        sb.addPermanentWidget(self.lbl_counts)
        sb.addPermanentWidget(self.lbl_coords)
        sb.addPermanentWidget(self.lbl_edit)

        self._build_menus_and_toolbar()
        self._wire_signals()

    def _build_menus_and_toolbar(self) -> None:
        menu_file = self.menuBar().addMenu("文件(&F)")
        act_open_gdb = QAction(svg_icon("gdb"), "打开 GDB 文件夹...", self)
        act_open_gdb.triggered.connect(self._browse_gdb)
        act_open_file = QAction(svg_icon("open"), "打开 MDB / GPKG / SHP / GeoJSON...", self)
        act_open_file.triggered.connect(self._browse_file)
        self.recent_menu = QMenu("最近打开", self)
        self._rebuild_recent_menu()
        menu_file.addAction(act_open_gdb)
        menu_file.addAction(act_open_file)
        menu_file.addMenu(self.recent_menu)

        menu_view = self.menuBar().addMenu("视图(&V)")
        act_theme = QAction("切换浅色 / 深色主题", self)
        act_theme.triggered.connect(self.toggle_theme)
        menu_view.addAction(act_theme)
        menu_view.addAction(self.catalog_dock.toggleViewAction())
        menu_view.addAction(self.log_dock.toggleViewAction())

        menu_tools = self.menuBar().addMenu("工具(&T)")
        self.act_format_convert = QAction(svg_icon("convert"), "格式转换 (GDB / MDB / SHP)...", self)
        self.act_format_convert.triggered.connect(self._open_disk_format_convert_dialog)
        self.act_reproject_layer = QAction(svg_icon("reproject"), "当前图层坐标系转化...", self)
        self.act_reproject_layer.triggered.connect(self._reproject_current_tab)
        self.act_reproject_ds = QAction(svg_icon("reproject"), "整库批量坐标系转化...", self)
        self.act_reproject_ds.triggered.connect(self._reproject_current_or_selected_datasource)
        menu_tools.addAction(self.act_format_convert)
        menu_tools.addSeparator()
        menu_tools.addAction(self.act_reproject_layer)
        menu_tools.addAction(self.act_reproject_ds)

        tb = self.addToolBar("主工具栏")
        tb.setMovable(False)
        tb.addAction(act_open_gdb)
        tb.addAction(act_open_file)
        tb.addSeparator()
        tb.addAction(self.act_format_convert)
        tb.addSeparator()
        tb.addAction(act_theme)

    def _rebuild_recent_menu(self) -> None:
        self.recent_menu.clear()
        for p in self.settings.recent_paths:
            act = QAction(p, self)
            act.triggered.connect(lambda _=False, path=p: self.open_path(path))
            self.recent_menu.addAction(act)

    def _wire_signals(self) -> None:
        self.catalog_tree.paths_dropped.connect(self._on_paths_dropped)
        self.catalog_tree.layer_activated.connect(self.open_layer_tab)
        self.catalog_tree.upgrade_requested.connect(self._open_upgrade_dialog)
        self.catalog_tree.convert_datasource_requested.connect(self._open_mounted_format_convert_dialog)
        self.catalog_tree.convert_layer_requested.connect(self._open_layer_format_convert_dialog)
        self.catalog_tree.export_schema_requested.connect(self._export_schema_from_tree)
        self.catalog_tree.reproject_layer_requested.connect(self._open_reproject_layer_dialog)
        self.catalog_tree.reproject_datasource_requested.connect(self._open_reproject_datasource_dialog)
        self.catalog_tree.refresh_requested.connect(self._refresh_datasource)
        self.catalog_tree.close_datasource_requested.connect(self._close_datasource)

        self.workspace_manager.datasource_mounted.connect(self._on_datasource_mounted)
        self.workspace_manager.datasource_failed.connect(self._on_datasource_failed)
        self.workspace_manager.datasource_closed.connect(self._on_datasource_closed)

        self.tab_widget.tabCloseRequested.connect(self._close_tab_at)
        self.tab_widget.currentChanged.connect(self._update_status_bar)

    def _browse_gdb(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择 File Geodatabase (.gdb) 文件夹")
        if folder:
            self.open_path(folder)

    def _browse_file(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(
            self,
            "打开矢量数据库或文件",
            "",
            "GIS 数据 (*.mdb *.gpkg *.shp *.geojson *.json)",
        )
        if fp:
            self.open_path(fp)

    def _on_paths_dropped(self, paths: list[str]) -> None:
        for p in paths:
            self.open_path(p)

    def _ensure_mdb_driver_or_prompt(self) -> bool:
        if is_access_driver_ready():
            return True
        installer = find_redist_installer()
        msg = "当前系统缺少 64 位 Microsoft Access ODBC 驱动，无法打开 .mdb 文件。\n（打开 .gdb / .gpkg / .shp 不受影响）\n\n"
        if installer is not None:
            ans = QMessageBox.question(
                self,
                "缺少 MDB 驱动",
                msg + "是否立即通过管理员权限静默安装内置驱动（约需 15 秒）？",
            )
            if ans == QMessageBox.StandardButton.Yes:
                try:
                    if install_access_driver_quiet(installer):
                        return True
                except Exception as exc:
                    QMessageBox.critical(self, "驱动安装失败", str(exc))
        else:
            QMessageBox.warning(
                self,
                "缺少 MDB 驱动",
                msg + "请下载并安装微软官方免费的 Microsoft Access Database Engine 2016 Redistributable (64-bit)。",
            )
        return False

    def open_path(self, path: str) -> None:
        if path.lower().endswith(".mdb"):
            if not self._ensure_mdb_driver_or_prompt():
                return
        self.settings.add_recent_path(path)
        self._rebuild_recent_menu()
        _LOG.info("正在打开数据源: %s", path)
        self.workspace_manager.mount_datasource(path)

    def _on_datasource_mounted(self, ds_id: str, catalog: CatalogNode) -> None:
        path = self.workspace_manager.get_path(ds_id) or ""
        self.catalog_tree.set_datasource(ds_id, catalog, path)
        _LOG.info("数据源已挂载: %s", path)

    def _on_datasource_failed(self, path: str, exc: Exception) -> None:
        _LOG.error("打开数据源失败 (%s): %s", path, exc)
        QMessageBox.critical(self, "打开失败", f"无法打开 {path}:\n{exc}")

    def _on_datasource_closed(self, ds_id: str) -> None:
        self.catalog_tree.remove_datasource(ds_id)

    def open_layer_tab(self, ds_id: str, layer_name: str) -> None:
        key = (ds_id, layer_name)
        if key in self._open_tabs:
            idx = self.tab_widget.indexOf(self._open_tabs[key])
            if idx >= 0:
                self.tab_widget.setCurrentIndex(idx)
                return

        worker = self.workspace_manager.get_worker(ds_id)

        def _on_info(info: LayerInfo) -> None:
            tab = LayerTabWidget(
                ds_id,
                info,
                worker,
                self.tool_registry,
                page_size=self.settings.page_size,
                parent=self,
            )
            tab.status_summary_changed.connect(self._update_status_bar)
            tab.mouse_coords_changed.connect(self._update_mouse_coords)
            tab.upgrade_requested.connect(self._open_upgrade_dialog)
            self._open_tabs[key] = tab
            idx = self.tab_widget.addTab(tab, layer_name)
            self.tab_widget.setCurrentIndex(idx)
            self._update_status_bar()

        worker.submit(
            lambda eng, tok, ln=layer_name: eng.get_layer_info(ln),
            TaskPriority.HIGH,
            on_finished=_on_info,
            on_failed=lambda exc: QMessageBox.critical(self, "打开图层失败", str(exc)),
        )

    def _close_tab_at(self, idx: int) -> None:
        widget = self.tab_widget.widget(idx)
        if isinstance(widget, LayerTabWidget):
            if widget.edit_session.has_dirty():
                ans = QMessageBox.question(self, "未保存修改", "当前标签页有未保存的编辑，确定直接放弃并关闭？")
                if ans != QMessageBox.StandardButton.Yes:
                    return
            widget.close_tab()
            self._open_tabs.pop((widget.ds_id, widget.layer_info.name), None)
            widget.deleteLater()
        self.tab_widget.removeTab(idx)

    def _close_datasource(self, ds_id: str) -> None:
        for i in range(self.tab_widget.count()):
            w = self.tab_widget.widget(i)
            if isinstance(w, LayerTabWidget) and w.ds_id == ds_id and w.edit_session.has_dirty():
                ans = QMessageBox.question(self, "未保存修改", f"图层 '{w.layer_info.name}' 有未保存的编辑，确定放弃并移除数据源？")
                if ans != QMessageBox.StandardButton.Yes:
                    return
                break
        for i in range(self.tab_widget.count() - 1, -1, -1):
            w = self.tab_widget.widget(i)
            if isinstance(w, LayerTabWidget) and w.ds_id == ds_id:
                w.close_tab()
                self._open_tabs.pop((w.ds_id, w.layer_info.name), None)
                self.tab_widget.removeTab(i)
                w.deleteLater()
        self.workspace_manager.close_datasource(ds_id)

    def _refresh_datasource(self, ds_id: str) -> None:
        path = self.workspace_manager.get_path(ds_id)
        if path:
            self.workspace_manager.mount_datasource(path)

    def _export_schema_from_tree(self, ds_id: str, layer_name: str) -> None:
        worker = self.workspace_manager.get_worker(ds_id)
        fp, _ = QFileDialog.getSaveFileName(self, "导出表结构字典", f"{layer_name}_表结构.xlsx", "Excel (*.xlsx)")
        if not fp:
            return

        def _save_dict(info: LayerInfo) -> None:
            try:
                export_schema_to_excel(info, Path(fp))
            except Exception as exc:
                QMessageBox.critical(self, "导出字典失败", str(exc))

        worker.submit(
            lambda eng, tok, ln=layer_name: eng.get_layer_info(ln),
            TaskPriority.HIGH,
            on_finished=_save_dict,
        )

    def _open_upgrade_dialog(self, ds_id: str) -> None:
        """响应 MDB 表结构页“一键转 GDB”快捷入口，预选目标为 GDB 打开统一格式转换弹窗。

        参数：
            ds_id (str): 数据源标识。

        返回：
            None
        """
        self._open_mounted_format_convert_dialog(ds_id, default_target_format="gdb")

    def _open_layer_format_convert_dialog(self, ds_id: str, layer_name: str) -> None:
        """从目录树单图层/表右键打开格式转换弹窗并仅预选该图层。

        参数：
            ds_id (str): 数据源标识。
            layer_name (str): 被右键点击的图层或属性表名称。

        返回：
            None
        """
        self._open_mounted_format_convert_dialog(ds_id, preselected_layers=[layer_name])

    def _open_mounted_format_convert_dialog(
        self,
        ds_id: str,
        *,
        preselected_layers: list[str] | None = None,
        default_target_format: TargetFormat | None = None,
    ) -> None:
        """异步收集已挂载数据源的全部图层并弹出统一格式转换配置窗口。

        参数：
            ds_id (str): 已挂载数据源标识。
            preselected_layers (list[str] | None): 可选预勾选图层名称列表，默认全选。
            default_target_format (TargetFormat | None): 可选默认目标格式。

        返回：
            None
        """
        src_path = self.workspace_manager.get_path(ds_id) or ""
        worker = self.workspace_manager.get_worker(ds_id)

        def _collect_names(eng, tok) -> list[str]:
            cat = eng.get_catalog()
            names: list[str] = []

            def _walk(node: CatalogNode) -> None:
                if node.layer_name:
                    names.append(node.layer_name)
                for ch in node.children:
                    _walk(ch)

            _walk(cat)
            return names

        def _show_dlg(names: list[str]) -> None:
            if not names:
                QMessageBox.information(self, "提示", "该数据源中没有可转换的图层或属性表。")
                return
            dlg = FormatConvertDialog(
                mounted_source_path=src_path,
                mounted_layers=names,
                preselected_layers=preselected_layers,
                default_target_format=default_target_format,
                arcgis_python_path=self.settings.arcgis_python_path,
                parent=self,
            )
            if dlg.exec() != FormatConvertDialog.DialogCode.Accepted:
                return
            self._persist_arcgis_python_if_changed(dlg.custom_arcgis_python())
            sel = dlg.selected_mounted_layers()
            out_path = dlg.target_path()
            opts = dlg.build_options()
            if not sel:
                return

            prog = QProgressDialog(f"正在转换为 {opts.target_format.upper()}...", "取消", 0, max(1, len(sel)), self)
            prog.setWindowTitle("格式转换进度")
            prog.setWindowModality(Qt.WindowModality.WindowModal)
            prog.setMinimumDuration(0)
            prog.show()

            def _on_prog(done: int, total: int, msg: str) -> None:
                prog.setMaximum(max(1, total))
                prog.setValue(min(done, max(1, total)))
                prog.setLabelText(msg)

            def _on_done(rep: ConversionReport) -> None:
                prog.close()
                self._show_conversion_report(rep)

            def _on_err(exc: Exception) -> None:
                prog.close()
                if isinstance(exc, CancelledError):
                    _LOG.info("已取消格式转换任务。")
                    return
                QMessageBox.critical(self, "格式转换失败", str(exc))

            handle = worker.submit(
                lambda eng, tok, cb: convert_engine_layers(
                    eng,
                    sel,
                    out_path,
                    opts,
                    progress_cb=cb,
                    token=tok,
                ),
                TaskPriority.LOW,
                with_progress=True,
                on_finished=_on_done,
                on_failed=_on_err,
                on_progress=_on_prog,
            )
            prog.canceled.connect(handle.cancel)

        worker.submit(
            _collect_names,
            TaskPriority.HIGH,
            on_finished=_show_dlg,
            on_failed=lambda exc: QMessageBox.critical(self, "读取图层清单失败", str(exc)),
        )

    def _open_disk_format_convert_dialog(self) -> None:
        """从顶部工具菜单/工具栏打开免挂载磁盘文件批量格式转换弹窗。

        返回：
            None
        """
        dlg = FormatConvertDialog(
            arcgis_python_path=self.settings.arcgis_python_path,
            parent=self,
        )
        if dlg.exec() != FormatConvertDialog.DialogCode.Accepted:
            return
        self._persist_arcgis_python_if_changed(dlg.custom_arcgis_python())
        items = dlg.selected_disk_items()
        out_path = dlg.target_path()
        opts = dlg.build_options()
        if not items:
            return

        prog = QProgressDialog(f"正在批量转换为 {opts.target_format.upper()}...", "取消", 0, max(1, len(items)), self)
        prog.setWindowTitle("格式转换进度")
        prog.setWindowModality(Qt.WindowModality.WindowModal)
        prog.setMinimumDuration(0)
        prog.show()

        th = _DiskConvertThread(items, out_path, opts, parent=self)
        self._bg_convert_threads.add(th)

        def _cleanup() -> None:
            self._bg_convert_threads.discard(th)
            th.deleteLater()

        def _on_prog(done: int, total: int, msg: str) -> None:
            prog.setMaximum(max(1, total))
            prog.setValue(min(done, max(1, total)))
            prog.setLabelText(msg)

        def _on_done(rep: ConversionReport) -> None:
            prog.close()
            _cleanup()
            self._show_conversion_report(rep)

        def _on_err(exc: Exception) -> None:
            prog.close()
            _cleanup()
            if isinstance(exc, CancelledError):
                _LOG.info("已取消磁盘批量格式转换任务。")
                return
            QMessageBox.critical(self, "格式转换失败", str(exc))

        th.progress.connect(_on_prog)
        th.finished_report.connect(_on_done)
        th.failed_error.connect(_on_err)
        prog.canceled.connect(th.cancel)
        th.start()

    def _persist_arcgis_python_if_changed(self, custom_py: str) -> None:
        """若用户在弹窗修改了自定义 ArcGIS 10.x Python 路径则持久化保存。

        参数：
            custom_py (str): 自定义解释器路径字符串。

        返回：
            None
        """
        if custom_py != self.settings.arcgis_python_path:
            self.settings.arcgis_python_path = custom_py
            self.settings.save()

    def _show_conversion_report(self, report: ConversionReport) -> None:
        """展示格式转换结果汇总报告，并询问是否立即在目录树中打开新产物。

        参数：
            report (ConversionReport): 格式转换结果报告对象。

        返回：
            None
        """
        lines = [
            f"输出路径: {report.target_path}",
            f"目标格式: {report.target_format.upper()}",
            f"成功转换图层/表: {report.layers_converted} 个，要素总计: {report.total_features} 条",
        ]
        if report.domains_migrated:
            lines.append(f"迁移值域: {report.domains_migrated} 个")
        if report.mdb_engine_used:
            eng_txt = (
                "本机 ArcGIS 10.x (arcpy)"
                if report.mdb_engine_used == "arcpy"
                else "内置模板免 ArcGIS (pyodbc)"
            )
            lines.append(f"MDB 写入引擎: {eng_txt}")
        if report.linearized_curve_counts:
            lines.append(f"曲线离散化图层: {report.linearized_curve_counts}")
        if report.warnings:
            lines.append("\n告警信息（最多展示 8 条）:")
            lines.extend(f"- {w}" for w in report.warnings[:8])

        open_candidates = [p for p in report.output_files if p.exists()]
        if open_candidates:
            ans = QMessageBox.question(
                self,
                "格式转换完成",
                "\n".join(lines) + "\n\n是否立即在目录树中打开新生成的矢量数据？",
            )
            if ans == QMessageBox.StandardButton.Yes:
                for p in open_candidates[:10]:
                    self.open_path(str(p))
        else:
            QMessageBox.information(self, "格式转换完成", "\n".join(lines))

    def _collect_workspace_layer_crs(self) -> list[tuple[str, CrsInfo]]:
        """收集当前已打开图层标签页中带有效坐标系的图层清单。

        返回：
            list[tuple[str, CrsInfo]]: `(图层名称, CrsInfo)` 列表，用于坐标系选择器快速复用。
        """
        items: list[tuple[str, CrsInfo]] = []
        for tab in self._open_tabs.values():
            if tab.layer_info.crs is not None:
                items.append((tab.layer_info.name, tab.layer_info.crs))
        return items

    def _on_reproject_tool(self, ctx: LayerToolContext) -> None:
        """响应图层工具栏中注册的“坐标系转化...”按钮点击事件。

        参数：
            ctx (LayerToolContext): 当前图层上下文信息。

        返回：
            None
        """
        tab = ctx.parent_widget if isinstance(ctx.parent_widget, LayerTabWidget) else None
        self._open_reproject_layer_dialog(ctx.datasource_id, ctx.layer_name, tab=tab)

    def _reproject_current_tab(self) -> None:
        """从顶部工具菜单触发当前激活图层标签页的坐标系转化。

        返回：
            None
        """
        w = self.tab_widget.currentWidget()
        if not isinstance(w, LayerTabWidget):
            QMessageBox.information(self, "提示", "请先打开一个空间图层标签页。")
            return
        if w.layer_info.geometry_kind == GeometryKind.NONE:
            QMessageBox.information(self, "提示", "当前标签页为纯属性表，无空间几何可转化。")
            return
        self._open_reproject_layer_dialog(w.ds_id, w.layer_info.name, tab=w)

    def _reproject_current_or_selected_datasource(self) -> None:
        """从顶部工具菜单触发整库批量坐标系转化。

        返回：
            None
        """
        ds_id: str | None = None
        curr_item = self.catalog_tree.currentItem()
        if curr_item is not None:
            data = curr_item.data(0, Qt.ItemDataRole.UserRole)
            if data and len(data) >= 2:
                ds_id = data[1]
        if ds_id is None:
            w = self.tab_widget.currentWidget()
            if isinstance(w, LayerTabWidget):
                ds_id = w.ds_id
        if ds_id is None:
            ids = self.workspace_manager.list_datasources()
            ds_id = ids[0] if ids else None
        if ds_id is None:
            QMessageBox.information(self, "提示", "请先打开至少一个数据源。")
            return
        self._open_reproject_datasource_dialog(ds_id)

    def _open_reproject_layer_dialog(
        self,
        ds_id: str,
        layer_name: str,
        tab: LayerTabWidget | None = None,
    ) -> None:
        """异步获取图层信息并弹出单图层坐标系转化配置窗口。

        参数：
            ds_id (str): 数据源标识。
            layer_name (str): 图层名称。
            tab (LayerTabWidget | None): 关联的图层标签页实例（用于读取筛选与选中状态）。

        返回：
            None
        """
        src_path = self.workspace_manager.get_path(ds_id) or ""
        worker = self.workspace_manager.get_worker(ds_id)
        active_tab = tab or self._open_tabs.get((ds_id, layer_name))

        def _show_dlg(info: LayerInfo) -> None:
            if info.geometry_kind == GeometryKind.NONE:
                QMessageBox.information(self, "提示", f"'{layer_name}' 为纯属性表，无法执行坐标系转化。")
                return
            has_filter = bool(active_tab and active_tab._active_where)
            sel_fids = sorted(active_tab._selected_fids) if active_tab else []
            where_sql = active_tab._active_where if active_tab else ""
            dlg = ReprojectDialog(
                mode="layer",
                source_path=src_path,
                layer_info=info,
                has_filter=has_filter,
                selected_count=len(sel_fids),
                recent_crs=self.settings.recent_crs,
                workspace_layers=self._collect_workspace_layer_crs(),
                arcgis_python_path=self.settings.arcgis_python_path,
                parent=self,
            )
            if dlg.exec() != ReprojectDialog.DialogCode.Accepted:
                return
            target_crs = dlg.target_crs()
            if target_crs is None:
                return
            self.settings.add_recent_crs(target_crs.name, target_crs.epsg, target_crs.wkt)
            self.settings.save()

            out_path = dlg.output_path()
            fmt = dlg.target_format()
            scope = dlg.selected_scope()
            src_override = dlg.source_crs_override()
            datum = dlg.datum_params()
            ow = dlg.overwrite()

            prog = QProgressDialog(f"正在转化图层 {layer_name}...", "取消", 0, max(1, info.feature_count), self)
            prog.setWindowTitle("坐标系转化进度")
            prog.setWindowModality(Qt.WindowModality.WindowModal)
            prog.setMinimumDuration(0)
            prog.show()

            def _on_prog(done: int, total: int, msg: str) -> None:
                prog.setMaximum(max(1, total))
                prog.setValue(min(done, max(1, total)))
                prog.setLabelText(msg)

            def _on_done(rep: ReprojectReport) -> None:
                prog.close()
                self._show_reproject_report(rep)

            def _on_err(exc: Exception) -> None:
                prog.close()
                if isinstance(exc, CancelledError):
                    _LOG.info("已取消图层 '%s' 的坐标系转化任务。", layer_name)
                    return
                QMessageBox.critical(self, "坐标系转化失败", str(exc))

            handle = worker.submit(
                lambda eng, tok, cb: reproject_layer(
                    eng,
                    layer_name,
                    target_crs,
                    out_path,
                    fmt,
                    scope=scope,
                    where_sql=where_sql,
                    selected_fids=sel_fids,
                    source_crs_override=src_override,
                    datum_params=datum,
                    overwrite=ow,
                    progress_cb=cb,
                    token=tok,
                    arcgis_python_path=self.settings.arcgis_python_path or None,
                ),
                TaskPriority.LOW,
                with_progress=True,
                on_finished=_on_done,
                on_failed=_on_err,
                on_progress=_on_prog,
            )
            prog.canceled.connect(handle.cancel)

        worker.submit(
            lambda eng, tok, ln=layer_name: eng.get_layer_info(ln),
            TaskPriority.HIGH,
            on_finished=_show_dlg,
            on_failed=lambda exc: QMessageBox.critical(self, "读取图层信息失败", str(exc)),
        )

    def _open_reproject_datasource_dialog(self, ds_id: str) -> None:
        """异步收集数据源内全部图层信息并弹出整库批量坐标系转化配置窗口。

        参数：
            ds_id (str): 数据源标识。

        返回：
            None
        """
        src_path = self.workspace_manager.get_path(ds_id) or ""
        worker = self.workspace_manager.get_worker(ds_id)

        def _collect_infos(eng, tok) -> list[LayerInfo]:
            cat = eng.get_catalog()
            names: list[str] = []

            def _walk(node: CatalogNode) -> None:
                if node.layer_name:
                    names.append(node.layer_name)
                for ch in node.children:
                    _walk(ch)

            _walk(cat)
            return [eng.get_layer_info(ln) for ln in names]

        def _show_dlg(infos: list[LayerInfo]) -> None:
            if not infos:
                QMessageBox.information(self, "提示", "该数据源中没有可处理的图层或表。")
                return
            dlg = ReprojectDialog(
                mode="datasource",
                source_path=src_path,
                layer_infos=infos,
                recent_crs=self.settings.recent_crs,
                workspace_layers=self._collect_workspace_layer_crs(),
                arcgis_python_path=self.settings.arcgis_python_path,
                parent=self,
            )
            if dlg.exec() != ReprojectDialog.DialogCode.Accepted:
                return
            target_crs = dlg.target_crs()
            if target_crs is None:
                return
            self.settings.add_recent_crs(target_crs.name, target_crs.epsg, target_crs.wkt)
            self.settings.save()

            sel_layers = dlg.selected_layers()
            out_path = dlg.output_path()
            fmt = dlg.target_format()
            if fmt not in ("gdb", "gpkg", "mdb"):
                fmt = "gdb"
            miss_mode = dlg.missing_crs_mode()
            def_src = dlg.default_source_crs()
            ov_all = dlg.source_crs_override()
            datum = dlg.datum_params()
            ow = dlg.overwrite()

            prog = QProgressDialog("正在批量转化坐标系...", "取消", 0, max(1, len(sel_layers)), self)
            prog.setWindowTitle("批量坐标系转化进度")
            prog.setWindowModality(Qt.WindowModality.WindowModal)
            prog.setMinimumDuration(0)
            prog.show()

            def _on_prog(done: int, total: int, msg: str) -> None:
                prog.setMaximum(max(1, total))
                prog.setValue(min(done, max(1, total)))
                prog.setLabelText(msg)

            def _on_done(rep: ReprojectReport) -> None:
                prog.close()
                self._show_reproject_report(rep)

            def _on_err(exc: Exception) -> None:
                prog.close()
                if isinstance(exc, CancelledError):
                    _LOG.info("已取消整库批量坐标系转化任务。")
                    return
                QMessageBox.critical(self, "批量坐标系转化失败", str(exc))

            handle = worker.submit(
                lambda eng, tok, cb: reproject_datasource(
                    eng,
                    sel_layers,
                    target_crs,
                    out_path,
                    target_format=fmt,
                    overwrite=ow,
                    missing_crs_mode=miss_mode,
                    default_source_crs=def_src,
                    override_all_source_crs=ov_all,
                    datum_params=datum,
                    progress_cb=cb,
                    token=tok,
                    arcgis_python_path=self.settings.arcgis_python_path or None,
                ),
                TaskPriority.LOW,
                with_progress=True,
                on_finished=_on_done,
                on_failed=_on_err,
                on_progress=_on_prog,
            )
            prog.canceled.connect(handle.cancel)

        worker.submit(
            _collect_infos,
            TaskPriority.HIGH,
            on_finished=_show_dlg,
            on_failed=lambda exc: QMessageBox.critical(self, "收集数据源图层失败", str(exc)),
        )

    def _show_reproject_report(self, report: ReprojectReport) -> None:
        """展示坐标系转化结果汇总报告并询问是否打开新输出。

        参数：
            report (ReprojectReport): 转换结果统计报告。

        返回：
            None
        """
        lines = [
            f"输出路径: {report.target_path}",
            f"重投影图层: {report.layers_reprojected} 个，原样复制: {report.layers_copied_as_is} 个，跳过图层: {report.layers_skipped} 个",
            f"成功转换要素: {report.total_features} 条，跳过异常要素: {report.skipped_features} 条",
        ]
        if report.domains_migrated:
            lines.append(f"迁移值域: {report.domains_migrated} 个")
        if report.mdb_engine_used:
            eng_txt = (
                "本机 ArcGIS 10.x (arcpy)"
                if report.mdb_engine_used == "arcpy"
                else "内置模板免 ArcGIS (pyodbc)"
            )
            lines.append(f"MDB 写入引擎: {eng_txt}")
        if report.linearized_curve_counts:
            lines.append(f"曲线离散化图层: {report.linearized_curve_counts}")
        if report.warnings:
            lines.append("\n告警信息（最多展示 8 条）:")
            lines.extend(f"- {w}" for w in report.warnings[:8])

        ans = QMessageBox.question(
            self,
            "坐标系转化完成",
            "\n".join(lines) + "\n\n是否立即在目录树中打开新输出文件？",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.open_path(str(report.target_path))

    def _update_status_bar(self) -> None:
        w = self.tab_widget.currentWidget()
        if isinstance(w, LayerTabWidget):
            crs_t, cnt_t, edit_t = w.status_summary_text()
            self.lbl_crs.setText(crs_t)
            self.lbl_counts.setText(cnt_t)
            self.lbl_edit.setText(edit_t)
        else:
            self.lbl_crs.setText("就绪")
            self.lbl_counts.setText("")
            self.lbl_edit.setText("")

    def _update_mouse_coords(self, wx: float, wy: float) -> None:
        self.lbl_coords.setText(f"X: {wx:.3f}  Y: {wy:.3f}")

    def toggle_theme(self) -> None:
        next_mode = "dark" if current_theme() == "light" else "light"
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, next_mode)
        self.settings.theme = next_mode

    def closeEvent(self, event) -> None:
        dirty_tabs = [
            w.layer_info.name
            for i in range(self.tab_widget.count())
            if isinstance((w := self.tab_widget.widget(i)), LayerTabWidget) and w.edit_session.has_dirty()
        ]
        if dirty_tabs:
            ans = QMessageBox.question(
                self,
                "未保存修改",
                f"以下图层有未保存的编辑：{', '.join(dirty_tabs)}\n确定放弃修改并退出？",
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        for i in range(self.tab_widget.count()):
            w = self.tab_widget.widget(i)
            if isinstance(w, LayerTabWidget):
                w.close_tab()
        for th in list(self._bg_convert_threads):
            th.cancel()
            if th.isRunning():
                th.wait(3000)
        self._bg_convert_threads.clear()
        self.workspace_manager.close_all()
        unsubscribe_logs(self.log_console.append_log)
        self.settings.window_width = self.width()
        self.settings.window_height = self.height()
        self.settings.save()
        super().closeEvent(event)
