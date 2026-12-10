"""坐标系目录、离线检索、自定义高斯投影、分带推荐及最近使用持久化测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from arclite.core.crs_catalog import (
    build_crs_info_from_epsg,
    build_custom_gauss_kruger_crs,
    get_common_presets,
    load_crs_from_prj,
    parse_crs_from_wkt,
    recommend_cgcs2000_zones,
    search_epsg_database,
)
from arclite.core.errors import ValidationError
from arclite.utils.settings import AppSettings


def test_common_presets_and_epsg_search():
    presets = get_common_presets()
    epsgs = {p.epsg for p in presets}
    assert {4490, 4326, 3857, 4526, 4547}.issubset(epsgs)

    hits_exact = search_epsg_database("4526")
    assert hits_exact and hits_exact[0]["epsg"] == 4526

    hits_kw = search_epsg_database("CGCS2000 3-degree")
    assert len(hits_kw) > 5
    assert any(h["epsg"] == 4526 for h in hits_kw)


def test_wkt_and_prj_parsing(tmp_path: Path):
    crs_4526 = build_crs_info_from_epsg(4526)
    parsed = parse_crs_from_wkt(crs_4526.wkt)
    assert parsed.epsg == 4526
    assert parsed.is_projected is True

    prj = tmp_path / "test.prj"
    prj.write_text(crs_4526.wkt, encoding="utf-8")
    loaded = load_crs_from_prj(prj)
    assert loaded.epsg == 4526

    with pytest.raises(ValidationError):
        parse_crs_from_wkt("NOT_A_VALID_WKT")


def test_custom_gauss_kruger_and_zone_recommendations():
    gk = build_custom_gauss_kruger_crs("CGCS2000", 114.5, false_easting=500000.0)
    assert gk.is_projected is True
    assert "114.5" in gk.name
    assert "Central_Meridian" in gk.wkt or "114.5" in gk.wkt

    with pytest.raises(ValidationError):
        build_custom_gauss_kruger_crs("CGCS2000", 200.0)

    # 武汉附近 114.3°E -> 3度带第 38 带 (EPSG:4526 / 4547)
    crs_4490 = build_crs_info_from_epsg(4490)
    recs, hint = recommend_cgcs2000_zones((114.2, 30.4, 114.4, 30.6), crs_4490)
    assert hint is None
    assert [r.crs.epsg for r in recs] == [4526, 4547]

    # 缺失 CRS 但坐标在中国经纬度范围时给出启发式提示与分带推荐
    recs_no_crs, hint_no_crs = recommend_cgcs2000_zones((114.2, 30.4, 114.4, 30.6), None)
    assert hint_no_crs is not None
    assert [r.crs.epsg for r in recs_no_crs] == [4526, 4547]


def test_recent_crs_persistence_and_dedup(tmp_path: Path):
    cfg_path = tmp_path / "settings.json"
    s = AppSettings()
    s.add_recent_crs("CGCS2000", 4490, "WKT_4490")
    s.add_recent_crs("WGS 84", 4326, "WKT_4326")
    s.add_recent_crs("CGCS2000 更新", 4490, "WKT_4490_NEW")
    s.save(cfg_path)

    loaded = AppSettings.load(cfg_path)
    assert len(loaded.recent_crs) == 2
    assert loaded.recent_crs[0]["epsg"] == 4490
    assert loaded.recent_crs[1]["epsg"] == 4326
