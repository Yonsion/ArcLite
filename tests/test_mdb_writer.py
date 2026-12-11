"""ArcGIS 10.x 探测与双引擎 MDB 写入器（arcpy 主引擎 + pyodbc 回退引擎）测试。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from arclite.core.arcgis_locator import detect_arcgis10_python
from arclite.core.engine_mdb import MdbEngine
from arclite.core.engine_ogr import OgrEngine
from arclite.core.mdb_writer import MdbLayerSource, find_mdb_template, write_layers_to_mdb
from arclite.core.models import GeometryKind
from arclite.utils.odbc_checker import is_access_driver_ready


def _collect_sources_from_engine(eng: OgrEngine, layer_names: list[str]) -> list[MdbLayerSource]:
    """从 OgrEngine 收集待写入 MDB 的图层源定义列表。"""
    sources: list[MdbLayerSource] = []
    for lname in layer_names:
        info = eng.get_layer_info(lname)
        rows = []
        for batch in eng.iter_features(lname, include_geom=(info.geometry_kind != GeometryKind.NONE)):
            rows.extend(batch)
        sources.append(MdbLayerSource(layer_info=info, features=rows))
    return sources


def test_find_mdb_template_and_locator_handles_invalid_path():
    """验证内置空白 10.x MDB 模板存在，且非法自定义 ArcGIS Python 路径被安全拒绝。"""
    tpl = find_mdb_template()
    assert tpl.exists() and tpl.stat().st_size > 100_000
    assert detect_arcgis10_python(custom_path=r"Z:\nonexistent\python.exe") is None


@pytest.mark.skipif(not is_access_driver_ready(), reason="本机未安装 64 位 Access ODBC 驱动")
def test_pyodbc_mdb_writer_preserves_datasets_aliases_domains_crs_and_table(sample_gdb: Path, tmp_path: Path):
    """验证 pyodbc 回退引擎写出的 MDB 能被 MdbEngine 与真实 ArcMap 10.x 正常读取。"""
    out_mdb = tmp_path / "pyodbc_out.mdb"
    with OgrEngine(str(sample_gdb), "g1") as eng:
        sources = _collect_sources_from_engine(eng, ["Parcels", "AttrOnly"])

    result = write_layers_to_mdb(sources, out_mdb, mode="pyodbc", overwrite=False)
    assert result.engine_used == "pyodbc"
    assert result.layers_written == 2
    assert result.total_features == 5
    assert out_mdb.exists()

    with MdbEngine(str(out_mdb), "m1") as meng:
        cat = meng.get_catalog()
        assert any(n.kind == "dataset" and n.label == "FD_Base" for n in cat.children)
        assert any(n.kind == "table" and n.layer_name == "AttrOnly" for n in cat.children)

        pinfo = meng.get_layer_info("Parcels")
        assert pinfo.dataset_name == "FD_Base"
        assert pinfo.geometry_kind == GeometryKind.POLYGON
        assert pinfo.has_z is True
        assert pinfo.feature_count == 3
        assert pinfo.crs is not None and pinfo.crs.epsg == 4526
        by_name = {f.name: f for f in pinfo.fields}
        assert by_name["DLBM"].alias == "地类编码"
        assert by_name["DLBM"].domain_name == "DM_DL"
        assert "DM_DL" in pinfo.domains and pinfo.domains["DM_DL"].coded_values["0101"] == "水田"

        tinfo = meng.get_layer_info("AttrOnly")
        assert tinfo.geometry_kind == GeometryKind.NONE
        assert tinfo.feature_count == 2

    # 若本机装有 ArcGIS 10.x，进一步用真实 arcpy 验收回退引擎产出的 MDB
    arc_info = detect_arcgis10_python()
    if arc_info is not None:
        verify_code = (
            "import json, os, sys, arcpy\n"
            "mdb = sys.argv[1]\n"
            "fc = os.path.join(mdb, 'FD_Base', 'Parcels')\n"
            "desc = arcpy.Describe(fc)\n"
            "cnt = int(arcpy.GetCount_management(fc).getOutput(0))\n"
            "tbl_cnt = int(arcpy.GetCount_management(os.path.join(mdb, 'AttrOnly')).getOutput(0))\n"
            "print(json.dumps({'shapeType': desc.shapeType, 'hasZ': desc.hasZ, 'cnt': cnt, 'tbl_cnt': tbl_cnt}))\n"
        )
        proc = subprocess.run(
            [str(arc_info.python_exe), "-c", verify_code, str(out_mdb)],
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert proc.returncode == 0, f"ArcGIS 10.x 校验回退 MDB 失败: {proc.stderr}"
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        assert payload["shapeType"] == "Polygon"
        assert payload["cnt"] == 3
        assert payload["tbl_cnt"] == 2


def test_arcpy_mdb_writer_roundtrip_when_arcgis10_present(sample_gdb: Path, tmp_path: Path):
    """若本机存在 ArcGIS 10.x，验证 arcpy 主引擎生成 MDB 并被 MdbEngine 完整读回。"""
    arc_info = detect_arcgis10_python()
    if arc_info is None:
        pytest.skip("本机未安装 ArcGIS Desktop 10.x，跳过 arcpy 主引擎测试")
    if not is_access_driver_ready():
        pytest.skip("本机未安装 64 位 Access ODBC 驱动")

    out_mdb = tmp_path / "arcpy_out.mdb"
    with OgrEngine(str(sample_gdb), "g1") as eng:
        sources = _collect_sources_from_engine(eng, ["Parcels", "AttrOnly"])

    result = write_layers_to_mdb(sources, out_mdb, mode="arcpy", overwrite=False)
    assert result.engine_used == "arcpy"
    assert result.layers_written == 2
    assert result.total_features == 5
    assert out_mdb.exists()

    with MdbEngine(str(out_mdb), "m2") as meng:
        pinfo = meng.get_layer_info("Parcels")
        assert pinfo.dataset_name == "FD_Base"
        assert pinfo.feature_count == 3
        assert pinfo.has_z is True
        by_name = {f.name: f for f in pinfo.fields}
        assert by_name["DLBM"].alias == "地类编码"
        tinfo = meng.get_layer_info("AttrOnly")
        assert tinfo.feature_count == 2
