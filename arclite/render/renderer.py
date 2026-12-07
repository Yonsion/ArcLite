"""Thread-safe offscreen QImage renderer and selection/label overlay painter."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF
from shapely.geometry.base import BaseGeometry

from arclite.core.engine_base import CancellationToken
from arclite.render.spatial_index import SpatialIndex
from arclite.render.viewport import ViewportTransform


@dataclass
class LayerStyle:
    fill_color: str = "#3B82F6"
    fill_opacity: float = 0.35
    stroke_color: str = "#1D4ED8"
    stroke_width: float = 1.4
    point_radius: float = 4.0
    label_field: str | None = None


def _coords_to_qpoly(coords, vp: ViewportTransform) -> QPolygonF:
    poly = QPolygonF()
    for c in coords:
        sx, sy = vp.world_to_screen(c[0], c[1])
        poly.append(QPointF(sx, sy))
    return poly


def _append_geometry_to_path(
    path: QPainterPath,
    geom: BaseGeometry,
    vp: ViewportTransform,
    tol: float,
    point_radius: float,
) -> None:
    gtype = geom.geom_type
    if gtype == "Point":
        sx, sy = vp.world_to_screen(geom.x, geom.y)
        path.addEllipse(QPointF(sx, sy), point_radius, point_radius)
        return
    if gtype == "MultiPoint":
        for pt in geom.geoms:
            sx, sy = vp.world_to_screen(pt.x, pt.y)
            path.addEllipse(QPointF(sx, sy), point_radius, point_radius)
        return

    minx, miny, maxx, maxy = geom.bounds
    if (maxx - minx) / vp.units_per_pixel < 1.5 and (maxy - miny) / vp.units_per_pixel < 1.5:
        sx, sy = vp.world_to_screen((minx + maxx) * 0.5, (miny + maxy) * 0.5)
        path.addRect(QRectF(sx - 0.75, sy - 0.75, 1.5, 1.5))
        return

    simp = geom.simplify(tol, preserve_topology=False) if tol > 0 else geom
    if simp.is_empty:
        simp = geom

    stype = simp.geom_type
    if stype == "LineString":
        path.addPolygon(_coords_to_qpoly(simp.coords, vp))
    elif stype == "MultiLineString":
        for line in simp.geoms:
            path.addPolygon(_coords_to_qpoly(line.coords, vp))
    elif stype == "Polygon":
        path.addPolygon(_coords_to_qpoly(simp.exterior.coords, vp))
        for ring in simp.interiors:
            path.addPolygon(_coords_to_qpoly(ring.coords, vp))
    elif stype == "MultiPolygon":
        for p in simp.geoms:
            path.addPolygon(_coords_to_qpoly(p.exterior.coords, vp))
            for ring in p.interiors:
                path.addPolygon(_coords_to_qpoly(ring.coords, vp))
    elif stype == "GeometryCollection":
        for g in simp.geoms:
            _append_geometry_to_path(path, g, vp, tol, point_radius)


class MapRenderer:
    """Renders base vector features into an ARGB32 QImage and overlays highlights/labels."""

    def render_base_image(
        self,
        index: SpatialIndex,
        viewport: ViewportTransform,
        style: LayerStyle,
        token: CancellationToken | None = None,
    ) -> QImage:
        w = max(1, viewport.width)
        h = max(1, viewport.height)
        image = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)

        items = index.query_viewport(viewport.visible_world_bounds())
        if not items:
            return image

        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        fill_col = QColor(style.fill_color)
        fill_col.setAlphaF(max(0.0, min(1.0, style.fill_opacity)))
        stroke_pen = QPen(QColor(style.stroke_color), style.stroke_width)
        stroke_pen.setCosmetic(True)

        poly_path = QPainterPath()
        poly_path.setFillRule(Qt.FillRule.OddEvenFill)
        line_path = QPainterPath()
        point_path = QPainterPath()

        tol = viewport.simplify_tolerance()
        for idx, (_, geom) in enumerate(items):
            if token is not None and (idx & 255) == 0:
                token.check()
            gt = geom.geom_type
            if "Polygon" in gt:
                _append_geometry_to_path(poly_path, geom, viewport, tol, style.point_radius)
            elif "Line" in gt:
                _append_geometry_to_path(line_path, geom, viewport, tol, style.point_radius)
            else:
                _append_geometry_to_path(point_path, geom, viewport, tol, style.point_radius)

        if not poly_path.isEmpty():
            painter.setPen(stroke_pen)
            painter.setBrush(QBrush(fill_col))
            painter.drawPath(poly_path)
        if not line_path.isEmpty():
            painter.setPen(stroke_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(line_path)
        if not point_path.isEmpty():
            painter.setPen(stroke_pen)
            painter.setBrush(QBrush(fill_col))
            painter.drawPath(point_path)

        painter.end()
        return image

    def paint_overlay(
        self,
        painter: QPainter,
        index: SpatialIndex,
        viewport: ViewportTransform,
        selected_fids: set[int],
        pulse_fid: int | None,
        labels: dict[int, str] | None,
        style: LayerStyle,
    ) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if selected_fids:
            sel_items = index.get_geometries_for_fids(selected_fids)
            sel_pen = QPen(QColor("#06B6D4"), max(2.2, style.stroke_width + 1.0))
            sel_pen.setCosmetic(True)
            sel_fill = QColor("#06B6D4")
            sel_fill.setAlphaF(0.28)
            tol = viewport.simplify_tolerance()

            poly_path = QPainterPath()
            poly_path.setFillRule(Qt.FillRule.OddEvenFill)
            line_path = QPainterPath()
            point_path = QPainterPath()
            for _, geom in sel_items:
                gt = geom.geom_type
                if "Polygon" in gt:
                    _append_geometry_to_path(poly_path, geom, viewport, tol, style.point_radius + 1.5)
                elif "Line" in gt:
                    _append_geometry_to_path(line_path, geom, viewport, tol, style.point_radius + 1.5)
                else:
                    _append_geometry_to_path(point_path, geom, viewport, tol, style.point_radius + 1.5)

            if not poly_path.isEmpty():
                painter.setPen(sel_pen)
                painter.setBrush(QBrush(sel_fill))
                painter.drawPath(poly_path)
            if not line_path.isEmpty():
                painter.setPen(sel_pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(line_path)
            if not point_path.isEmpty():
                painter.setPen(sel_pen)
                painter.setBrush(QBrush(sel_fill))
                painter.drawPath(point_path)

        if pulse_fid is not None:
            pulse_items = index.get_geometries_for_fids([pulse_fid])
            if pulse_items:
                p_pen = QPen(QColor("#F97316"), 3.0)
                p_pen.setCosmetic(True)
                p_path = QPainterPath()
                p_path.setFillRule(Qt.FillRule.OddEvenFill)
                _append_geometry_to_path(p_path, pulse_items[0][1], viewport, 0.0, style.point_radius + 3.0)
                painter.setPen(p_pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(p_path)

        if labels:
            vis = index.query_viewport(viewport.visible_world_bounds())
            font = QFont("Microsoft YaHei UI", 9)
            painter.setFont(font)
            fm = painter.fontMetrics()
            placed: list[QRectF] = []
            for fid, geom in vis[:800]:
                text = labels.get(fid)
                if not text:
                    continue
                rep = geom.representative_point()
                sx, sy = viewport.world_to_screen(rep.x, rep.y)
                if not (0 <= sx <= viewport.width and 0 <= sy <= viewport.height):
                    continue
                tw = fm.horizontalAdvance(text) + 6
                th = fm.height() + 2
                rect = QRectF(sx - tw * 0.5, sy - th * 0.5, tw, th)
                if any(rect.intersects(p) for p in placed):
                    continue
                placed.append(rect)
                painter.setPen(QColor("#0F172A"))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

        painter.restore()
