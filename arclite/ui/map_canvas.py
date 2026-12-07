"""Offline 60fps vector canvas widget with offscreen QPixmap caching, debounce, and selection."""

from __future__ import annotations

from typing import Iterable

from PySide6.QtCore import QPointF, QRectF, QRunnable, Qt, QThreadPool, QTimer, Signal, QObject
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen, QPixmap, QWheelEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from arclite.render.renderer import LayerStyle, MapRenderer
from arclite.render.spatial_index import SpatialIndex
from arclite.render.viewport import ViewportTransform


class _RenderSignals(QObject):
    done = Signal(int, QImage, object)  # (generation, image, viewport_snapshot)


class _RenderJob(QRunnable):
    def __init__(self, gen: int, index: SpatialIndex, vp: ViewportTransform, style: LayerStyle, renderer: MapRenderer) -> None:
        super().__init__()
        self.gen = gen
        self.index = index
        self.vp = vp
        self.style = style
        self.renderer = renderer
        self.signals = _RenderSignals()

    def run(self) -> None:
        img = self.renderer.render_base_image(self.index, self.vp, self.style)
        self.signals.done.emit(self.gen, img, self.vp)


class _CanvasSurface(QWidget):
    selection_changed = Signal(set)
    mouse_coords_changed = Signal(float, float)
    feature_info_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.index = SpatialIndex()
        self.viewport = ViewportTransform(0.0, 0.0, 1.0, 800, 600)
        self.style = LayerStyle()
        self.renderer = MapRenderer()
        self.tool_mode = "pan"  # pan | select | box
        self.selected_fids: set[int] = set()
        self.pulse_fid: int | None = None
        self.labels: dict[int, str] | None = None

        self._cached_pixmap: QPixmap | None = None
        self._cached_vp: ViewportTransform | None = None
        self._render_gen = 0
        self._dragging = False
        self._last_pos = QPointF()
        self._box_start: QPointF | None = None
        self._box_end: QPointF | None = None

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(60)
        self._debounce_timer.timeout.connect(self._trigger_async_render)

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setSingleShot(True)
        self._pulse_timer.setInterval(300)
        self._pulse_timer.timeout.connect(self._clear_pulse)

    def resizeEvent(self, event) -> None:
        self.viewport.width = max(1, self.width())
        self.viewport.height = max(1, self.height())
        self._debounce_timer.start()
        super().resizeEvent(event)

    def schedule_render(self, immediate: bool = False) -> None:
        if immediate:
            self._trigger_async_render()
        else:
            self._debounce_timer.start()

    def _trigger_async_render(self) -> None:
        if self.width() <= 0 or self.height() <= 0:
            return
        self._render_gen += 1
        gen = self._render_gen
        vp_snap = self.viewport.copy()
        job = _RenderJob(gen, self.index, vp_snap, self.style, self.renderer)
        job.signals.done.connect(self._on_render_done)
        QThreadPool.globalInstance().start(job)

    def _on_render_done(self, gen: int, img: QImage, vp_snap: ViewportTransform) -> None:
        if gen != self._render_gen:
            return
        self._cached_pixmap = QPixmap.fromImage(img)
        self._cached_vp = vp_snap
        self.update()

    def _clear_pulse(self) -> None:
        self.pulse_fid = None
        self.update()

    def start_pulse(self, fid: int) -> None:
        self.pulse_fid = fid
        self._pulse_timer.start()
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#FFFFFF"))

        if self._cached_pixmap is not None and self._cached_vp is not None:
            cvp = self._cached_vp
            # Transform cached frame to current viewport for instant 60fps pan/zoom feedback
            w_tl_x, w_tl_y = cvp.screen_to_world(0.0, 0.0)
            w_br_x, w_br_y = cvp.screen_to_world(float(cvp.width), float(cvp.height))
            s_tl_x, s_tl_y = self.viewport.world_to_screen(w_tl_x, w_tl_y)
            s_br_x, s_br_y = self.viewport.world_to_screen(w_br_x, w_br_y)
            target_rect = QRectF(s_tl_x, s_tl_y, s_br_x - s_tl_x, s_br_y - s_tl_y)
            painter.drawPixmap(target_rect, self._cached_pixmap, QRectF(self._cached_pixmap.rect()))

        self.renderer.paint_overlay(
            painter, self.index, self.viewport, self.selected_fids, self.pulse_fid, self.labels, self.style
        )

        if self._box_start is not None and self._box_end is not None:
            rect = QRectF(self._box_start, self._box_end).normalized()
            pen = QPen(QColor("#0284C7"), 1.5, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(QColor(2, 132, 199, 35))
            painter.drawRect(rect)

        painter.end()

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 0.8 if delta > 0 else 1.25
        pos = event.position()
        self.viewport.zoom_at_screen_point(pos.x(), pos.y(), factor)
        self.update()
        self._debounce_timer.start()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and self.tool_mode == "pan"
        ):
            self._dragging = True
            self._last_pos = pos
            return

        if event.button() == Qt.MouseButton.LeftButton and self.tool_mode == "select":
            wx, wy = self.viewport.screen_to_world(pos.x(), pos.y())
            tol = 5.0 * self.viewport.units_per_pixel
            hit = self.index.hit_test(wx, wy, tol)
            ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            if hit is None:
                if not ctrl:
                    self.selected_fids.clear()
            else:
                if ctrl:
                    if hit in self.selected_fids:
                        self.selected_fids.remove(hit)
                    else:
                        self.selected_fids.add(hit)
                else:
                    self.selected_fids = {hit}
            self.selection_changed.emit(set(self.selected_fids))
            self.update()
            return

        if event.button() == Qt.MouseButton.LeftButton and self.tool_mode == "box":
            self._box_start = pos
            self._box_end = pos
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        wx, wy = self.viewport.screen_to_world(pos.x(), pos.y())
        self.mouse_coords_changed.emit(wx, wy)
        if self._dragging:
            dx = pos.x() - self._last_pos.x()
            dy = pos.y() - self._last_pos.y()
            self._last_pos = pos
            self.viewport.pan_by_pixels(dx, dy)
            self.update()
            self._debounce_timer.start()
        elif self._box_start is not None:
            self._box_end = pos
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self._dragging = False
            self._debounce_timer.start()
            return
        if self._box_start is not None and self._box_end is not None:
            rect = QRectF(self._box_start, self._box_end).normalized()
            self._box_start = None
            self._box_end = None
            w1x, w1y = self.viewport.screen_to_world(rect.left(), rect.bottom())
            w2x, w2y = self.viewport.screen_to_world(rect.right(), rect.top())
            fids = self.index.query_box((min(w1x, w2x), min(w1y, w2y), max(w1x, w2x), max(w1y, w2y)))
            ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            if ctrl:
                self.selected_fids.update(fids)
            else:
                self.selected_fids = set(fids)
            self.selection_changed.emit(set(self.selected_fids))
            self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            wx, wy = self.viewport.screen_to_world(pos.x(), pos.y())
            hit = self.index.hit_test(wx, wy, 5.0 * self.viewport.units_per_pixel)
            if hit is not None:
                self.feature_info_requested.emit(hit)


class VectorCanvasWidget(QWidget):
    """Map canvas container with toolbar, loading progress bar, and surface."""

    selection_changed = Signal(set)
    mouse_coords_changed = Signal(float, float)
    feature_info_requested = Signal(int)
    style_dialog_requested = Signal()
    cancel_load_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        bar = QHBoxLayout()
        bar.setContentsMargins(4, 2, 4, 2)

        self.btn_pan = QToolButton()
        self.btn_pan.setText("平移")
        self.btn_pan.setCheckable(True)
        self.btn_pan.setChecked(True)
        self.btn_select = QToolButton()
        self.btn_select.setText("点选")
        self.btn_select.setCheckable(True)
        self.btn_box = QToolButton()
        self.btn_box.setText("框选")
        self.btn_box.setCheckable(True)

        self.btn_pan.clicked.connect(lambda: self.set_tool_mode("pan"))
        self.btn_select.clicked.connect(lambda: self.set_tool_mode("select"))
        self.btn_box.clicked.connect(lambda: self.set_tool_mode("box"))

        btn_full = QPushButton("全图")
        btn_full.clicked.connect(self.zoom_to_full)
        btn_zoom_sel = QPushButton("缩放到选中")
        btn_zoom_sel.clicked.connect(lambda: self.zoom_to_fids(self.canvas_view.selected_fids))
        self.btn_style = QPushButton("配色与标注")
        self.btn_style.clicked.connect(self.style_dialog_requested.emit)

        for w in (self.btn_pan, self.btn_select, self.btn_box, btn_full, btn_zoom_sel, self.btn_style):
            bar.addWidget(w)

        bar.addStretch()
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(140)
        self.progress_bar.setVisible(False)
        self.btn_cancel = QPushButton("取消加载")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(self.cancel_load_requested.emit)
        self.lbl_status = QLabel("")
        bar.addWidget(self.progress_bar)
        bar.addWidget(self.btn_cancel)
        bar.addWidget(self.lbl_status)
        layout.addLayout(bar)

        self.canvas_view = _CanvasSurface(self)
        layout.addWidget(self.canvas_view, 1)

        self.canvas_view.selection_changed.connect(self.selection_changed.emit)
        self.canvas_view.mouse_coords_changed.connect(self.mouse_coords_changed.emit)
        self.canvas_view.feature_info_requested.connect(self.feature_info_requested.emit)

    @property
    def viewport(self) -> ViewportTransform:
        return self.canvas_view.viewport

    def set_tool_mode(self, mode: str) -> None:
        self.canvas_view.tool_mode = mode
        self.btn_pan.setChecked(mode == "pan")
        self.btn_select.setChecked(mode == "select")
        self.btn_box.setChecked(mode == "box")

    def set_spatial_index(self, index: SpatialIndex) -> None:
        self.canvas_view.index = index
        self.canvas_view.schedule_render(immediate=True)

    def set_loading_progress(self, current: int, total: int, visible: bool) -> None:
        self.progress_bar.setVisible(visible)
        self.btn_cancel.setVisible(visible)
        if visible:
            self.progress_bar.setMaximum(max(1, total))
            self.progress_bar.setValue(min(current, max(1, total)))
            self.lbl_status.setText(f"索引中 {current}/{total}")
        else:
            self.lbl_status.setText(f"已索引 {self.canvas_view.index.feature_count} 要素")

    def set_selected_fids(self, fids: set[int]) -> None:
        self.canvas_view.selected_fids = set(fids)
        self.canvas_view.update()

    def set_filtered_fids(self, fids: set[int] | None) -> None:
        self.canvas_view.index.set_filtered_fids(fids)
        self.canvas_view.schedule_render()

    def zoom_to_full(self) -> None:
        ext = self.canvas_view.index.get_extent()
        if ext is not None:
            self.canvas_view.viewport.zoom_to_extent(ext)
            self.canvas_view.schedule_render(immediate=True)

    def zoom_to_fids(self, fids: Iterable[int], pulse_fid: int | None = None) -> None:
        fids_list = list(fids)
        if not fids_list:
            return
        ext = self.canvas_view.index.get_extent(fids_list)
        if ext is not None:
            self.canvas_view.viewport.zoom_to_extent(ext)
            if pulse_fid is not None:
                self.canvas_view.start_pulse(pulse_fid)
            self.canvas_view.schedule_render(immediate=True)

    def set_style(self, style: LayerStyle) -> None:
        self.canvas_view.style = style
        self.canvas_view.schedule_render(immediate=True)

    def set_labels(self, labels: dict[int, str] | None) -> None:
        self.canvas_view.labels = labels
        self.canvas_view.update()
