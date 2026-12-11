"""Multi-datasource catalog tree widget supporting drag-and-drop and context actions."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QMenu, QTreeWidget, QTreeWidgetItem, QWidget

from arclite.core.models import CatalogNode, GeometryKind
from arclite.ui.theme import svg_icon

_SUPPORTED_EXTS = {".gdb", ".mdb", ".gpkg", ".shp", ".geojson", ".json"}


def _icon_for_node(node: CatalogNode, path: str = ""):
    if node.kind == "datasource":
        return svg_icon("mdb" if path.lower().endswith(".mdb") else "gdb")
    if node.kind == "dataset":
        return svg_icon("dataset", "#F59E0B")
    if node.kind == "table":
        return svg_icon("table", "#64748B")
    if node.geometry_kind in (GeometryKind.POINT, GeometryKind.MULTIPOINT):
        return svg_icon("point", "#10B981")
    if node.geometry_kind == GeometryKind.LINESTRING:
        return svg_icon("line", "#3B82F6")
    if node.geometry_kind == GeometryKind.POLYGON:
        return svg_icon("polygon", "#8B5CF6")
    return svg_icon("table")


class CatalogTreeWidget(QTreeWidget):
    """Left-dock tree showing mounted GDB/MDB/GPKG/SHP/GeoJSON datasources and layers."""

    paths_dropped = Signal(list)
    layer_activated = Signal(str, str)          # (ds_id, layer_name)
    upgrade_requested = Signal(str)             # (ds_id)
    convert_datasource_requested = Signal(str)  # (ds_id)
    convert_layer_requested = Signal(str, str)  # (ds_id, layer_name)
    export_schema_requested = Signal(str, str)  # (ds_id, layer_name)
    reproject_layer_requested = Signal(str, str)       # (ds_id, layer_name)
    reproject_datasource_requested = Signal(str)       # (ds_id)
    refresh_requested = Signal(str)             # (ds_id)
    close_datasource_requested = Signal(str)    # (ds_id)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QTreeWidget.DragDropMode.DropOnly)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._ds_items: dict[str, QTreeWidgetItem] = {}
        self._ds_paths: dict[str, str] = {}
        self.itemDoubleClicked.connect(self._on_double_click)
        self.customContextMenuRequested.connect(self._on_context_menu)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        paths: list[str] = []
        for url in urls:
            p = Path(url.toLocalFile())
            if p.suffix.lower() in _SUPPORTED_EXTS:
                paths.append(str(p))
        if paths:
            self.paths_dropped.emit(paths)
            event.acceptProposedAction()

    def set_datasource(self, ds_id: str, root_node: CatalogNode, path: str) -> None:
        self.remove_datasource(ds_id)
        self._ds_paths[ds_id] = path
        top = QTreeWidgetItem([root_node.label])
        top.setToolTip(0, path)
        top.setIcon(0, _icon_for_node(root_node, path))
        top.setData(0, Qt.ItemDataRole.UserRole, ("datasource", ds_id, None))
        self._populate_children(top, root_node.children, ds_id)
        self.addTopLevelItem(top)
        top.setExpanded(True)
        self._ds_items[ds_id] = top

    def _populate_children(self, parent_item: QTreeWidgetItem, children: list[CatalogNode], ds_id: str) -> None:
        for child in children:
            item = QTreeWidgetItem([child.label])
            item.setIcon(0, _icon_for_node(child))
            item.setData(0, Qt.ItemDataRole.UserRole, (child.kind, ds_id, child.layer_name))
            parent_item.addChild(item)
            if child.children:
                self._populate_children(item, child.children, ds_id)
                item.setExpanded(True)

    def remove_datasource(self, ds_id: str) -> None:
        item = self._ds_items.pop(ds_id, None)
        self._ds_paths.pop(ds_id, None)
        if item is not None:
            idx = self.indexOfTopLevelItem(item)
            if idx >= 0:
                self.takeTopLevelItem(idx)

    def _on_double_click(self, item: QTreeWidgetItem, _col: int) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        kind, ds_id, layer_name = data
        if kind in ("layer", "table") and layer_name:
            self.layer_activated.emit(ds_id, layer_name)

    def _on_context_menu(self, pos) -> None:
        item = self.itemAt(pos)
        if item is None:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        kind, ds_id, layer_name = data
        menu = QMenu(self)
        if kind in ("layer", "table") and layer_name:
            act_open = menu.addAction("打开图层/表")
            act_open.triggered.connect(lambda: self.layer_activated.emit(ds_id, layer_name))
            act_conv = menu.addAction("格式转换 (GDB/MDB/SHP/GPKG)...")
            act_conv.triggered.connect(lambda: self.convert_layer_requested.emit(ds_id, layer_name))
            if kind == "layer":
                act_reproj = menu.addAction("坐标系转化...")
                act_reproj.triggered.connect(lambda: self.reproject_layer_requested.emit(ds_id, layer_name))
            act_dict = menu.addAction("导出表结构为 Excel 字典")
            act_dict.triggered.connect(lambda: self.export_schema_requested.emit(ds_id, layer_name))
        elif kind == "datasource":
            act_conv_all = menu.addAction("格式转换 (GDB/MDB/SHP/GPKG)...")
            act_reproj_all = menu.addAction("批量坐标系转化...")
            act_ref = menu.addAction("刷新目录")
            act_cls = menu.addAction("移除数据源")
            act_conv_all.triggered.connect(lambda: self.convert_datasource_requested.emit(ds_id))
            act_reproj_all.triggered.connect(lambda: self.reproject_datasource_requested.emit(ds_id))
            act_ref.triggered.connect(lambda: self.refresh_requested.emit(ds_id))
            act_cls.triggered.connect(lambda: self.close_datasource_requested.emit(ds_id))
        if not menu.isEmpty():
            menu.exec(self.viewport().mapToGlobal(pos))
