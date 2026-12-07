"""Pure-Python Esri Shapefile binary Shape decoder emitting full 2D/Z/M ISO WKB."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

from osgeo import ogr
from shapely import force_2d, from_wkb
from shapely.geometry.base import BaseGeometry

from arclite.core.models import GeometryInfo, GeometryKind

_ESRI_NODATA_M = -1e38

_FLAG_HAS_Z = 0x80000000
_FLAG_HAS_M = 0x40000000
_FLAG_HAS_CURVES = 0x20000000
_FLAG_HAS_IDS = 0x10000000


@dataclass(frozen=True)
class DecodedShape:
    wkb: bytes | None
    geom_kind: GeometryKind
    has_z: bool
    has_m: bool
    bbox: tuple[float, float, float, float] | None
    had_linearized_curves: bool = False


def _wkb_type_code(base_code: int, has_z: bool, has_m: bool) -> int:
    if has_z and has_m:
        return base_code + 3000
    if has_z:
        return base_code + 1000
    if has_m:
        return base_code + 2000
    return base_code


def _pack_coord(buf: bytearray, pt: tuple[float, ...], has_z: bool, has_m: bool) -> None:
    x, y = pt[0], pt[1]
    if has_z and has_m:
        z = pt[2] if len(pt) > 2 else 0.0
        m = pt[3] if len(pt) > 3 else 0.0
        buf += struct.pack("<4d", x, y, z, 0.0 if m < _ESRI_NODATA_M else m)
    elif has_z:
        z = pt[2] if len(pt) > 2 else 0.0
        buf += struct.pack("<3d", x, y, z)
    elif has_m:
        m = pt[2] if len(pt) > 2 else 0.0
        buf += struct.pack("<3d", x, y, 0.0 if m < _ESRI_NODATA_M else m)
    else:
        buf += struct.pack("<2d", x, y)


def _pack_ring_coords(buf: bytearray, ring: list[tuple[float, ...]], has_z: bool, has_m: bool) -> None:
    buf += struct.pack("<I", len(ring))
    for pt in ring:
        _pack_coord(buf, pt, has_z, has_m)


def _signed_area(ring: list[tuple[float, ...]]) -> float:
    if len(ring) < 3:
        return 0.0
    area = 0.0
    for i in range(len(ring) - 1):
        x1, y1 = ring[i][0], ring[i][1]
        x2, y2 = ring[i + 1][0], ring[i + 1][1]
        area += (x1 * y2 - x2 * y1)
    if ring[0][:2] != ring[-1][:2]:
        x1, y1 = ring[-1][0], ring[-1][1]
        x2, y2 = ring[0][0], ring[0][1]
        area += (x1 * y2 - x2 * y1)
    return 0.5 * area


def _point_in_ring(x: float, y: float, ring: list[tuple[float, ...]]) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-30) + xi):
            inside = not inside
        j = i
    return inside


def _discretize_circular_arc_3pt(
    p0: tuple[float, ...],
    pm: tuple[float, ...],
    p1: tuple[float, ...],
    angle_step_deg: float,
) -> list[tuple[float, ...]]:
    x1, y1 = p0[0], p0[1]
    x2, y2 = pm[0], pm[1]
    x3, y3 = p1[0], p1[1]
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return [p0, pm, p1]
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    if r <= 0.0:
        return [p0, pm, p1]
    a0 = math.atan2(y1 - uy, x1 - ux)
    am = math.atan2(y2 - uy, x2 - ux)
    a1 = math.atan2(y3 - uy, x3 - ux)

    def _norm(a: float) -> float:
        return a % (2.0 * math.pi)

    da_m = _norm(am - a0)
    da_1 = _norm(a1 - a0)
    sweep = da_1 if da_m < da_1 else da_1 - 2.0 * math.pi

    steps = max(4, int(math.ceil(abs(math.degrees(sweep)) / max(0.5, angle_step_deg))))
    pts: list[tuple[float, ...]] = [p0]
    for s in range(1, steps):
        t = s / steps
        ang = a0 + sweep * t
        nx = ux + r * math.cos(ang)
        ny = uy + r * math.sin(ang)
        extra = tuple(p0[k] + (p1[k] - p0[k]) * t for k in range(2, len(p0)))
        pts.append((nx, ny, *extra))
    pts.append(p1)
    return pts


def _build_point_wkb(pt: tuple[float, ...], has_z: bool, has_m: bool) -> bytes:
    buf = bytearray(struct.pack("<BI", 1, _wkb_type_code(1, has_z, has_m)))
    _pack_coord(buf, pt, has_z, has_m)
    return bytes(buf)


def _build_multipoint_wkb(pts: list[tuple[float, ...]], has_z: bool, has_m: bool) -> bytes:
    buf = bytearray(struct.pack("<BII", 1, _wkb_type_code(4, has_z, has_m), len(pts)))
    for pt in pts:
        buf += _build_point_wkb(pt, has_z, has_m)
    return bytes(buf)


def _build_polyline_wkb(parts: list[list[tuple[float, ...]]], has_z: bool, has_m: bool) -> bytes:
    if len(parts) == 1:
        buf = bytearray(struct.pack("<BI", 1, _wkb_type_code(2, has_z, has_m)))
        _pack_ring_coords(buf, parts[0], has_z, has_m)
        return bytes(buf)
    buf = bytearray(struct.pack("<BII", 1, _wkb_type_code(5, has_z, has_m), len(parts)))
    line_code = _wkb_type_code(2, has_z, has_m)
    for part in parts:
        buf += struct.pack("<BI", 1, line_code)
        _pack_ring_coords(buf, part, has_z, has_m)
    return bytes(buf)


def _build_polygon_wkb(parts: list[list[tuple[float, ...]]], has_z: bool, has_m: bool) -> bytes:
    if not parts:
        return struct.pack("<BII", 1, _wkb_type_code(3, has_z, has_m), 0)
    shells: list[tuple[float, list[list[tuple[float, ...]]]]] = []
    holes: list[list[tuple[float, ...]]] = []
    for ring in parts:
        area = _signed_area(ring)
        if area <= 0.0:
            shells.append((abs(area), [ring]))
        else:
            holes.append(ring)

    if not shells:
        shells = [(abs(_signed_area(r)), [r]) for r in holes]
        holes = []

    for hole in holes:
        hx, hy = hole[0][0], hole[0][1]
        best_idx = 0
        best_area = float("inf")
        for idx, (s_area, s_rings) in enumerate(shells):
            if _point_in_ring(hx, hy, s_rings[0]) and s_area < best_area:
                best_area = s_area
                best_idx = idx
        shells[best_idx][1].append(hole)

    if len(shells) == 1:
        rings = shells[0][1]
        buf = bytearray(struct.pack("<BII", 1, _wkb_type_code(3, has_z, has_m), len(rings)))
        for ring in rings:
            _pack_ring_coords(buf, ring, has_z, has_m)
        return bytes(buf)

    buf = bytearray(struct.pack("<BII", 1, _wkb_type_code(6, has_z, has_m), len(shells)))
    poly_code = _wkb_type_code(3, has_z, has_m)
    for _, rings in shells:
        buf += struct.pack("<BII", 1, poly_code, len(rings))
        for ring in rings:
            _pack_ring_coords(buf, ring, has_z, has_m)
    return bytes(buf)


def decode_esri_shape(blob: bytes | memoryview | None, curve_angle_deg: float = 1.0) -> DecodedShape:
    """Decode Esri Shapefile/MDB Shape blob directly to ISO 2D/Z/M WKB."""
    if not blob:
        return DecodedShape(None, GeometryKind.NONE, False, False, None)
    data = memoryview(blob)
    if len(data) < 4:
        return DecodedShape(None, GeometryKind.NONE, False, False, None)

    raw_type = struct.unpack_from("<I", data, 0)[0]
    if raw_type == 0:
        return DecodedShape(None, GeometryKind.NONE, False, False, None)

    base_type = raw_type & 0x000000FF
    has_ext_z = bool(raw_type & _FLAG_HAS_Z)
    has_ext_m = bool(raw_type & _FLAG_HAS_M)
    has_ext_curves = bool(raw_type & _FLAG_HAS_CURVES)

    if base_type in (1, 11, 21):
        x, y = struct.unpack_from("<2d", data, 4)
        offset = 20
        z_val = None
        m_val = None
        if base_type == 11 and len(data) >= offset + 8:
            z_val = struct.unpack_from("<d", data, offset)[0]
            offset += 8
        if base_type in (11, 21) and len(data) >= offset + 8:
            m_val = struct.unpack_from("<d", data, offset)[0]
        has_z = z_val is not None
        has_m = m_val is not None
        coords = (x, y) + ((z_val,) if has_z else ()) + ((m_val,) if has_m else ())
        wkb = _build_point_wkb(coords, has_z, has_m)
        return DecodedShape(wkb, GeometryKind.POINT, has_z, has_m, (x, y, x, y))

    if base_type in (8, 18, 28):
        minx, miny, maxx, maxy, num_pts = struct.unpack_from("<4dI", data, 4)
        offset = 40
        xy = [struct.unpack_from("<2d", data, offset + i * 16) for i in range(num_pts)]
        offset += num_pts * 16
        z_list: list[float] | None = None
        m_list: list[float] | None = None
        if base_type == 18 and len(data) >= offset + 16 + num_pts * 8:
            offset += 16
            z_list = [struct.unpack_from("<d", data, offset + i * 8)[0] for i in range(num_pts)]
            offset += num_pts * 8
        if base_type in (18, 28) and len(data) >= offset + 16 + num_pts * 8:
            offset += 16
            m_list = [struct.unpack_from("<d", data, offset + i * 8)[0] for i in range(num_pts)]
        has_z = z_list is not None
        has_m = m_list is not None
        pts = [
            xy[i] + ((z_list[i],) if has_z else ()) + ((m_list[i],) if has_m else ())
            for i in range(num_pts)
        ]
        return DecodedShape(
            _build_multipoint_wkb(pts, has_z, has_m),
            GeometryKind.MULTIPOINT,
            has_z,
            has_m,
            (minx, miny, maxx, maxy),
        )

    is_poly = base_type in (5, 15, 25, 51)
    is_line = base_type in (3, 13, 23, 50)
    is_ext = base_type in (50, 51, 53)
    if not (is_poly or is_line):
        return DecodedShape(None, GeometryKind.UNKNOWN, False, False, None)

    minx, miny, maxx, maxy, num_parts, num_pts = struct.unpack_from("<4d2I", data, 4)
    offset = 44
    part_starts = list(struct.unpack_from(f"<{num_parts}I", data, offset))
    offset += num_parts * 4
    xy = [struct.unpack_from("<2d", data, offset + i * 16) for i in range(num_pts)]
    offset += num_pts * 16

    has_z_type = base_type in (13, 15) or (is_ext and has_ext_z)
    has_m_type = base_type in (13, 15, 23, 25) or (is_ext and has_ext_m)

    z_list = None
    m_list = None
    if has_z_type and len(data) >= offset + 16 + num_pts * 8:
        offset += 16
        z_list = [struct.unpack_from("<d", data, offset + i * 8)[0] for i in range(num_pts)]
        offset += num_pts * 8
    if has_m_type and len(data) >= offset + 16 + num_pts * 8:
        offset += 16
        m_list = [struct.unpack_from("<d", data, offset + i * 8)[0] for i in range(num_pts)]
        offset += num_pts * 8

    has_z = z_list is not None
    has_m = m_list is not None
    verts: list[tuple[float, ...]] = [
        xy[i] + ((z_list[i],) if has_z else ()) + ((m_list[i],) if has_m else ())
        for i in range(num_pts)
    ]

    had_curves = False
    arc_replacements: dict[int, list[tuple[float, ...]]] = {}
    if is_ext and has_ext_curves and len(data) >= offset + 4:
        had_curves = True
        try:
            num_curves = struct.unpack_from("<I", data, offset)[0]
            offset += 4
            for _ in range(num_curves):
                if len(data) < offset + 8:
                    break
                seg_type, start_idx = struct.unpack_from("<2I", data, offset)
                offset += 8
                if seg_type == 1 and len(data) >= offset + 16 and start_idx + 1 < len(verts):
                    mx, my = struct.unpack_from("<2d", data, offset)
                    offset += 16
                    p0 = verts[start_idx]
                    p1 = verts[start_idx + 1]
                    pm = (mx, my, *p0[2:])
                    arc_replacements[start_idx] = _discretize_circular_arc_3pt(p0, pm, p1, curve_angle_deg)
                else:
                    break
        except Exception:
            had_curves = True

    parts: list[list[tuple[float, ...]]] = []
    for p_idx, start in enumerate(part_starts):
        end = part_starts[p_idx + 1] if p_idx + 1 < len(part_starts) else num_pts
        part_verts: list[tuple[float, ...]] = []
        for v_idx in range(start, end):
            if v_idx in arc_replacements:
                seg_pts = arc_replacements[v_idx]
                part_verts.extend(seg_pts[:-1])
            else:
                part_verts.append(verts[v_idx])
        if is_poly and len(part_verts) >= 2 and part_verts[0][:2] != part_verts[-1][:2]:
            part_verts.append(part_verts[0])
        parts.append(part_verts)

    if is_poly:
        wkb = _build_polygon_wkb(parts, has_z, has_m)
        kind = GeometryKind.POLYGON
    else:
        wkb = _build_polyline_wkb(parts, has_z, has_m)
        kind = GeometryKind.LINESTRING
    return DecodedShape(wkb, kind, has_z, has_m, (minx, miny, maxx, maxy), had_curves)


def wkb_to_shapely_2d(wkb: bytes | None) -> BaseGeometry | None:
    """Convert 2D/Z/M WKB bytes into a fast 2D Shapely geometry for STRtree & canvas."""
    if not wkb:
        return None
    geom = from_wkb(wkb)
    return force_2d(geom)


def extract_geometry_info(fid: int, wkb: bytes | None) -> GeometryInfo:
    """Build GeometryInfo summary from WKB bytes using OGR."""
    if not wkb:
        return GeometryInfo(fid, "Null", False, False, 0, 0, None, None, None, "EMPTY")
    geom = ogr.CreateGeometryFromWkb(wkb)
    flat = ogr.GT_Flatten(geom.GetGeometryType())

    def _counts(g: ogr.Geometry) -> tuple[int, int]:
        if ogr.GT_Flatten(g.GetGeometryType()) == ogr.wkbPoint:
            return 1, 1
        if g.GetGeometryCount() == 0:
            return 1, g.GetPointCount()
        ps, vs = 0, 0
        for i in range(g.GetGeometryCount()):
            p, v = _counts(g.GetGeometryRef(i))
            ps += p
            vs += v
        return max(1, ps), vs

    parts, verts = _counts(geom)
    minx, maxx, miny, maxy = geom.GetEnvelope()
    area = float(geom.GetArea()) if flat in (ogr.wkbPolygon, ogr.wkbMultiPolygon) else None
    length = float(geom.Length()) if flat != ogr.wkbPoint else None
    wkt = geom.ExportToWkt()
    return GeometryInfo(
        fid=fid,
        geom_type=geom.GetGeometryName(),
        has_z=bool(geom.Is3D()),
        has_m=bool(geom.IsMeasured()),
        part_count=parts,
        vertex_count=verts,
        area=area,
        length=length,
        bbox=(float(minx), float(miny), float(maxx), float(maxy)),
        wkt_preview=wkt[:500] + ("..." if len(wkt) > 500 else ""),
    )
