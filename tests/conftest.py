"""Shared pytest fixtures for ArcLite unit, engine, and UI tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from osgeo import gdal, ogr, osr

gdal.UseExceptions()


@pytest.fixture(scope="session")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_srs(epsg: int = 4526) -> osr.SpatialReference:
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(epsg)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def _create_field_defn(name: str, ogr_type: int, subtype: int = ogr.OFSTNone, width: int = 0) -> ogr.FieldDefn:
    fd = ogr.FieldDefn(name, ogr_type)
    if subtype != ogr.OFSTNone:
        fd.SetSubType(subtype)
    if width > 0:
        fd.SetWidth(width)
    return fd


@pytest.fixture
def sample_gdb(tmp_path: Path) -> Path:
    gdb_path = tmp_path / "sample.gdb"
    drv = ogr.GetDriverByName("OpenFileGDB")
    ds = drv.CreateDataSource(str(gdb_path))
    srs = _make_srs(4526)

    # Add Coded & Range domains
    coded = ogr.CreateCodedFieldDomain("DM_DL", "地类编码域", ogr.OFTString, ogr.OFSTNone, {"0101": "水田", "0201": "乔木林地"})
    rng = ogr.CreateRangeFieldDomain("DM_MJ", "面积范围域", ogr.OFTReal, ogr.OFSTNone, 0.0, True, 100000.0, True)
    ds.AddFieldDomain(coded)
    ds.AddFieldDomain(rng)

    # Feature Dataset FD_Base -> PolygonZ Parcels
    lyr = ds.CreateLayer("Parcels", srs, ogr.wkbPolygon25D, options=["FEATURE_DATASET=FD_Base"])
    f_code = _create_field_defn("CODE_S", ogr.OFTInteger, ogr.OFSTInt16)
    f_ratio = _create_field_defn("RATIO_F", ogr.OFTReal, ogr.OFSTFloat32)
    f_dlbm = _create_field_defn("DLBM", ogr.OFTString, width=20)
    f_dlbm.SetAlternativeName("地类编码")
    f_dlbm.SetDomainName("DM_DL")
    f_mj = _create_field_defn("MJ", ogr.OFTReal)
    f_mj.SetDomainName("DM_MJ")
    f_dt = _create_field_defn("RQ", ogr.OFTDate)
    for f in (f_code, f_ratio, f_dlbm, f_mj, f_dt):
        lyr.CreateField(f)

    defn = lyr.GetLayerDefn()
    for idx, (code_val, dlbm, mj, rq, offset) in enumerate(
        [
            (1, "0101", 120.5, "2026-01-15", 0.0),
            (2, "0201", 340.0, "2026-02-20", 20.0),
            (3, "0101", 50.25, "2026-03-10", 40.0),
        ]
    ):
        feat = ogr.Feature(defn)
        feat.SetField("CODE_S", code_val)
        feat.SetField("RATIO_F", 0.75 + idx * 0.1)
        feat.SetField("DLBM", dlbm)
        feat.SetField("MJ", mj)
        feat.SetField("RQ", rq)
        ring = ogr.Geometry(ogr.wkbLinearRing)
        x0, y0 = 38500000.0 + offset, 3400000.0 + offset
        ring.AddPoint(x0, y0, 100.0 + idx)
        ring.AddPoint(x0 + 10.0, y0, 100.0 + idx)
        ring.AddPoint(x0 + 10.0, y0 + 10.0, 100.0 + idx)
        ring.AddPoint(x0, y0 + 10.0, 100.0 + idx)
        ring.AddPoint(x0, y0, 100.0 + idx)
        poly = ogr.Geometry(ogr.wkbPolygon25D)
        poly.AddGeometry(ring)
        feat.SetGeometry(poly)
        lyr.CreateFeature(feat)

    # Standalone non-spatial table AttrOnly
    tbl = ds.CreateLayer("AttrOnly", None, ogr.wkbNone)
    tbl.CreateField(_create_field_defn("MC", ogr.OFTString, width=50))
    tdefn = tbl.GetLayerDefn()
    for label in ("宗地一", "宗地二"):
        tf = ogr.Feature(tdefn)
        tf.SetField("MC", label)
        tbl.CreateFeature(tf)

    ds = None
    return gdb_path


@pytest.fixture
def sample_gpkg(tmp_path: Path) -> Path:
    gpkg_path = tmp_path / "sample.gpkg"
    drv = ogr.GetDriverByName("GPKG")
    ds = drv.CreateDataSource(str(gpkg_path))
    lyr = ds.CreateLayer("Points", _make_srs(4326), ogr.wkbPoint)
    lyr.CreateField(_create_field_defn("NAME", ogr.OFTString, width=40))
    lyr.CreateField(_create_field_defn("VAL", ogr.OFTInteger))
    defn = lyr.GetLayerDefn()
    for i, (nm, v) in enumerate([("P1", 10), ("P2", 20)]):
        feat = ogr.Feature(defn)
        feat.SetField("NAME", nm)
        feat.SetField("VAL", v)
        pt = ogr.Geometry(ogr.wkbPoint)
        pt.AddPoint(114.0 + i * 0.01, 30.0 + i * 0.01)
        feat.SetGeometry(pt)
        lyr.CreateFeature(feat)
    ds = None
    return gpkg_path


@pytest.fixture
def sample_shp_gb18030(tmp_path: Path) -> Path:
    shp_path = tmp_path / "legacy_cn.shp"
    drv = ogr.GetDriverByName("ESRI Shapefile")
    ds = drv.CreateDataSource(str(shp_path))
    lyr = ds.CreateLayer("legacy_cn", _make_srs(4326), ogr.wkbPoint, options=["ENCODING=GB18030"])
    lyr.CreateField(_create_field_defn("NAME", ogr.OFTString, width=50))
    defn = lyr.GetLayerDefn()
    for i, nm in enumerate(("武汉东湖", "光谷广场", "南湖大道")):
        feat = ogr.Feature(defn)
        feat.SetField("NAME", nm)
        pt = ogr.Geometry(ogr.wkbPoint)
        pt.AddPoint(114.3 + i * 0.01, 30.5 + i * 0.01)
        feat.SetGeometry(pt)
        lyr.CreateFeature(feat)
    ds = None
    cpg = tmp_path / "legacy_cn.cpg"
    if cpg.exists():
        cpg.unlink()
    return shp_path


@pytest.fixture
def sample_geojson(tmp_path: Path) -> Path:
    gj_path = tmp_path / "sample.geojson"
    drv = ogr.GetDriverByName("GeoJSON")
    ds = drv.CreateDataSource(str(gj_path))
    lyr = ds.CreateLayer("sample", _make_srs(4326), ogr.wkbPoint)
    lyr.CreateField(_create_field_defn("TITLE", ogr.OFTString, width=50))
    defn = lyr.GetLayerDefn()
    for i, title in enumerate(("A点", "B点")):
        feat = ogr.Feature(defn)
        feat.SetField("TITLE", title)
        pt = ogr.Geometry(ogr.wkbPoint)
        pt.AddPoint(114.1 + i * 0.1, 30.1 + i * 0.1)
        feat.SetGeometry(pt)
        lyr.CreateFeature(feat)
    ds = None
    return gj_path
