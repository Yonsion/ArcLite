"""Tests for OgrEngine across GDB, GPKG, SHP (GB18030), and atomic GeoJSON."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from arclite.core.engine_ogr import OgrEngine
from arclite.core.errors import ValidationError
from arclite.core.models import EditBatch, FieldSpec, LogicalFieldType


def test_gdb_catalog_subtypes_aliases_and_domains(sample_gdb: Path):
    with OgrEngine(str(sample_gdb), "ds1") as eng:
        cat = eng.get_catalog()
        assert any(n.kind == "dataset" and n.label == "FD_Base" for n in cat.children)
        assert any(n.kind == "table" and n.layer_name == "AttrOnly" for n in cat.children)
        info = eng.get_layer_info("Parcels")
        assert info.dataset_name == "FD_Base"
        assert info.has_z is True
        by_name = {f.name: f for f in info.fields}
        assert by_name["CODE_S"].field_type == LogicalFieldType.SHORT
        assert by_name["RATIO_F"].field_type == LogicalFieldType.FLOAT
        assert by_name["DLBM"].alias == "地类编码"
        assert by_name["DLBM"].domain_name == "DM_DL"
        assert "DM_DL" in info.domains and info.domains["DM_DL"].coded_values["0101"] == "水田"


def test_gdb_schema_crud_and_attribute_commit(sample_gdb: Path):
    with OgrEngine(str(sample_gdb), "ds1") as eng:
        eng.add_fields("Parcels", [FieldSpec("BZ", LogicalFieldType.TEXT, alias="备注", width=80)])
        eng.alter_field("Parcels", "BZ", FieldSpec("BZ_NEW", LogicalFieldType.TEXT, alias="新备注", width=100))
        fids = eng.query_fids("Parcels", "DLBM = '0101'")
        assert len(fids) == 2
        eng.commit_edits("Parcels", EditBatch(updates={fids[0]: {"BZ_NEW": "已核查"}}, deletes=[fids[1]]))

    with OgrEngine(str(sample_gdb), "ds1") as eng2:
        info = eng2.get_layer_info("Parcels")
        names = {f.name: f for f in info.fields}
        assert "BZ_NEW" in names and names["BZ_NEW"].alias == "新备注"
        all_fids = eng2.query_fids("Parcels")
        assert len(all_fids) == 2
        page = eng2.fetch_page("Parcels", [fids[0]])
        bz_idx = [i for i, f in enumerate(info.fields) if f.name == "BZ_NEW"][0]
        assert page.rows[0][bz_idx] == "已核查"
        with pytest.raises(ValidationError):
            eng2.delete_fields("Parcels", ["OBJECTID"])
        eng2.delete_fields("Parcels", ["BZ_NEW"])
        assert "BZ_NEW" not in {f.name for f in eng2.get_layer_info("Parcels").fields}


def test_alter_field_alias_only_preserves_width_allows_clear_and_blocks_unsupported_formats(
    tmp_path: Path, sample_gpkg: Path, sample_shp_gb18030: Path
):
    """验证仅修改别名时不篡改 width=0 文本宽度、支持清空别名，且不支持别名的格式明确报错。"""
    from osgeo import gdal, ogr, osr

    gdb = tmp_path / "alias_only.gdb"
    ds = gdal.GetDriverByName("OpenFileGDB").Create(str(gdb), 0, 0, 0, gdal.GDT_Unknown)
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4490)
    lyr = ds.CreateLayer("Parcels", srs, ogr.wkbPoint)
    # 不限宽度文本字段（width=0）与历史 SQL 保留字字段
    lyr.CreateField(ogr.FieldDefn("MEMO", ogr.OFTString))
    lyr.CreateField(ogr.FieldDefn("DATE", ogr.OFTString))
    ds = None

    with OgrEngine(str(gdb), "ds_alias") as eng:
        eng.alter_field("Parcels", "MEMO", FieldSpec("MEMO", LogicalFieldType.TEXT, alias="备注说明", width=0))
        eng.alter_field("Parcels", "DATE", FieldSpec("DATE", LogicalFieldType.TEXT, alias="调查日期", width=0))
        by_name = {f.name: f for f in eng.get_layer_info("Parcels").fields}
        assert by_name["MEMO"].alias == "备注说明"
        assert by_name["MEMO"].width == 0
        assert by_name["DATE"].alias == "调查日期"

        # 清空别名
        eng.alter_field("Parcels", "MEMO", FieldSpec("MEMO", LogicalFieldType.TEXT, alias="", width=0))

    with OgrEngine(str(gdb), "ds_alias") as eng2:
        by_name2 = {f.name: f for f in eng2.get_layer_info("Parcels").fields}
        assert by_name2["MEMO"].alias == ""
        assert by_name2["MEMO"].width == 0
        assert by_name2["DATE"].alias == "调查日期"

    # GPKG 仅修改别名与清空别名
    with OgrEngine(str(sample_gpkg), "ds_gp") as geng:
        geng.alter_field("Points", "NAME", FieldSpec("NAME", LogicalFieldType.TEXT, alias="点名称", width=40))
        assert {f.name: f for f in geng.get_layer_info("Points").fields}["NAME"].alias == "点名称"
        geng.alter_field("Points", "NAME", FieldSpec("NAME", LogicalFieldType.TEXT, alias="", width=40))
    with OgrEngine(str(sample_gpkg), "ds_gp") as geng2:
        assert {f.name: f for f in geng2.get_layer_info("Points").fields}["NAME"].alias == ""

    # SHP 不支持别名，强行设置别名应抛出 ValidationError 而非静默丢失
    with OgrEngine(str(sample_shp_gb18030), "ds_shp") as seng:
        with pytest.raises(ValidationError):
            seng.alter_field("legacy_cn", "NAME", FieldSpec("NAME", LogicalFieldType.TEXT, alias="地名", width=50))


def test_insert_field_at_specific_position_across_gdb_gpkg_shp_geojson(sample_gdb: Path, sample_gpkg: Path, sample_shp_gb18030: Path, sample_geojson: Path):
    # GDB (rebuilds layer cleanly inside FD_Base, preserves aliases, domains, Z-geoms, and count)
    with OgrEngine(str(sample_gdb), "ds1") as eng:
        eng.add_fields("Parcels", [FieldSpec("MID_COL", LogicalFieldType.TEXT, alias="中间列", width=30)], insert_after="DLBM")
        info = eng.get_layer_info("Parcels")
        names = [f.name for f in info.fields]
        assert names.index("MID_COL") == names.index("DLBM") + 1
        assert info.dataset_name == "FD_Base"
        assert info.has_z and info.feature_count == 3
        by_name = {f.name: f for f in info.fields}
        assert by_name["DLBM"].alias == "地类编码" and by_name["DLBM"].domain_name == "DM_DL"
        assert by_name["MID_COL"].alias == "中间列"

    # GPKG (OLCReorderFields)
    with OgrEngine(str(sample_gpkg), "ds2") as geng:
        geng.add_fields("Points", [FieldSpec("MID_G", LogicalFieldType.TEXT, width=20)], insert_after="NAME")
        gnames = [f.name for f in geng.get_layer_info("Points").fields]
        assert gnames.index("MID_G") == gnames.index("NAME") + 1

    # SHP (OLCReorderFields)
    with OgrEngine(str(sample_shp_gb18030), "ds3") as seng:
        seng.add_fields("legacy_cn", [FieldSpec("MID_S", LogicalFieldType.TEXT, width=20)], insert_after="FID")
        snames = [f.name for f in seng.get_layer_info("legacy_cn").fields]
        assert snames.index("MID_S") == 1

    # GeoJSON (atomic rewrite in exact order)
    with OgrEngine(str(sample_geojson), "ds4") as jeng:
        jeng.add_fields("sample", [FieldSpec("MID_J", LogicalFieldType.TEXT, width=20)], insert_after="FID")
        jnames = [f.name for f in jeng.get_layer_info("sample").fields]
        assert jnames.index("MID_J") == 1


def test_gpkg_transaction_rollback_on_failure(sample_gpkg: Path):
    with OgrEngine(str(sample_gpkg), "ds2") as eng:
        fids = eng.query_fids("Points")
        # 2nd update targets a non-existent FID to trigger mid-transaction error
        with pytest.raises(Exception):
            eng.commit_edits("Points", EditBatch(updates={fids[0]: {"NAME": "CHANGED"}, 999999: {"NAME": "BAD"}}))

    with OgrEngine(str(sample_gpkg), "ds2") as eng2:
        page = eng2.fetch_page("Points", fids)
        assert page.rows[0][1] == "P1"


def test_shp_gb18030_without_cpg_and_repack_after_delete(sample_shp_gb18030: Path):
    with OgrEngine(str(sample_shp_gb18030), "ds3") as eng:
        fids = eng.query_fids("legacy_cn")
        assert len(fids) == 3
        page = eng.fetch_page("legacy_cn", fids)
        assert page.rows[0][1] == "武汉东湖"
        eng.commit_edits("legacy_cn", EditBatch(deletes=[fids[1]]))

    with OgrEngine(str(sample_shp_gb18030), "ds3") as eng2:
        fids2 = eng2.query_fids("legacy_cn")
        assert len(fids2) == 2


def test_geojson_atomic_rewrite_and_failure_preserves_original(sample_geojson: Path, monkeypatch):
    with OgrEngine(str(sample_geojson), "ds4") as eng:
        fids = eng.query_fids("sample")
        eng.add_fields("sample", [FieldSpec("NOTE", LogicalFieldType.TEXT, width=30)])
        eng.commit_edits("sample", EditBatch(updates={fids[0]: {"NOTE": "ok"}}))

    with OgrEngine(str(sample_geojson), "ds4") as eng2:
        info = eng2.get_layer_info("sample")
        assert any(f.name == "NOTE" for f in info.fields)
        before_bytes = sample_geojson.read_bytes()

        def boom_replace(src, dst):
            raise OSError("simulated atomic replace failure")

        monkeypatch.setattr(os, "replace", boom_replace)
        fids2 = eng2.query_fids("sample")
        with pytest.raises(Exception):
            eng2.commit_edits("sample", EditBatch(updates={fids2[0]: {"NOTE": "corrupt"}}))
        assert sample_geojson.read_bytes() == before_bytes


def test_shp_utf8_150_rows_without_cpg_decodes_cleanly(tmp_path: Path):
    from osgeo import ogr, osr
    shp = tmp_path / "utf8_150.shp"
    drv = ogr.GetDriverByName("ESRI Shapefile")
    ds = drv.CreateDataSource(str(shp))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    lyr = ds.CreateLayer("utf8_150", srs, ogr.wkbPoint, options=["ENCODING=UTF-8"])
    lyr.CreateField(ogr.FieldDefn("NAME", ogr.OFTString))
    defn = lyr.GetLayerDefn()
    for i in range(150):
        f = ogr.Feature(defn)
        f.SetField("NAME", f"中文地名_{i}")
        pt = ogr.Geometry(ogr.wkbPoint)
        pt.AddPoint(114.0, 30.0)
        f.SetGeometry(pt)
        lyr.CreateFeature(f)
    ds = None
    cpg = tmp_path / "utf8_150.cpg"
    if cpg.exists():
        cpg.unlink()

    with OgrEngine(str(shp), "ds_utf8") as eng:
        fids = eng.query_fids("utf8_150")
        assert len(fids) == 150
        page = eng.fetch_page("utf8_150", [fids[0]])
        assert page.rows[0][1] == "中文地名_0"

