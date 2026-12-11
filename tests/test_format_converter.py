"""全向格式转换引擎（GDB ↔ MDB ↔ SHP / GPKG）与严格预检及单层导出扩展测试。"""

from __future__ import annotations

from pathlib import Path

import pytest
from osgeo import gdal, ogr, osr

from arclite.core.data_exporter import ExportScope, export_layer_data
from arclite.core.engine_mdb import MdbEngine
from arclite.core.engine_ogr import OgrEngine
from arclite.core.errors import ValidationError
from arclite.core.format_converter import (
    ConversionInputItem,
    ConversionOptions,
    convert_engine_layers,
    convert_sources,
    inspect_conversion_sources,
)
from arclite.core.models import GeometryKind
from arclite.utils.odbc_checker import is_access_driver_ready


def _make_shp(path: Path, epsg: int = 4490, field_name: str = "MC", val: str = "测试") -> Path:
    """创建一个用于测试的小型 Shapefile。"""
    drv = ogr.GetDriverByName("ESRI Shapefile")
    ds = drv.CreateDataSource(str(path))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(epsg)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    lyr = ds.CreateLayer(path.stem, srs, ogr.wkbPoint, options=["ENCODING=UTF-8"])
    fd = ogr.FieldDefn(field_name, ogr.OFTString)
    fd.SetWidth(40)
    lyr.CreateField(fd)
    feat = ogr.Feature(lyr.GetLayerDefn())
    feat.SetField(field_name, val)
    pt = ogr.Geometry(ogr.wkbPoint)
    pt.AddPoint(114.2, 30.5)
    feat.SetGeometry(pt)
    lyr.CreateFeature(feat)
    ds = None
    return path


def test_gdb_to_shp_strict_preflight_blocks_long_field_and_standalone_table(sample_gdb: Path, tmp_path: Path):
    """验证 GDB 转 SHP 时，严格预检拦截纯属性表和超 10 字节字段名，合法空间层则带 .cpg 写出。"""
    # 1. 勾选了纯属性表 AttrOnly -> 必须严格报错拦截且不产生输出目录内容
    out_dir_bad = tmp_path / "shp_bad_tbl"
    with OgrEngine(str(sample_gdb), "g1") as eng:
        with pytest.raises(ValidationError, match="纯属性表"):
            convert_engine_layers(
                eng,
                ["Parcels", "AttrOnly"],
                out_dir_bad,
                ConversionOptions(target_format="shp", shp_encoding="UTF-8"),
            )
    assert not out_dir_bad.exists() or not any(out_dir_bad.iterdir())

    # 2. 含超过 10 字节字段名 -> 必须严格报错拦截
    gdb_long = tmp_path / "long_field.gdb"
    ds = gdal.GetDriverByName("OpenFileGDB").Create(str(gdb_long), 0, 0, 0, gdal.GDT_Unknown)
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4490)
    lyr = ds.CreateLayer("L1", srs, ogr.wkbPoint)
    lyr.CreateField(ogr.FieldDefn("VERY_LONG_FIELD_NAME", ogr.OFTString))
    ds = None
    with OgrEngine(str(gdb_long), "g2") as eng:
        with pytest.raises(ValidationError, match="10 字节"):
            convert_engine_layers(
                eng,
                ["L1"],
                tmp_path / "shp_bad_len",
                ConversionOptions(target_format="shp", shp_encoding="UTF-8"),
            )

    # 3. 合法空间图层 Parcels -> 成功输出 .shp 与 UTF-8 .cpg
    out_dir_ok = tmp_path / "shp_ok"
    with OgrEngine(str(sample_gdb), "g1") as eng:
        rep = convert_engine_layers(
            eng,
            ["Parcels"],
            out_dir_ok,
            ConversionOptions(target_format="shp", shp_encoding="UTF-8"),
        )
    assert rep.layers_converted == 1
    assert rep.total_features == 3
    shp_file = out_dir_ok / "Parcels.shp"
    cpg_file = out_dir_ok / "Parcels.cpg"
    assert shp_file.is_file()
    assert cpg_file.read_text(encoding="utf-8").strip().upper() == "UTF-8"


def test_multi_shp_folder_merge_to_gdb_and_strict_name_checks(tmp_path: Path):
    """验证多 SHP/整文件夹合并转入 GDB，并拦截非法文件名、重名与同要素集 CRS 冲突。"""
    src_dir = tmp_path / "shps"
    src_dir.mkdir()
    shp_a = _make_shp(src_dir / "RoadA.shp", epsg=4490, val="道路甲")
    shp_b = _make_shp(src_dir / "PointB.shp", epsg=4490, val="点位乙")

    cands = inspect_conversion_sources([src_dir])
    assert {c.layer_name for c in cands} == {"RoadA", "PointB"}

    out_gdb = tmp_path / "merged.gdb"
    items = [
        ConversionInputItem(source_path=shp_a, layer_name="RoadA"),
        ConversionInputItem(source_path=shp_b, layer_name="PointB"),
    ]
    rep = convert_sources(
        items,
        out_gdb,
        ConversionOptions(target_format="gdb", target_dataset="FD_Merged"),
    )
    assert rep.layers_converted == 2
    assert rep.total_features == 2
    with OgrEngine(str(out_gdb), "mg") as eng:
        ra = eng.get_layer_info("RoadA")
        pb = eng.get_layer_info("PointB")
        assert ra.dataset_name == "FD_Merged" and pb.dataset_name == "FD_Merged"

    # 目标已存在且未勾选覆盖 -> 严格拦截
    with pytest.raises(ValidationError, match="已存在"):
        convert_sources(items, out_gdb, ConversionOptions(target_format="gdb", overwrite=False))

    # 非法文件名（数字开头） -> 严格拦截
    bad_shp = _make_shp(tmp_path / "123_bad.shp", epsg=4490)
    with pytest.raises(ValidationError, match="非法"):
        convert_sources(
            [ConversionInputItem(source_path=bad_shp, layer_name="123_bad")],
            tmp_path / "bad.gdb",
            ConversionOptions(target_format="gdb"),
        )

    # 同要素集内 CRS 不一致 -> 严格拦截
    shp_4326 = _make_shp(tmp_path / "OtherCrs.shp", epsg=4526)
    with pytest.raises(ValidationError, match="坐标系"):
        convert_sources(
            [
                ConversionInputItem(source_path=shp_a, layer_name="RoadA"),
                ConversionInputItem(source_path=shp_4326, layer_name="OtherCrs"),
            ],
            tmp_path / "crs_mismatch.gdb",
            ConversionOptions(target_format="gdb", target_dataset="FD_Same"),
        )


@pytest.mark.skipif(not is_access_driver_ready(), reason="本机未安装 64 位 Access ODBC 驱动")
def test_full_six_way_gdb_mdb_shp_roundtrip_and_export_scopes(sample_gdb: Path, tmp_path: Path):
    """验证 GDB → MDB → SHP → MDB → GDB 闭环及单图层按筛选/选中范围导出 SHP/GDB/MDB。"""
    # 1. GDB → MDB（使用 pyodbc 快速验证完整闭环）
    mdb_path = tmp_path / "from_gdb.mdb"
    with OgrEngine(str(sample_gdb), "g1") as eng:
        rep_mdb = convert_engine_layers(
            eng,
            ["Parcels", "AttrOnly"],
            mdb_path,
            ConversionOptions(target_format="mdb", mdb_engine_mode="pyodbc"),
        )
    assert rep_mdb.layers_converted == 2 and rep_mdb.mdb_engine_used == "pyodbc"

    # 2. MDB → SHP
    shp_dir = tmp_path / "from_mdb_shp"
    with MdbEngine(str(mdb_path), "m1") as meng:
        rep_shp = convert_engine_layers(
            meng,
            ["Parcels"],
            shp_dir,
            ConversionOptions(target_format="shp", shp_encoding="UTF-8"),
        )
    assert rep_shp.layers_converted == 1
    assert (shp_dir / "Parcels.shp").is_file()

    # 3. SHP → MDB
    mdb_from_shp = tmp_path / "from_shp.mdb"
    rep_s2m = convert_sources(
        [ConversionInputItem(source_path=shp_dir / "Parcels.shp", layer_name="Parcels")],
        mdb_from_shp,
        ConversionOptions(target_format="mdb", mdb_engine_mode="pyodbc"),
    )
    assert rep_s2m.layers_converted == 1 and rep_s2m.total_features == 3

    # 4. MDB → GDB
    gdb_back = tmp_path / "back.gdb"
    with MdbEngine(str(mdb_from_shp), "m2") as meng2:
        rep_m2g = convert_engine_layers(
            meng2,
            ["Parcels"],
            gdb_back,
            ConversionOptions(target_format="gdb"),
        )
    assert rep_m2g.layers_converted == 1 and rep_m2g.total_features == 3

    # 5. 单图层按 FILTERED / SELECTED 范围导出为 SHP / GDB / MDB
    with OgrEngine(str(sample_gdb), "g_exp") as eng:
        fids = eng.query_fids("Parcels", "DLBM = '0101'")
        assert len(fids) == 2

        cnt_shp = export_layer_data(
            eng, "Parcels", tmp_path / "exp_filtered.shp", "shp",
            ExportScope.FILTERED, where_sql="DLBM = '0101'",
        )
        assert cnt_shp == 2

        cnt_gdb = export_layer_data(
            eng, "Parcels", tmp_path / "exp_sel.gdb", "gdb",
            ExportScope.SELECTED, selected_fids=[fids[0]],
        )
        assert cnt_gdb == 1

        cnt_mdb = export_layer_data(
            eng, "Parcels", tmp_path / "exp_sel.mdb", "mdb",
            ExportScope.SELECTED, selected_fids=[fids[0]],
            mdb_engine_mode="pyodbc",
        )
        assert cnt_mdb == 1
        with MdbEngine(str(tmp_path / "exp_sel.mdb"), "m_exp") as mchk:
            assert mchk.get_layer_info("Parcels").feature_count == 1
