"""Single-layer workbench tab: Split/Table/Schema/Map modes, SQL filter, edit session, and Table<->Map linking."""

from __future__ import annotations

from collections import deque
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from arclite.core.data_exporter import ExportScope, MissingCrsPolicy, export_layer_data
from arclite.core.datasource_worker import DataSourceWorker, TaskHandle, TaskPriority
from arclite.core.edit_session import EditSession
from arclite.core.errors import CancelledError, PartialCommitError
from arclite.core.excel_schema import export_blank_template, export_schema_to_excel
from arclite.core.models import FieldSpec, GeometryKind, LayerInfo
from arclite.core.tool_registry import LayerToolContext, ToolRegistry
from arclite.render.spatial_index import SpatialIndex
from arclite.ui.attr_table_view import AttrTableView
from arclite.ui.dialogs.excel_import_dialog import ExcelImportDialog
from arclite.ui.dialogs.export_dialog import ExportDialog
from arclite.ui.dialogs.feature_info_dialog import FeatureInfoDialog
from arclite.ui.dialogs.field_dialog import FieldDialog
from arclite.ui.dialogs.style_label_dialog import StyleLabelDialog
from arclite.ui.map_canvas import VectorCanvasWidget
from arclite.ui.schema_editor_view import SchemaEditorView
from arclite.ui.theme import svg_icon
from arclite.utils.logger import get_logger

_LOG = get_logger("arclite.ui.layer_tab")


class LayerTabWidget(QWidget):
    """Workbench tab for a single vector layer or standalone attribute table."""

    status_summary_changed = Signal()
    mouse_coords_changed = Signal(float, float)
    upgrade_requested = Signal(str)  # ds_id

    def __init__(
        self,
        ds_id: str,
        layer_info: LayerInfo,
        worker: DataSourceWorker,
        tool_registry: ToolRegistry,
        page_size: int = 1000,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ds_id = ds_id
        self.layer_info = layer_info
        self._worker = worker
        self._tool_registry = tool_registry
        self.edit_session = EditSession()
        self._has_geometry = layer_info.geometry_kind != GeometryKind.NONE
        self.current_mode = "split" if self._has_geometry else "table"
        self._active_where = ""
        self._sql_history: deque[str] = deque(maxlen=10)
        self._geom_handle: TaskHandle | None = None
        self._spatial_index = SpatialIndex()
        self._all_fids: list[int] = []
        self._filtered_fids: list[int] = []
        self._selected_fids: set[int] = set()
        self._syncing = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # Top mode & edit toolbar
        top_bar = QHBoxLayout()
        self.btn_mode_split = QToolButton()
        self.btn_mode_split.setText("图文分屏")
        self.btn_mode_split.setCheckable(True)
        self.btn_mode_split.setEnabled(self._has_geometry)
        self.btn_mode_table = QToolButton()
        self.btn_mode_table.setText("纯属性表")
        self.btn_mode_table.setCheckable(True)
        self.btn_mode_schema = QToolButton()
        self.btn_mode_schema.setText("表结构")
        self.btn_mode_schema.setCheckable(True)
        self.btn_mode_map = QToolButton()
        self.btn_mode_map.setText("纯图形")
        self.btn_mode_map.setCheckable(True)
        self.btn_mode_map.setEnabled(self._has_geometry)

        self.btn_mode_split.clicked.connect(lambda: self.set_view_mode("split"))
        self.btn_mode_table.clicked.connect(lambda: self.set_view_mode("table"))
        self.btn_mode_schema.clicked.connect(lambda: self.set_view_mode("schema"))
        self.btn_mode_map.clicked.connect(lambda: self.set_view_mode("map"))

        for b in (self.btn_mode_split, self.btn_mode_table, self.btn_mode_schema, self.btn_mode_map):
            top_bar.addWidget(b)

        top_bar.addSpacing(14)
        self.btn_edit = QToolButton()
        self.btn_edit.setText("开启编辑")
        self.btn_edit.setCheckable(True)
        self.btn_edit.setEnabled(layer_info.capabilities.edit_attributes)
        self.btn_edit.toggled.connect(self.toggle_edit_mode)

        self.btn_save = QPushButton("保存修改")
        self.btn_save.setEnabled(False)
        self.btn_save.clicked.connect(self.save_edits)
        self.btn_revert = QPushButton("撤销")
        self.btn_revert.setEnabled(False)
        self.btn_revert.clicked.connect(self.revert_edits)
        self.btn_export = QPushButton("导出...")
        self.btn_export.clicked.connect(self._open_export_dialog)

        for w in (self.btn_edit, self.btn_save, self.btn_revert, self.btn_export):
            top_bar.addWidget(w)

        self._tool_buttons: dict[str, QPushButton] = {}
        for spec in self._tool_registry.list_tools():
            if spec.requires_geometry and not self._has_geometry:
                continue
            tb = QPushButton(spec.title)
            if spec.icon_name:
                tb.setIcon(svg_icon(spec.icon_name))
            tb.clicked.connect(
                lambda _=False, s=spec: s.callback(LayerToolContext(self.ds_id, self.layer_info.name, self))
            )
            self._tool_buttons[spec.tool_id] = tb
            top_bar.addWidget(tb)

        top_bar.addStretch()
        layout.addLayout(top_bar)

        # SQL filter bar
        sql_bar = QHBoxLayout()
        sql_bar.addWidget(QLabel("SQL 筛选 (WHERE):"))
        self.field_insert_combo = QComboBox()
        self.field_insert_combo.addItem("+ 插入字段", "")
        for f in layer_info.fields:
            self.field_insert_combo.addItem(f.name, f.name)
        self.field_insert_combo.activated.connect(self._insert_field_into_sql)
        sql_bar.addWidget(self.field_insert_combo)

        self.sql_edit = QLineEdit()
        self.sql_edit.setPlaceholderText(f"例如: DLBM = '0101' ({layer_info.capabilities.sql_dialect})")
        self.sql_edit.returnPressed.connect(self.apply_sql_filter)
        sql_bar.addWidget(self.sql_edit, 1)

        btn_apply_sql = QPushButton("应用筛选")
        btn_apply_sql.clicked.connect(self.apply_sql_filter)
        btn_clear_sql = QPushButton("清除")
        btn_clear_sql.clicked.connect(self.clear_sql_filter)
        sql_bar.addWidget(btn_apply_sql)
        sql_bar.addWidget(btn_clear_sql)
        layout.addLayout(sql_bar)

        # Views
        self.attr_view = AttrTableView(layer_info, worker, self.edit_session, page_size=page_size, parent=self)
        self.schema_view = SchemaEditorView(layer_info, parent=self)
        self.map_canvas = VectorCanvasWidget(parent=self)
        self.map_canvas.set_spatial_index(self._spatial_index)

        self.split_container = QSplitter(Qt.Orientation.Vertical)
        self.split_container.addWidget(self.map_canvas)
        self.split_container.addWidget(self.attr_view)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.split_container)
        self.stack.addWidget(self.schema_view)
        layout.addWidget(self.stack, 1)

        self._wire_signals()
        self.set_view_mode(self.current_mode)
        self._load_initial_fids_and_geometry()

    def _wire_signals(self) -> None:
        self.attr_view.selection_fids_changed.connect(self._on_table_selection_changed)
        self.attr_view.locate_fid_requested.connect(self._locate_fid_on_map)
        self.attr_view.feature_detail_requested.connect(self._show_feature_detail)
        self.attr_view.dirty_state_changed.connect(self._refresh_edit_buttons)

        self.map_canvas.selection_changed.connect(self._on_map_selection_changed)
        self.map_canvas.mouse_coords_changed.connect(self.mouse_coords_changed.emit)
        self.map_canvas.feature_info_requested.connect(self._show_feature_detail)
        self.map_canvas.style_dialog_requested.connect(self._open_style_dialog)
        self.map_canvas.cancel_load_requested.connect(self._cancel_geometry_load)

        self.schema_view.add_field_requested.connect(self._on_add_field)
        self.schema_view.alter_field_requested.connect(self._on_alter_field)
        self.schema_view.delete_fields_requested.connect(self._on_delete_fields)
        self.schema_view.export_dict_requested.connect(self._on_export_dict)
        self.schema_view.download_template_requested.connect(self._on_download_template)
        self.schema_view.import_excel_requested.connect(self._on_import_excel)
        self.schema_view.upgrade_requested.connect(lambda: self.upgrade_requested.emit(self.ds_id))

    def set_view_mode(self, mode: str) -> None:
        if mode in ("split", "map") and not self._has_geometry:
            mode = "table"
        self.current_mode = mode
        self.btn_mode_split.setChecked(mode == "split")
        self.btn_mode_table.setChecked(mode == "table")
        self.btn_mode_schema.setChecked(mode == "schema")
        self.btn_mode_map.setChecked(mode == "map")

        if mode == "split":
            self.stack.setCurrentWidget(self.split_container)
            self.map_canvas.setVisible(True)
            self.attr_view.setVisible(True)
            self.split_container.setSizes([380, 320])
        elif mode == "table":
            self.stack.setCurrentWidget(self.split_container)
            self.map_canvas.setVisible(False)
            self.attr_view.setVisible(True)
        elif mode == "schema":
            self.stack.setCurrentWidget(self.schema_view)
        elif mode == "map":
            self.stack.setCurrentWidget(self.split_container)
            self.map_canvas.setVisible(True)
            self.attr_view.setVisible(False)

    def _load_initial_fids_and_geometry(self) -> None:
        lname = self.layer_info.name
        self._worker.submit(
            lambda eng, tok, ln=lname: eng.query_fids(ln, None),
            TaskPriority.HIGH,
            on_finished=self._on_initial_fids_loaded,
            on_failed=lambda exc: _LOG.error("加载 FID 列表失败: %s", exc),
        )
        if self._has_geometry:
            self._start_geometry_stream()

    def _on_initial_fids_loaded(self, fids: list[int]) -> None:
        self._all_fids = list(fids)
        self._filtered_fids = list(fids)
        self.attr_view.set_fids(fids)
        self.status_summary_changed.emit()

    def _start_geometry_stream(self) -> None:
        self._cancel_geometry_load()
        self._spatial_index.clear()
        lname = self.layer_info.name
        total = max(1, self.layer_info.feature_count)
        self.map_canvas.set_loading_progress(0, total, True)

        def _stream(eng, tok, emit_prog):
            loaded = 0
            first_zoom = False
            for batch in eng.iter_geometries(lname, None, tok, batch_size=2000):
                self._spatial_index.add_batch(batch)
                loaded += len(batch)
                emit_prog(loaded, total, "")
                if not first_zoom and self._spatial_index.feature_count > 0:
                    first_zoom = True
            return loaded

        def _on_prog(cur: int, tot: int, _msg: str) -> None:
            self.map_canvas.set_loading_progress(cur, tot, True)
            if self.map_canvas.viewport.units_per_pixel == 1.0 and self._spatial_index.get_extent():
                self.map_canvas.zoom_to_full()

        def _on_done(_cnt: int) -> None:
            self.map_canvas.set_loading_progress(total, total, False)
            self.map_canvas.zoom_to_full()

        def _on_err(exc: Exception) -> None:
            self.map_canvas.set_loading_progress(0, total, False)
            if not isinstance(exc, CancelledError):
                _LOG.error("矢量索引加载失败: %s", exc)

        self._geom_handle = self._worker.submit(
            _stream,
            TaskPriority.LOW,
            with_progress=True,
            on_finished=_on_done,
            on_failed=_on_err,
            on_progress=_on_prog,
        )

    def _cancel_geometry_load(self) -> None:
        if self._geom_handle is not None and not self._geom_handle.is_done:
            self._geom_handle.cancel()

    def _insert_field_into_sql(self, idx: int) -> None:
        fname = self.field_insert_combo.itemData(idx)
        if fname:
            self.sql_edit.insert(fname + " ")
            self.field_insert_combo.setCurrentIndex(0)

    def apply_sql_filter(self) -> None:
        where = self.sql_edit.text().strip()
        if where and where not in self._sql_history:
            self._sql_history.appendleft(where)
        self._active_where = where
        lname = self.layer_info.name
        self._worker.submit(
            lambda eng, tok, ln=lname, w=where: eng.query_fids(ln, w or None),
            TaskPriority.HIGH,
            on_finished=self._on_sql_filtered,
            on_failed=lambda exc: QMessageBox.warning(self, "SQL 筛选错误", str(exc)),
        )

    def clear_sql_filter(self) -> None:
        self.sql_edit.clear()
        self._active_where = ""
        self._filtered_fids = list(self._all_fids)
        self.attr_view.set_fids(self._all_fids)
        self.map_canvas.set_filtered_fids(None)
        self.status_summary_changed.emit()

    def _on_sql_filtered(self, fids: list[int]) -> None:
        self._filtered_fids = list(fids)
        self.attr_view.set_fids(fids)
        self.map_canvas.set_filtered_fids(set(fids) if self._active_where else None)
        if self._active_where and fids and self._has_geometry:
            self.map_canvas.zoom_to_fids(fids)
        self.status_summary_changed.emit()

    def toggle_edit_mode(self, checked: bool) -> None:
        if checked and self.layer_info.capabilities.atomic_file_rewrite:
            self._worker.submit(
                lambda eng, tok: bool(getattr(eng, "is_large_geojson", False)),
                TaskPriority.HIGH,
                on_finished=lambda large: QMessageBox.information(
                    self,
                    "大文件 GeoJSON 提示",
                    "当前 GeoJSON 文件超过 50 MB，保存修改时将完整重写文件，耗时可能较长。",
                )
                if large
                else None,
            )
        if not checked and self.edit_session.has_dirty():
            reply = QMessageBox.question(
                self,
                "未保存的编辑",
                f"当前有 {self.edit_session.dirty_count()} 项未保存修改，是否保存？",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Cancel:
                self.btn_edit.blockSignals(True)
                self.btn_edit.setChecked(True)
                self.btn_edit.blockSignals(False)
                return
            if reply == QMessageBox.StandardButton.Save:
                self.save_edits()
            else:
                self.revert_edits()
        self.edit_session.is_active = checked
        self._refresh_edit_buttons()

    def _refresh_edit_buttons(self) -> None:
        dirty = self.edit_session.has_dirty()
        self.btn_save.setEnabled(dirty)
        self.btn_revert.setEnabled(dirty)
        self.status_summary_changed.emit()

    def save_edits(self) -> None:
        try:
            batch = self.edit_session.build_batch(self.layer_info)
        except Exception as exc:
            QMessageBox.warning(self, "数据校验未通过", str(exc))
            return
        lname = self.layer_info.name

        def _on_ok(res) -> None:
            had_deletes = res.committed_deletes > 0
            self.edit_session.revert_all()
            self._refresh_edit_buttons()
            if res.backup_path:
                _LOG.info("已自动备份 MDB 至: %s", res.backup_path)
            _LOG.info("保存成功: 更新 %d 项, 删除 %d 行", res.committed_updates, res.committed_deletes)
            self._reload_layer_after_mutation(reload_geometry=had_deletes)

        def _on_err(exc: Exception) -> None:
            if isinstance(exc, PartialCommitError):
                self.edit_session.reconcile_partial_commit(exc.committed_fids)
                self.attr_view.model.invalidate_cache()
                self._refresh_edit_buttons()
            QMessageBox.critical(self, "保存失败", str(exc))

        self._worker.submit(
            lambda eng, tok, ln=lname, b=batch: eng.commit_edits(ln, b),
            TaskPriority.HIGH,
            on_finished=_on_ok,
            on_failed=_on_err,
        )

    def revert_edits(self) -> None:
        self.edit_session.revert_all()
        self.attr_view.model.invalidate_cache()
        self._refresh_edit_buttons()

    def can_modify_schema_safely(self) -> bool:
        return not self.edit_session.has_dirty()

    def _ensure_clean_for_ddl(self) -> bool:
        try:
            self.edit_session.assert_clean_for_schema_change()
            return True
        except Exception as exc:
            QMessageBox.warning(self, "请先处理属性编辑", str(exc))
            return False

    def _reload_layer_after_mutation(self, reload_geometry: bool = False) -> None:
        lname = self.layer_info.name
        w = self._active_where

        def _fetch(eng, tok):
            return eng.get_layer_info(lname), eng.query_fids(lname, None), eng.query_fids(lname, w or None)

        def _on_ok(res) -> None:
            info, all_fids, fids = res
            self.layer_info = info
            self._all_fids = list(all_fids)
            self._filtered_fids = list(fids)
            self._selected_fids &= set(all_fids)
            self.attr_view.update_layer_info(info)
            self.schema_view.set_layer_info(info)
            self.attr_view.set_fids(fids)

            self.field_insert_combo.clear()
            self.field_insert_combo.addItem("+ 插入字段", "")
            for f in info.fields:
                self.field_insert_combo.addItem(f.name, f.name)

            lbl_field = self.map_canvas.canvas_view.style.label_field
            if lbl_field and lbl_field not in {f.name for f in info.fields}:
                self.map_canvas.set_labels(None)

            if reload_geometry and self._has_geometry:
                self._start_geometry_stream()
            self.status_summary_changed.emit()

        self._worker.submit(
            _fetch,
            TaskPriority.HIGH,
            on_finished=_on_ok,
            on_failed=lambda exc: _LOG.error("刷新图层 '%s' 元数据失败: %s", lname, exc),
        )

    def _on_add_field(self) -> None:
        if not self._ensure_clean_for_ddl():
            return
        dlg = FieldDialog(
            self.layer_info.capabilities,
            {f.name for f in self.layer_info.fields},
            existing_fields_order=[f.name for f in self.layer_info.fields],
            parent=self,
        )
        if dlg.exec() == FieldDialog.DialogCode.Accepted:
            spec = dlg.build_field_spec()
            pos_after = dlg.insert_after()
            lname = self.layer_info.name
            self._worker.submit(
                lambda eng, tok, ln=lname, sp=spec, pa=pos_after: eng.add_fields(ln, [sp], insert_after=pa),
                TaskPriority.HIGH,
                on_finished=lambda _: self._reload_layer_after_mutation(),
                on_failed=lambda exc: QMessageBox.critical(self, "新增字段失败", str(exc)),
            )

    def _on_alter_field(self, old_spec: FieldSpec) -> None:
        if not self._ensure_clean_for_ddl():
            return
        dlg = FieldDialog(
            self.layer_info.capabilities,
            {f.name for f in self.layer_info.fields},
            initial_spec=old_spec,
            parent=self,
        )
        if dlg.exec() == FieldDialog.DialogCode.Accepted:
            new_spec = dlg.build_field_spec()
            lname = self.layer_info.name
            self._worker.submit(
                lambda eng, tok, ln=lname, on=old_spec.name, ns=new_spec: eng.alter_field(ln, on, ns),
                TaskPriority.HIGH,
                on_finished=lambda _: self._reload_layer_after_mutation(),
                on_failed=lambda exc: QMessageBox.critical(self, "修改字段失败", str(exc)),
            )

    def _on_delete_fields(self, names: list[str]) -> None:
        if not self._ensure_clean_for_ddl():
            return
        reply = QMessageBox.question(self, "确认删除字段", f"确定永久删除以下 {len(names)} 个字段？\n{', '.join(names)}")
        if reply != QMessageBox.StandardButton.Yes:
            return
        lname = self.layer_info.name
        self._worker.submit(
            lambda eng, tok, ln=lname, ns=names: eng.delete_fields(ln, ns),
            TaskPriority.HIGH,
            on_finished=lambda _: self._reload_layer_after_mutation(),
            on_failed=lambda exc: QMessageBox.critical(self, "删除字段失败", str(exc)),
        )

    def _on_export_dict(self) -> None:
        fp, _ = QFileDialog.getSaveFileName(self, "导出 Excel 数据字典", f"{self.layer_info.name}_表结构.xlsx", "Excel (*.xlsx)")
        if fp:
            try:
                export_schema_to_excel(self.layer_info, Path(fp))
                _LOG.info("已导出表结构字典: %s", fp)
            except Exception as exc:
                QMessageBox.critical(self, "导出失败", str(exc))

    def _on_download_template(self) -> None:
        fp, _ = QFileDialog.getSaveFileName(self, "保存 Excel 建表模板", "ArcLite_建表模板.xlsx", "Excel (*.xlsx)")
        if fp:
            try:
                export_blank_template(Path(fp))
            except Exception as exc:
                QMessageBox.critical(self, "保存模板失败", str(exc))

    def _on_import_excel(self) -> None:
        if not self._ensure_clean_for_ddl():
            return
        dlg = ExcelImportDialog(self.layer_info, parent=self)
        if dlg.exec() == ExcelImportDialog.DialogCode.Accepted:
            specs = dlg.valid_fields_to_add()
            if specs:
                lname = self.layer_info.name
                self._worker.submit(
                    lambda eng, tok, ln=lname, sps=specs: eng.add_fields(ln, sps),
                    TaskPriority.HIGH,
                    on_finished=lambda _: self._reload_layer_after_mutation(),
                    on_failed=lambda exc: QMessageBox.critical(self, "批量建字段失败", str(exc)),
                )

    def _on_table_selection_changed(self, fids: set[int]) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            self._selected_fids = set(fids)
            self.map_canvas.set_selected_fids(fids)
            self.status_summary_changed.emit()
        finally:
            self._syncing = False

    def _on_map_selection_changed(self, fids: set[int]) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            self._selected_fids = set(fids)
            self.attr_view.select_and_scroll_to_fids(fids)
            self.status_summary_changed.emit()
        finally:
            self._syncing = False

    def _locate_fid_on_map(self, fid: int) -> None:
        if self._has_geometry:
            self.map_canvas.zoom_to_fids([fid], pulse_fid=fid)

    def _show_feature_detail(self, fid: int) -> None:
        lname = self.layer_info.name
        unit = self.layer_info.crs.unit_name if self.layer_info.crs else ""

        def _on_ok(res) -> None:
            ginfo, attrs = res
            dlg = FeatureInfoDialog(fid, ginfo, attrs, unit_name=unit, parent=self)
            dlg.exec()

        self._worker.submit(
            lambda eng, tok, ln=lname, f=fid: eng.get_feature_detail(ln, f),
            TaskPriority.HIGH,
            on_finished=_on_ok,
        )

    def _open_style_dialog(self) -> None:
        dlg = StyleLabelDialog(
            self.map_canvas.canvas_view.style,
            [f.name for f in self.layer_info.fields],
            parent=self,
        )
        if dlg.exec() == StyleLabelDialog.DialogCode.Accepted:
            style = dlg.build_style()
            self.map_canvas.set_style(style)
            if style.label_field:
                lname = self.layer_info.name
                lf = style.label_field

                def _fetch_labels(eng, tok):
                    lmap: dict[int, str] = {}
                    idx = next(i for i, f in enumerate(self.layer_info.fields) if f.name == lf)
                    for batch in eng.iter_features(lname, self._active_where or None, include_geom=False, token=tok):
                        for fid, attrs, _, _ in batch:
                            if attrs[idx] is not None:
                                lmap[fid] = str(attrs[idx])
                    return lmap

                self._worker.submit(
                    _fetch_labels,
                    TaskPriority.LOW,
                    on_finished=lambda lmap: self.map_canvas.set_labels(lmap),
                )
            else:
                self.map_canvas.set_labels(None)

    def _open_export_dialog(self) -> None:
        dlg = ExportDialog(
            self.layer_info.name,
            has_filter=bool(self._active_where),
            selected_count=len(self._selected_fids),
            parent=self,
        )
        if dlg.exec() != ExportDialog.DialogCode.Accepted:
            return
        fmt = dlg.selected_format()
        scope = dlg.selected_scope()
        out_path = dlg.output_path()
        inc_geom = dlg.include_geom_summary()
        shp_enc = dlg.shp_encoding()
        policy = MissingCrsPolicy.FAIL
        if fmt == "geojson" and (self.layer_info.crs is None or not self.layer_info.crs.wkt):
            ans = QMessageBox.question(self, "缺失坐标系", "当前图层无坐标系，是否原样导出为 GeoJSON？")
            if ans != QMessageBox.StandardButton.Yes:
                return
            policy = MissingCrsPolicy.EXPORT_AS_IS

        lname = self.layer_info.name
        where = self._active_where or None
        sel = sorted(self._selected_fids)
        win_settings = getattr(self.window(), "settings", None)
        arc_py = getattr(win_settings, "arcgis_python_path", "") or None
        self._worker.submit(
            lambda eng, tok: export_layer_data(
                eng,
                lname,
                out_path,
                fmt,
                scope,
                where,
                sel,
                inc_geom,
                policy,
                token=tok,
                shp_encoding=shp_enc,
                arcgis_python_path=arc_py,
            ),
            TaskPriority.LOW,
            on_finished=lambda cnt: QMessageBox.information(self, "导出完成", f"成功导出 {cnt} 条记录至:\n{out_path}"),
            on_failed=lambda exc: QMessageBox.critical(self, "导出失败", str(exc)),
        )

    def status_summary_text(self) -> tuple[str, str, str]:
        crs = self.layer_info.crs
        crs_txt = f"坐标系: {crs.name}" + (f" (EPSG:{crs.epsg})" if crs.epsg else "") if crs else "坐标系: 无"
        cnt_txt = f"总数: {len(self._all_fids)} | 筛选: {len(self._filtered_fids)} | 选中: {len(self._selected_fids)}"
        edit_txt = f"未保存修改: {self.edit_session.dirty_count()} 项" if self.edit_session.has_dirty() else ("编辑中" if self.edit_session.is_active else "只读")
        return crs_txt, cnt_txt, edit_txt

    def close_tab(self) -> None:
        self._cancel_geometry_load()
