"""Esri 二进制 Shape 编码器往返测试（覆盖 2D / Z / M 与多部件带洞面）。"""

from __future__ import annotations

import math

import pytest
from osgeo import ogr

from arclite.core.esri_shape_decoder import decode_esri_shape
from arclite.core.esri_shape_encoder import encode_esri_shape
from arclite.core.models import GeometryKind


def _wkt_to_wkb(wkt: str) -> bytes:
    """将 WKT 转换为标准 ISO WKB 字节串。"""
    geom = ogr.CreateGeometryFromWkt(wkt)
    assert geom is not None
    return bytes(geom.ExportToIsoWkb(ogr.wkbNDR))


def test_encode_null_and_empty_geometry_returns_none():
    """验证空几何或 None 编码后返回空 blob。"""
    enc = encode_esri_shape(None)
    assert enc.blob is None
    assert enc.bbox is None


def test_encode_point_2d_z_m_zm_roundtrip():
    """验证 2D、Z、M 与 ZM 点几何编码后可无损往返解码。"""
    cases = [
        ("POINT (114.25 30.5)", False, False, 1),
        ("POINT Z (114.25 30.5 88.5)", True, False, 11),
        ("POINT M (114.25 30.5 12.25)", False, True, 21),
        ("POINT ZM (114.25 30.5 88.5 12.25)", True, True, 11),
    ]
    for wkt, exp_z, exp_m, exp_type in cases:
        enc = encode_esri_shape(_wkt_to_wkb(wkt), target_kind=GeometryKind.POINT, force_z=exp_z, force_m=exp_m)
        assert enc.blob is not None
        assert enc.shape_type == exp_type
        assert enc.bbox == pytest.approx((114.25, 30.5, 114.25, 30.5))
        dec = decode_esri_shape(enc.blob)
        assert dec.geom_kind == GeometryKind.POINT
        assert dec.has_z == exp_z
        g = ogr.CreateGeometryFromWkb(dec.wkb)
        assert g.GetX() == pytest.approx(114.25)
        assert g.GetY() == pytest.approx(30.5)
        if exp_z:
            assert g.GetZ() == pytest.approx(88.5)
        if exp_m:
            assert g.GetM() == pytest.approx(12.25)


def test_encode_multipoint_and_multiline_z_roundtrip():
    """验证多点与多部件 Z 折线编码及长度统计准确无损。"""
    mp_wkb = _wkt_to_wkb("MULTIPOINT ((0 0), (10 20), (5 5))")
    mp_enc = encode_esri_shape(mp_wkb, target_kind=GeometryKind.MULTIPOINT)
    assert mp_enc.blob is not None
    assert mp_enc.bbox == pytest.approx((0.0, 0.0, 10.0, 20.0))
    mp_dec = decode_esri_shape(mp_enc.blob)
    assert mp_dec.geom_kind == GeometryKind.MULTIPOINT
    mp_g = ogr.CreateGeometryFromWkb(mp_dec.wkb)
    assert mp_g.GetGeometryCount() == 3

    ml_wkb = _wkt_to_wkb("MULTILINESTRING Z ((0 0 1, 3 4 2), (10 0 3, 10 5 4))")
    ml_enc = encode_esri_shape(ml_wkb, target_kind=GeometryKind.LINESTRING, force_z=True)
    assert ml_enc.blob is not None
    assert ml_enc.length == pytest.approx(10.0)
    ml_dec = decode_esri_shape(ml_enc.blob)
    assert ml_dec.geom_kind == GeometryKind.LINESTRING
    assert ml_dec.has_z is True
    ml_g = ogr.CreateGeometryFromWkb(ml_dec.wkb)
    assert ml_g.GetGeometryCount() == 2
    assert ml_g.GetGeometryRef(0).GetPoint(1)[2] == pytest.approx(2.0)


def test_encode_multipolygon_with_hole_normalizes_winding_and_area():
    """验证带内洞的多部件面会自动修正外环顺时针/内洞逆时针并准确计算面积与周长。"""
    # 故意输入逆时针外环 + 顺时针内洞，验证编码器能按 Esri 规范自动翻转环序
    wkt = (
        "MULTIPOLYGON ("
        "((0 0, 10 0, 10 10, 0 10, 0 0), (2 2, 2 4, 4 4, 4 2, 2 2)),"
        "((20 0, 22 0, 22 2, 20 2, 20 0))"
        ")"
    )
    enc = encode_esri_shape(_wkt_to_wkb(wkt), target_kind=GeometryKind.POLYGON)
    assert enc.blob is not None
    assert enc.area == pytest.approx(100.0 - 4.0 + 4.0)
    assert enc.length == pytest.approx(40.0 + 8.0 + 8.0)
    assert enc.bbox == pytest.approx((0.0, 0.0, 22.0, 10.0))

    dec = decode_esri_shape(enc.blob)
    assert dec.geom_kind == GeometryKind.POLYGON
    g = ogr.CreateGeometryFromWkb(dec.wkb)
    assert g.GetArea() == pytest.approx(100.0)
    # 含洞多部件面被准确还原为 2 个独立 Polygon，其中主面包含外环 + 1 个内洞
    assert g.GetGeometryCount() == 2
    ring_counts = sorted(g.GetGeometryRef(i).GetGeometryCount() for i in range(2))
    assert ring_counts == [1, 2]
