"""纯 Python Esri Shapefile/MDB 二进制 Shape 编码器，将 2D/Z/M ISO WKB 编码为 Esri Shape 字节流。"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

from osgeo import ogr

from arclite.core.models import GeometryKind

_ESRI_NODATA_M = -1e39


@dataclass(frozen=True)
class EncodedShape:
    """Esri 二进制几何编码结果。

    用途：
        封装编码后的二进制 `Shape` 字节流以及写入 `GDB_GeomColumns` / `Shape_Length` /
        `Shape_Area` / `_Shape_Index` 所需的几何统计信息。
    用法：
        由 `encode_esri_shape()` 返回，供 MDB 写入引擎入库使用。
    """

    blob: bytes | None
    shape_type: int
    bbox: tuple[float, float, float, float] | None
    length: float = 0.0
    area: float = 0.0
    z_range: tuple[float, float] | None = None
    m_range: tuple[float, float] | None = None


def _signed_ring_area(pts: list[tuple[float, float, float, float]]) -> float:
    """计算二维闭合环的有向面积（正值为逆时针，负值为顺时针）。

    参数：
        pts (list[tuple[float, float, float, float]]): 环顶点序列 `(x, y, z, m)`。

    返回：
        float: 有向面积。
    """
    if len(pts) < 3:
        return 0.0
    acc = 0.0
    for i in range(len(pts) - 1):
        acc += pts[i][0] * pts[i + 1][1] - pts[i + 1][0] * pts[i][1]
    if pts[0][0] != pts[-1][0] or pts[0][1] != pts[-1][1]:
        acc += pts[-1][0] * pts[0][1] - pts[0][0] * pts[-1][1]
    return 0.5 * acc


def _ring_length(pts: list[tuple[float, float, float, float]]) -> float:
    """计算折线或环的平面欧氏长度。

    参数：
        pts (list[tuple[float, float, float, float]]): 顶点序列 `(x, y, z, m)`。

    返回：
        float: 二维线段总长度。
    """
    total = 0.0
    for i in range(len(pts) - 1):
        total += math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
    return total


def _extract_point_tuple(geom: ogr.Geometry, idx: int, has_z: bool, has_m: bool) -> tuple[float, float, float, float]:
    """从 OGR 几何节点提取标准四元组坐标 `(x, y, z, m)`。

    参数：
        geom (ogr.Geometry): 单个点、线或环 OGR 几何。
        idx (int): 顶点索引。
        has_z (bool): 几何是否含 Z 维度。
        has_m (bool): 几何是否含 M 维度。

    返回：
        tuple[float, float, float, float]: 坐标四元组 `(x, y, z, m)`。
    """
    x = float(geom.GetX(idx))
    y = float(geom.GetY(idx))
    z = float(geom.GetZ(idx)) if has_z else 0.0
    m = float(geom.GetM(idx)) if has_m else 0.0
    return (x, y, z, m)


def _extract_line_pts(geom: ogr.Geometry, has_z: bool, has_m: bool) -> list[tuple[float, float, float, float]]:
    """提取单个 LineString 或 LinearRing 的全部顶点列表。

    参数：
        geom (ogr.Geometry): 线或环 OGR 几何。
        has_z (bool): 是否读取 Z 值。
        has_m (bool): 是否读取 M 值。

    返回：
        list[tuple[float, float, float, float]]: 顶点列表。
    """
    cnt = geom.GetPointCount()
    return [_extract_point_tuple(geom, i, has_z, has_m) for i in range(cnt)]


def _normalize_ring(
    pts: list[tuple[float, float, float, float]],
    *,
    clockwise: bool,
) -> list[tuple[float, float, float, float]]:
    """按 Esri 规范闭合环并统一绕向（外环顺时针、内洞逆时针）。

    参数：
        pts (list[tuple[float, float, float, float]]): 原始环顶点。
        clockwise (bool): True 表示强制顺时针（外环），False 表示强制逆时针（内洞）。

    返回：
        list[tuple[float, float, float, float]]: 闭合且绕向规范的顶点列表。
    """
    if not pts:
        return []
    ring = list(pts)
    if ring[0][0] != ring[-1][0] or ring[0][1] != ring[-1][1]:
        ring.append(ring[0])
    area = _signed_ring_area(ring)
    if clockwise and area > 0.0:
        ring.reverse()
    elif not clockwise and area < 0.0:
        ring.reverse()
    return ring


def _collect_points(geom: ogr.Geometry, has_z: bool, has_m: bool) -> list[tuple[float, float, float, float]]:
    """递归收集 Point / MultiPoint 中的全部点坐标。

    参数：
        geom (ogr.Geometry): OGR 点或多点几何。
        has_z (bool): 是否读取 Z 值。
        has_m (bool): 是否读取 M 值。

    返回：
        list[tuple[float, float, float, float]]: 扁平化的点列表。
    """
    flat = ogr.GT_Flatten(geom.GetGeometryType())
    if flat == ogr.wkbPoint:
        if geom.GetPointCount() == 0:
            return []
        return [_extract_point_tuple(geom, 0, has_z, has_m)]
    pts: list[tuple[float, float, float, float]] = []
    for i in range(geom.GetGeometryCount()):
        pts.extend(_collect_points(geom.GetGeometryRef(i), has_z, has_m))
    return pts


def _collect_polylines(geom: ogr.Geometry, has_z: bool, has_m: bool) -> list[list[tuple[float, float, float, float]]]:
    """递归收集 LineString / MultiLineString 的所有部件折线。

    参数：
        geom (ogr.Geometry): OGR 线或多线几何。
        has_z (bool): 是否读取 Z 值。
        has_m (bool): 是否读取 M 值。

    返回：
        list[list[tuple[float, float, float, float]]]: 部件折线列表。
    """
    flat = ogr.GT_Flatten(geom.GetGeometryType())
    if flat == ogr.wkbLineString:
        pts = _extract_line_pts(geom, has_z, has_m)
        return [pts] if len(pts) >= 2 else []
    parts: list[list[tuple[float, float, float, float]]] = []
    for i in range(geom.GetGeometryCount()):
        parts.extend(_collect_polylines(geom.GetGeometryRef(i), has_z, has_m))
    return parts


def _collect_polygon_rings(
    geom: ogr.Geometry,
    has_z: bool,
    has_m: bool,
) -> tuple[list[list[tuple[float, float, float, float]]], float]:
    """递归收集 Polygon / MultiPolygon 的全部环并按 Esri 绕向规范化。

    参数：
        geom (ogr.Geometry): OGR 面或多面几何。
        has_z (bool): 是否读取 Z 值。
        has_m (bool): 是否读取 M 值。

    返回：
        tuple[list[list[tuple[float, float, float, float]]], float]: `(规范化环列表, 净面积)`。
    """
    flat = ogr.GT_Flatten(geom.GetGeometryType())
    if flat == ogr.wkbPolygon:
        rings: list[list[tuple[float, float, float, float]]] = []
        net_area = 0.0
        for r_idx in range(geom.GetGeometryCount()):
            raw = _extract_line_pts(geom.GetGeometryRef(r_idx), has_z, has_m)
            if len(raw) < 3:
                continue
            is_outer = r_idx == 0
            norm = _normalize_ring(raw, clockwise=is_outer)
            rings.append(norm)
            ring_abs = abs(_signed_ring_area(norm))
            net_area += ring_abs if is_outer else -ring_abs
        return rings, max(0.0, net_area)

    all_rings: list[list[tuple[float, float, float, float]]] = []
    total_area = 0.0
    for i in range(geom.GetGeometryCount()):
        sub_rings, sub_area = _collect_polygon_rings(geom.GetGeometryRef(i), has_z, has_m)
        all_rings.extend(sub_rings)
        total_area += sub_area
    return all_rings, total_area


def _pack_zm_arrays(
    buf: bytearray,
    all_pts: list[tuple[float, float, float, float]],
    emit_z: bool,
    emit_m: bool,
) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
    """按 Esri 规范向缓冲区追加 Z/M 值域范围与顶点数组。

    参数：
        buf (bytearray): 输出二进制缓冲区。
        all_pts (list[tuple[float, float, float, float]]): 全部顶点序列。
        emit_z (bool): 是否写入 Z 段。
        emit_m (bool): 是否写入 M 段。

    返回：
        tuple[tuple[float, float] | None, tuple[float, float] | None]: `(z_range, m_range)`。
    """
    z_range: tuple[float, float] | None = None
    m_range: tuple[float, float] | None = None
    if emit_z:
        zs = [p[2] for p in all_pts]
        zmin, zmax = (min(zs), max(zs)) if zs else (0.0, 0.0)
        z_range = (zmin, zmax)
        buf += struct.pack("<2d", zmin, zmax)
        for z in zs:
            buf += struct.pack("<d", z)
    if emit_m:
        ms = [p[3] for p in all_pts]
        mmin, mmax = (min(ms), max(ms)) if ms else (0.0, 0.0)
        m_range = (mmin, mmax)
        buf += struct.pack("<2d", mmin, mmax)
        for m in ms:
            buf += struct.pack("<d", m)
    return z_range, m_range


def encode_esri_shape(
    wkb: bytes | None,
    target_kind: GeometryKind | None = None,
    *,
    force_z: bool = False,
    force_m: bool = False,
) -> EncodedShape:
    """将 2D/Z/M ISO WKB 字节串编码为 Esri Personal Geodatabase 二进制 Shape。

    用途：
        供免 ArcGIS 的 MDB 写入引擎将任意矢量要素几何编码写入 Access `LONGBINARY` 列，
        同时返回准确包络框、长度与面积，供系统表与空间索引填充。
    用法：
        传入 OGR/Shapely 导出的 WKB 字节串及目标图层几何类型；若存在曲线几何会自动线性化。

    参数：
        wkb (bytes | None): 待编码的 WKB 字节串，为 None 或空几何时返回空 blob。
        target_kind (GeometryKind | None): 目标图层逻辑几何类型，缺省时由输入几何自动推断。
        force_z (bool): 是否强制按含 Z 类型编码。
        force_m (bool): 是否强制按含 M 类型编码。

    返回：
        EncodedShape: 包含编码字节流、Esri ShapeType 编号、包络框、长度与面积的结果对象。
    """
    if not wkb:
        return EncodedShape(None, 0, None)

    geom = ogr.CreateGeometryFromWkb(wkb)
    if geom is None or geom.IsEmpty():
        return EncodedShape(None, 0, None)

    # 若源几何为圆弧/曲线类型，先线性化以符合标准 Esri Shape 结构
    if ogr.GT_IsNonLinear(geom.GetGeometryType()):
        geom = geom.GetLinearGeometry()
        if geom is None or geom.IsEmpty():
            return EncodedShape(None, 0, None)

    src_has_z = bool(geom.Is3D())
    src_has_m = bool(geom.IsMeasured())
    emit_z = force_z or src_has_z
    emit_m = force_m or src_has_m

    flat = ogr.GT_Flatten(geom.GetGeometryType())
    kind = target_kind
    if kind is None or kind == GeometryKind.UNKNOWN:
        if flat == ogr.wkbPoint:
            kind = GeometryKind.POINT
        elif flat == ogr.wkbMultiPoint:
            kind = GeometryKind.MULTIPOINT
        elif flat in (ogr.wkbLineString, ogr.wkbMultiLineString):
            kind = GeometryKind.LINESTRING
        elif flat in (ogr.wkbPolygon, ogr.wkbMultiPolygon):
            kind = GeometryKind.POLYGON
        else:
            return EncodedShape(None, 0, None)

    # 1. 点（Point / PointZ / PointM）
    if kind == GeometryKind.POINT:
        pts = _collect_points(geom, src_has_z, src_has_m)
        if not pts:
            return EncodedShape(None, 0, None)
        x, y, z, m = pts[0]
        if emit_z:
            stype = 11
            buf = bytearray(struct.pack("<I3d", stype, x, y, z))
            if emit_m:
                buf += struct.pack("<d", m)
        elif emit_m:
            stype = 21
            buf = bytearray(struct.pack("<I3d", stype, x, y, m))
        else:
            stype = 1
            buf = bytearray(struct.pack("<I2d", stype, x, y))
        return EncodedShape(
            blob=bytes(buf),
            shape_type=stype,
            bbox=(x, y, x, y),
            z_range=(z, z) if emit_z else None,
            m_range=(m, m) if emit_m else None,
        )

    # 2. 多点（MultiPoint / MultiPointZ / MultiPointM）
    if kind == GeometryKind.MULTIPOINT:
        pts = _collect_points(geom, src_has_z, src_has_m)
        if not pts:
            return EncodedShape(None, 0, None)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        stype = 18 if emit_z else (28 if emit_m else 8)
        buf = bytearray(struct.pack("<I4dI", stype, bbox[0], bbox[1], bbox[2], bbox[3], len(pts)))
        for p in pts:
            buf += struct.pack("<2d", p[0], p[1])
        z_range, m_range = _pack_zm_arrays(buf, pts, emit_z, emit_m)
        return EncodedShape(bytes(buf), stype, bbox, z_range=z_range, m_range=m_range)

    # 3. 折线（Polyline / PolylineZ / PolylineM）
    if kind == GeometryKind.LINESTRING:
        parts = _collect_polylines(geom, src_has_z, src_has_m)
        if not parts:
            return EncodedShape(None, 0, None)
        part_starts: list[int] = []
        all_pts: list[tuple[float, float, float, float]] = []
        total_len = 0.0
        for part in parts:
            part_starts.append(len(all_pts))
            all_pts.extend(part)
            total_len += _ring_length(part)
        xs = [p[0] for p in all_pts]
        ys = [p[1] for p in all_pts]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        stype = 13 if emit_z else (23 if emit_m else 3)
        buf = bytearray(struct.pack("<I4d2I", stype, bbox[0], bbox[1], bbox[2], bbox[3], len(parts), len(all_pts)))
        for s in part_starts:
            buf += struct.pack("<I", s)
        for p in all_pts:
            buf += struct.pack("<2d", p[0], p[1])
        z_range, m_range = _pack_zm_arrays(buf, all_pts, emit_z, emit_m)
        return EncodedShape(bytes(buf), stype, bbox, length=total_len, area=0.0, z_range=z_range, m_range=m_range)

    # 4. 面（Polygon / PolygonZ / PolygonM）
    if kind == GeometryKind.POLYGON:
        rings, total_area = _collect_polygon_rings(geom, src_has_z, src_has_m)
        if not rings:
            return EncodedShape(None, 0, None)
        part_starts = []
        all_pts = []
        total_perim = 0.0
        for ring in rings:
            part_starts.append(len(all_pts))
            all_pts.extend(ring)
            total_perim += _ring_length(ring)
        xs = [p[0] for p in all_pts]
        ys = [p[1] for p in all_pts]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        stype = 15 if emit_z else (25 if emit_m else 5)
        buf = bytearray(struct.pack("<I4d2I", stype, bbox[0], bbox[1], bbox[2], bbox[3], len(rings), len(all_pts)))
        for s in part_starts:
            buf += struct.pack("<I", s)
        for p in all_pts:
            buf += struct.pack("<2d", p[0], p[1])
        z_range, m_range = _pack_zm_arrays(buf, all_pts, emit_z, emit_m)
        return EncodedShape(
            bytes(buf),
            stype,
            bbox,
            length=total_perim,
            area=total_area,
            z_range=z_range,
            m_range=m_range,
        )

    return EncodedShape(None, 0, None)
