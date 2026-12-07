"""Main IDE-style desktop window coordinating CatalogTree, LayerTabs, LogConsole, and StatusBar."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QTabWidget,
    QWidget,
)

from arclite.core.datasource_worker import TaskPriority
from arclite.core.excel_schema import export_schema_to_excel
from arclite.core.mdb_upgrader import upgrade_engine_to_target
from arclite.core.models import CatalogNode, LayerInfo
from arclite.core.tool_registry import ToolRegistry
from arclite.core.workspace_manager import WorkspaceManager
from arclite.ui.catalog_tree import CatalogTreeWidget
from arclite.ui.dialogs.upgrade_dialog import UpgradeDialog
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


class MainWindow(QMainWindow):
    """ArcLite main desktop window."""

    def __init__(self, settings: AppSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings or AppSettings.load()
        self.workspace_manager = WorkspaceManager(self)
        self.tool_registry = ToolRegistry()
        self._open_tabs: dict[tuple[str, str], LayerTabWidget] = {}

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

        tb = self.addToolBar("主工具栏")
        tb.setMovable(False)
        tb.addAction(act_open_gdb)
        tb.addAction(act_open_file)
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
        self.catalog_tree.export_schema_requested.connect(self._export_schema_from_tree)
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
            dlg = UpgradeDialog(names, src_path, parent=self)
            if dlg.exec() != UpgradeDialog.DialogCode.Accepted:
                return
            sel = dlg.selected_layers()
            out_path = dlg.target_path()
            fmt = dlg.target_format()
            ow = dlg.overwrite()
            if not sel:
                return
            worker.submit(
                lambda eng, tok: upgrade_engine_to_target(eng, sel, out_path, fmt, overwrite=ow, token=tok),
                TaskPriority.LOW,
                on_finished=lambda rep: self._on_upgrade_done(rep),
                on_failed=lambda exc: QMessageBox.critical(self, "升级失败", str(exc)),
            )

        worker.submit(_collect_names, TaskPriority.HIGH, on_finished=_show_dlg)

    def _on_upgrade_done(self, report) -> None:
        msg = f"升级完成！共迁移 {report.layers_migrated} 个图层、{report.total_features} 条要素、{report.domains_migrated} 个值域。"
        if report.linearized_curve_counts:
            msg += f"\n曲线离散化图层: {report.linearized_curve_counts}"
        if report.warnings:
            msg += "\n警告:\n" + "\n".join(report.warnings[:5])
        ans = QMessageBox.question(self, "升级成功", msg + "\n\n是否立即在目录树中打开新数据库？")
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
        self.workspace_manager.close_all()
        unsubscribe_logs(self.log_console.append_log)
        self.settings.window_width = self.width()
        self.settings.window_height = self.height()
        self.settings.save()
        super().closeEvent(event)
