"""Tests for pure-Python Esri Shapefile binary decoder (2D/Z/M ISO WKB & curves)."""

from __future__ import annotations

import struct

from osgeo import ogr

from arclite.core.esri_shape_decoder import (
    decode_esri_shape,
    extract_geometry_info,
    wkb_to_shapely_2d,
)
from arclite.core.models import GeometryKind


def _pack_poly(shape_type: int, parts: list[list[tuple[float, float]]], z_vals=None, m_vals=None) -> bytes:
    all_pts = [pt for ring in parts for pt in ring]
    xs = [p[0] for p in all_pts]
    ys = [p[1] for p in all_pts]
    buf = bytearray()
    buf += struct.pack("<I4d2I", shape_type, min(xs), min(ys), max(xs), max(ys), len(parts), len(all_pts))
    offset = 0
    for ring in parts:
        buf += struct.pack("<I", offset)
        offset += len(ring)
    for x, y in all_pts:
        buf += struct.pack("<2d", x, y)
    if z_vals is not None:
        buf += struct.pack("<2d", min(z_vals), max(z_vals))
        for z in z_vals:
            buf += struct.pack("<d", z)
    if m_vals is not None:
        buf += struct.pack("<2d", min(m_vals), max(m_vals))
        for m in m_vals:
            buf += struct.pack("<d", m)
    return bytes(buf)


def test_null_point_polyline_and_multipoint():
    assert decode_esri_shape(None).wkb is None
    assert decode_esri_shape(struct.pack("<I", 0)).wkb is None

    pt_blob = struct.pack("<Idd", 1, 38512345.67, 3421098.12)
    res = decode_esri_shape(pt_blob)
    assert res.geom_kind == GeometryKind.POINT
    g = ogr.CreateGeometryFromWkb(res.wkb)
    assert g.GetX() == 38512345.67 and g.GetY() == 3421098.12

    mp_blob = struct.pack("<I4dI", 8, 1.0, 2.0, 3.0, 4.0, 2) + struct.pack("<4d", 1.0, 2.0, 3.0, 4.0)
    res_mp = decode_esri_shape(mp_blob)
    assert res_mp.geom_kind == GeometryKind.MULTIPOINT
    assert ogr.CreateGeometryFromWkb(res_mp.wkb).GetGeometryCount() == 2


def test_polygon_cw_outer_and_ccw_interior_hole():
    # CW outer (0,0)-(0,10)-(10,10)-(10,0)-(0,0)
    outer = [(0.0, 0.0), (0.0, 10.0), (10.0, 10.0), (10.0, 0.0), (0.0, 0.0)]
    # CCW hole (2,2)-(8,2)-(8,8)-(2,8)-(2,2)
    hole = [(2.0, 2.0), (8.0, 2.0), (8.0, 8.0), (2.0, 8.0), (2.0, 2.0)]
    blob = _pack_poly(5, [outer, hole])
    res = decode_esri_shape(blob)
    assert res.geom_kind == GeometryKind.POLYGON
    g = ogr.CreateGeometryFromWkb(res.wkb)
    assert abs(g.GetArea() - 64.0) < 1e-6
    assert g.GetGeometryCount() == 2  # 1 exterior + 1 interior ring
    shp2d = wkb_to_shapely_2d(res.wkb)
    assert abs(shp2d.area - 64.0) < 1e-6


def test_point_polyline_polygon_z_and_m_preserve_coordinates():
    ptz = struct.pack("<Idddd", 11, 100.0, 200.0, 520.5, 12.25)
    res = decode_esri_shape(ptz)
    assert res.has_z and res.has_m
    g = ogr.CreateGeometryFromWkb(res.wkb)
    assert g.Is3D() and g.IsMeasured()
    assert g.GetZ() == 520.5 and g.GetM() == 12.25

    # PolyLineM (type 23) with Esri no-data M (-1e39) on second vertex
    plm = _pack_poly(23, [[(0.0, 0.0), (10.0, 0.0)]], m_vals=[5.5, -1e39])
    res_plm = decode_esri_shape(plm)
    assert not res_plm.has_z and res_plm.has_m
    gm = ogr.CreateGeometryFromWkb(res_plm.wkb)
    assert gm.IsMeasured() and gm.GetM(0) == 5.5 and gm.GetM(1) == 0.0

    ginfo = extract_geometry_info(1, res.wkb)
    assert ginfo.vertex_count == 1 and ginfo.has_z and ginfo.has_m


def test_extended_type_50_polyline_with_circular_arc_linearizes():
    # Type 50 (GeneralPolyline) with flags = 0x20000000 (has_curves)
    # Base: 1 part, 2 points (0,0) -> (10,0)
    # Modifier: 1 curve segment: start_pt_idx=0, type=1 (circular arc), center=(5,0) + angles/radius or midpt
    flags = 0x20000000
    blob = bytearray()
    blob += struct.pack("<I4d2I", 50 | flags, 0.0, 0.0, 10.0, 5.0, 1, 2)
    blob += struct.pack("<I", 0)  # part 0 start
    blob += struct.pack("<4d", 0.0, 0.0, 10.0, 0.0)  # 2 base vertices
    # Esri segment modifier count = 1, seg_type = 1 (CircularArc), start_index = 0, interior_pt = (5.0, 5.0)
    blob += struct.pack("<III2d", 1, 1, 0, 5.0, 5.0)
    res = decode_esri_shape(bytes(blob), curve_angle_deg=5.0)
    assert res.had_linearized_curves is True
    g = ogr.CreateGeometryFromWkb(res.wkb)
    assert g.GetPointCount() > 2
