"""核心矢量重投影引擎单元测试（精度、七参数、多格式、容错、整库与取消清理）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from osgeo import ogr, osr

from arclite.core.crs_catalog import build_crs_info_from_epsg
from arclite.core.data_exporter import ExportScope
from arclite.core.engine_base import BaseGeoEngine, CancellationToken
from arclite.core.engine_ogr import OgrEngine
from arclite.core.errors import CancelledError, ValidationError
from arclite.core.models import (
    CatalogNode,
    EngineCapabilities,
    FieldSpec,
    GeometryKind,
    LayerInfo,
    LogicalFieldType,
)
from arclite.core.reprojector import (
    DatumTransformParams,
    MissingSourceCrsMode,
    preview_transform_point,
    reproject_datasource,
    reproject_layer,
)


def test_roundtrip_precision_across_standard_crs():
    c4526 = build_crs_info_from_epsg(4526)
    c4490 = build_crs_info_from_epsg(4490)
    c4326 = build_crs_info_from_epsg(4326)
    c3857 = build_crs_info_from_epsg(3857)

    x0, y0 = 38520000.0, 3380000.0
    lon, lat = preview_transform_point(x0, y0, c4526, c4490)
    assert 113.0 < lon < 116.0 and 29.0 < lat < 32.0
    x1, y1 = preview_transform_point(lon, lat, c4490, c4526)
    assert abs(x1 - x0) < 1e-4 and abs(y1 - y0) < 1e-4

    mx, my = preview_transform_point(lon, lat, c4326, c3857)
    lon2, lat2 = preview_transform_point(mx, my, c3857, c4326)
    assert abs(lon2 - lon) < 1e-7 and abs(lat2 - lat) < 1e-7


def test_seven_param_helmert_pipeline_and_zm_preservation(sample_gdb: Path, tmp_path: Path):
    c4526 = build_crs_info_from_epsg(4526)
    c4490 = build_crs_info_from_epsg(4490)
    c4326 = build_crs_info_from_epsg(4326)

    p_no_param = preview_transform_point(38500000.0, 3400000.0, c4526, c4490)
    datum = DatumTransformParams(
        enabled=True,
        dx=12.5,
        dy=-24.0,
        dz=18.0,
        rx=0.1,
        ry=-0.2,
        rz=0.3,
        ds=1.5,
        convention="position_vector",
    )
    p_with_param = preview_transform_point(38500000.0, 3400000.0, c4526, c4490, datum_params=datum)
    assert abs(p_with_param[0] - p_no_param[0]) > 1e-5 or abs(p_with_param[1] - p_no_param[1]) > 1e-5

    out_gpkg = tmp_path / "parcels_4326_7p.gpkg"
    with OgrEngine(str(sample_gdb), "src") as eng:
        rep = reproject_layer(eng, "Parcels", c4326, out_gpkg, "gpkg", datum_params=datum)
        assert rep.total_features == 3
        assert rep.skipped_features == 0

    with OgrEngine(str(out_gpkg), "chk") as chk:
        info = chk.get_layer_info("Parcels")
        assert info.has_z is True
        assert info.crs is not None and info.crs.epsg == 4326
        batches = list(chk.iter_features("Parcels"))
        _, _, wkb, _ = batches[0][0]
        geom = ogr.CreateGeometryFromWkb(wkb)
        poly = geom.GetGeometryRef(0) if geom.GetGeometryName().startswith("MULTI") else geom
        ring = poly.GetGeometryRef(0)
        assert abs(ring.GetZ(0) - 100.0) < 1e-6


def test_single_layer_formats_scope_and_shapefile_cpg(sample_gdb: Path, tmp_path: Path):
    c4326 = build_crs_info_from_epsg(4326)
    c3857 = build_crs_info_from_epsg(3857)

    with OgrEngine(str(sample_gdb), "src") as eng:
        # SQL 筛选输出为 Shapefile（检查 UTF-8 .cpg）
        shp_out = tmp_path / "parcels_filtered.shp"
        rep_shp = reproject_layer(
            eng,
            "Parcels",
            c4326,
            shp_out,
            "shp",
            scope=ExportScope.FILTERED,
            where_sql="DLBM = '0101'",
        )
        assert rep_shp.total_features == 2
        assert shp_out.with_suffix(".cpg").exists()
        assert "UTF-8" in shp_out.with_suffix(".cpg").read_text(encoding="utf-8").upper()

        # 选中 FID 输出为非 4326 GeoJSON（应带 RFC7946=NO 与兼容性告警）
        fids = eng.query_fids("Parcels")
        gj_out = tmp_path / "parcels_3857.geojson"
        rep_gj = reproject_layer(
            eng,
            "Parcels",
            c3857,
            gj_out,
            "geojson",
            scope=ExportScope.SELECTED,
            selected_fids=[fids[0]],
        )
        assert rep_gj.total_features == 1
        assert rep_gj.warnings
        data = json.loads(gj_out.read_text(encoding="utf-8"))
        assert len(data["features"]) == 1
        coords = data["features"][0]["geometry"]["coordinates"]
        while isinstance(coords[0], list):
            coords = coords[0]
        assert abs(coords[0]) > 1_000_000.0


def test_missing_crs_override_and_bad_geometry_skip(tmp_path: Path):
    # 构造一个缺失 PRJ 的 Shapefile，其中第 2 条包含越界坐标（经度 99999）
    shp_in = tmp_path / "no_crs.shp"
    drv = ogr.GetDriverByName("ESRI Shapefile")
    ds = drv.CreateDataSource(str(shp_in))
    lyr = ds.CreateLayer("no_crs", None, ogr.wkbPoint)
    lyr.CreateField(ogr.FieldDefn("NAME", ogr.OFTString))
    defn = lyr.GetLayerDefn()
    for nm, x, y in [("正常点", 114.3, 30.5), ("坏点", 1e30, 1e30)]:
        feat = ogr.Feature(defn)
        feat.SetField("NAME", nm)
        pt = ogr.Geometry(ogr.wkbPoint)
        pt.AddPoint(x, y)
        feat.SetGeometry(pt)
        lyr.CreateFeature(feat)
    ds = None
    prj = shp_in.with_suffix(".prj")
    if prj.exists():
        prj.unlink()

    c4490 = build_crs_info_from_epsg(4490)
    c4526 = build_crs_info_from_epsg(4526)
    out_gpkg = tmp_path / "fixed.gpkg"

    with OgrEngine(str(shp_in), "no_crs") as eng:
        with pytest.raises(ValidationError):
            reproject_layer(eng, "no_crs", c4526, out_gpkg, "gpkg")

        rep = reproject_layer(
            eng,
            "no_crs",
            c4526,
            out_gpkg,
            "gpkg",
            source_crs_override=c4490,
        )
        assert rep.total_features == 1
        assert rep.skipped_features == 1
        assert rep.warnings


def test_datasource_batch_reproject_and_cancel_cleanup(sample_gdb: Path, tmp_path: Path):
    c4490 = build_crs_info_from_epsg(4490)
    out_gdb = tmp_path / "batch_4490.gdb"

    with OgrEngine(str(sample_gdb), "src") as eng:
        rep = reproject_datasource(
            eng,
            ["Parcels", "AttrOnly"],
            c4490,
            out_gdb,
            target_format="gdb",
        )
        assert rep.layers_reprojected == 1
        assert rep.layers_copied_as_is == 1
        assert rep.total_features == 5

    with OgrEngine(str(out_gdb), "chk") as chk:
        p_info = chk.get_layer_info("Parcels")
        assert p_info.dataset_name == "FD_Base"
        assert p_info.has_z is True
        assert p_info.crs is not None and p_info.crs.epsg == 4490
        by_name = {f.name: f for f in p_info.fields}
        assert by_name["DLBM"].alias == "地类编码"
        assert "DM_DL" in p_info.domains
        a_info = chk.get_layer_info("AttrOnly")
        assert a_info.geometry_kind == GeometryKind.NONE
        assert a_info.feature_count == 2

    # 测试取消令牌触发后自动清理半成品输出
    cancelled_gdb = tmp_path / "cancelled_out.gdb"
    tok = CancellationToken()
    tok.cancel()
    with OgrEngine(str(sample_gdb), "src2") as eng:
        with pytest.raises(CancelledError):
            reproject_datasource(
                eng,
                ["Parcels", "AttrOnly"],
                c4490,
                cancelled_gdb,
                target_format="gdb",
                token=tok,
            )
    assert not cancelled_gdb.exists()


def test_datasource_missing_crs_skip_vs_default(tmp_path: Path):
    class _MissingCrsEngine(BaseGeoEngine):
        def __init__(self):
            super().__init__("mem", "mem")
            self.caps = EngineCapabilities(
                False, True, False, False, False, False, False, False, False, False, False, False, "OGRSQL"
            )
            self.info = LayerInfo(
                "mem",
                "MissingLayer",
                "",
                None,
                GeometryKind.POINT,
                False,
                False,
                1,
                "FID",
                "Shape",
                (114.0, 30.0, 114.0, 30.0),
                None,
                [FieldSpec("FID", LogicalFieldType.LONG, is_system=True, nullable=False)],
                {},
                self.caps,
            )

        def open(self): pass
        def close(self): pass
        def get_catalog(self): return CatalogNode("mem", "mem", "datasource")
        def get_layer_info(self, layer_name): return self.info
        def query_fids(self, layer_name, where_sql=None): return [1]
        def fetch_page(self, layer_name, fids): raise NotImplementedError
        def iter_geometries(self, layer_name, where_sql=None, token=None, batch_size=2000): yield []
        def get_feature_detail(self, layer_name, fid): raise NotImplementedError
        def commit_edits(self, layer_name, batch): raise NotImplementedError
        def add_fields(self, layer_name, fields): raise NotImplementedError
        def delete_fields(self, layer_name, field_names): raise NotImplementedError
        def alter_field(self, layer_name, old_name, new_spec): raise NotImplementedError

        def iter_features(self, layer_name, where_sql=None, fids=None, include_geom=True, token=None, batch_size=2000):
            pt = ogr.Geometry(ogr.wkbPoint)
            pt.AddPoint(114.3, 30.5)
            yield [(1, [1], pt.ExportToWkb(), False)]

    eng = _MissingCrsEngine()
    c4490 = build_crs_info_from_epsg(4490)
    c4526 = build_crs_info_from_epsg(4526)

    rep_skip = reproject_datasource(
        eng,
        ["MissingLayer"],
        c4526,
        tmp_path / "skip.gpkg",
        target_format="gpkg",
        missing_crs_mode=MissingSourceCrsMode.SKIP,
    )
    assert rep_skip.layers_skipped == 1
    assert rep_skip.layers_reprojected == 0

    rep_def = reproject_datasource(
        eng,
        ["MissingLayer"],
        c4526,
        tmp_path / "use_def.gpkg",
        target_format="gpkg",
        missing_crs_mode=MissingSourceCrsMode.USE_DEFAULT,
        default_source_crs=c4490,
    )
    assert rep_def.layers_reprojected == 1
    assert rep_def.total_features == 1


def test_reproject_layer_and_datasource_to_mdb(sample_gdb: Path, tmp_path: Path):
    """验证单图层按筛选范围及整库批量坐标系转化均支持直接输出规范 .mdb。"""
    from arclite.core.engine_mdb import MdbEngine
    from arclite.utils.odbc_checker import is_access_driver_ready

    if not is_access_driver_ready():
        pytest.skip("本机未安装 64 位 Access ODBC 驱动")

    c4490 = build_crs_info_from_epsg(4490)

    # 1. 单图层按 SQL 筛选范围重投影输出 .mdb
    out_layer_mdb = tmp_path / "layer_4490.mdb"
    with OgrEngine(str(sample_gdb), "src_l") as eng:
        rep_l = reproject_layer(
            eng,
            "Parcels",
            c4490,
            out_layer_mdb,
            "mdb",
            scope=ExportScope.FILTERED,
            where_sql="DLBM = '0101'",
            mdb_engine_mode="pyodbc",
        )
        assert rep_l.total_features == 2
        assert rep_l.layers_reprojected == 1
        assert rep_l.mdb_engine_used == "pyodbc"

    with MdbEngine(str(out_layer_mdb), "chk_l") as meng:
        pinfo = meng.get_layer_info("Parcels")
        assert pinfo.feature_count == 2
        assert pinfo.crs is not None and pinfo.crs.epsg == 4490
        assert pinfo.has_z is True
        assert {f.name: f for f in pinfo.fields}["DLBM"].alias == "地类编码"

    # 2. 整库批量重投影输出 .mdb（保留要素集、值域、别名与纯属性表）
    out_ds_mdb = tmp_path / "batch_4490.mdb"
    with OgrEngine(str(sample_gdb), "src_d") as eng:
        rep_d = reproject_datasource(
            eng,
            ["Parcels", "AttrOnly"],
            c4490,
            out_ds_mdb,
            target_format="mdb",
            mdb_engine_mode="pyodbc",
        )
        assert rep_d.layers_reprojected == 1
        assert rep_d.layers_copied_as_is == 1
        assert rep_d.total_features == 5
        assert rep_d.mdb_engine_used == "pyodbc"

    with MdbEngine(str(out_ds_mdb), "chk_d") as meng2:
        pinfo2 = meng2.get_layer_info("Parcels")
        assert pinfo2.dataset_name == "FD_Base"
        assert pinfo2.crs is not None and pinfo2.crs.epsg == 4490
        assert "DM_DL" in pinfo2.domains
        ainfo2 = meng2.get_layer_info("AttrOnly")
        assert ainfo2.geometry_kind == GeometryKind.NONE
        assert ainfo2.feature_count == 2
