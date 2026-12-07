"""Tests for lossless Z/M MDB->GDB/GPKG upgrader and 4-format data exporter."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from osgeo import ogr, osr

from arclite.core.data_exporter import ExportScope, MissingCrsPolicy, export_layer_data
from arclite.core.engine_base import BaseGeoEngine
from arclite.core.engine_ogr import OgrEngine
from arclite.core.errors import ValidationError
from arclite.core.esri_shape_decoder import decode_esri_shape
from arclite.core.mdb_upgrader import upgrade_engine_to_target
from arclite.core.models import (
    CatalogNode,
    DomainSpec,
    DomainType,
    EngineCapabilities,
    FieldSpec,
    GeometryKind,
    LayerInfo,
    LogicalFieldType,
)


class _MockMdbSource(BaseGeoEngine):
    def __init__(self):
        super().__init__("mock.mdb", "mock")
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(4526)
        from arclite.core.models import CrsInfo
        self.crs = CrsInfo("CGCS2000", 4526, srs.ExportToWkt(), True, "metre")
        self.caps = EngineCapabilities(
            True, True, True, True, True, False, True, True, False, False, True, False, "Access SQL"
        )
        self.dom = DomainSpec("DM_DL", DomainType.CODED, LogicalFieldType.TEXT, coded_values={"0101": "水田"})
        self.pt_info = LayerInfo(
            "mock", "PointsZM", "控制点", "FD_Base", GeometryKind.POINT, True, True, 1, "OBJECTID", "Shape",
            None, self.crs,
            [
                FieldSpec("OBJECTID", LogicalFieldType.LONG, is_system=True, nullable=False),
                FieldSpec("DLBM", LogicalFieldType.TEXT, alias="地类编码", width=20, domain_name="DM_DL"),
                FieldSpec("RQ", LogicalFieldType.DATETIME, alias="日期"),
            ],
            {"DM_DL": self.dom},
            self.caps,
        )
        self.curve_info = LayerInfo(
            "mock", "CurveLine", "弧线", "FD_Base", GeometryKind.LINESTRING, False, False, 1, "OBJECTID", "Shape",
            None, self.crs,
            [FieldSpec("OBJECTID", LogicalFieldType.LONG, is_system=True, nullable=False)],
            {},
            self.caps,
        )

    def open(self): pass
    def close(self): pass
    def get_catalog(self): return CatalogNode("mock", "mock.mdb", "datasource")
    def get_layer_info(self, layer_name):
        return self.pt_info if layer_name == "PointsZM" else self.curve_info
    def query_fids(self, layer_name, where_sql=None): return [1]
    def fetch_page(self, layer_name, fids): raise NotImplementedError
    def iter_geometries(self, layer_name, where_sql=None, token=None, batch_size=2000): yield []
    def get_feature_detail(self, layer_name, fid): raise NotImplementedError
    def commit_edits(self, layer_name, batch): raise NotImplementedError
    def add_fields(self, layer_name, fields): raise NotImplementedError
    def delete_fields(self, layer_name, field_names): raise NotImplementedError
    def alter_field(self, layer_name, old_name, new_spec): raise NotImplementedError

    def iter_features(self, layer_name, where_sql=None, fids=None, include_geom=True, token=None, batch_size=2000):
        if layer_name == "PointsZM":
            import datetime
            pt_zm = struct.pack("<Idddd", 11, 38500010.0, 3400020.0, 520.5, 12.25)
            dec = decode_esri_shape(pt_zm)
            yield [(1, [1, "0101", datetime.datetime(2026, 12, 7, 15, 30, 0)], dec.wkb, dec.had_linearized_curves)]
        else:
            flags = 0x20000000
            blob = bytearray(struct.pack("<I4d2I", 50 | flags, 0.0, 0.0, 10.0, 5.0, 1, 2))
            blob += struct.pack("<I", 0)
            blob += struct.pack("<4d", 0.0, 0.0, 10.0, 0.0)
            blob += struct.pack("<III2d", 1, 1, 0, 5.0, 5.0)
            dec = decode_esri_shape(bytes(blob))
            yield [(1, [1], dec.wkb, dec.had_linearized_curves)]


def test_mdb_to_gdb_upgrade_preserves_zm_dataset_alias_domain_and_reports_curves(tmp_path: Path):
    src = _MockMdbSource()
    out_gdb = tmp_path / "upgraded.gdb"
    report = upgrade_engine_to_target(src, ["PointsZM", "CurveLine"], out_gdb, target_format="gdb")
    assert report.layers_migrated == 2
    assert report.linearized_curve_counts.get("CurveLine") == 1

    with OgrEngine(str(out_gdb), "out") as eng:
        info = eng.get_layer_info("PointsZM")
        assert info.dataset_name == "FD_Base"
        assert info.has_z and info.has_m
        by_name = {f.name: f for f in info.fields}
        assert by_name["DLBM"].alias == "地类编码"
        assert "DM_DL" in info.domains and info.domains["DM_DL"].coded_values["0101"] == "水田"
        batches = list(eng.iter_features("PointsZM"))
        _, _, wkb, _ = batches[0][0]
        g = ogr.CreateGeometryFromWkb(wkb)
        assert g.GetZ() == 520.5 and g.GetM() == 12.25


def test_export_xlsx_csv_utf8sig_geojson_reproject_and_missing_crs_guard(sample_gdb: Path, tmp_path: Path):
    with OgrEngine(str(sample_gdb), "ds1") as eng:
        csv_path = tmp_path / "out.csv"
        cnt = export_layer_data(eng, "Parcels", csv_path, "csv", ExportScope.ALL)
        assert cnt == 3
        assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")

        xlsx_path = tmp_path / "out.xlsx"
        export_layer_data(eng, "Parcels", xlsx_path, "xlsx", ExportScope.FILTERED, where_sql="DLBM = '0101'", include_geom_summary=True)
        assert xlsx_path.exists()

        gj_path = tmp_path / "out.geojson"
        export_layer_data(eng, "Parcels", gj_path, "geojson", ExportScope.ALL)
        gj_data = json.loads(gj_path.read_text(encoding="utf-8"))
        geom_obj = gj_data["features"][0]["geometry"]
        coords = geom_obj["coordinates"]
        while isinstance(coords[0], list):
            coords = coords[0]
        lon, lat = coords[:2]
        assert 70.0 < lon < 140.0 and 15.0 < lat < 55.0

        gpkg_out = tmp_path / "out_zm.gpkg"
        export_layer_data(eng, "Parcels", gpkg_out, "gpkg", ExportScope.ALL)
        with OgrEngine(str(gpkg_out), "gpkg_chk") as geng:
            assert geng.get_layer_info("Parcels").has_z is True

        # Standalone table has no CRS -> MissingCrsPolicy.FAIL blocks GeoJSON export
        with pytest.raises(ValidationError):
            export_layer_data(eng, "AttrOnly", tmp_path / "no_crs.geojson", "geojson", ExportScope.ALL, missing_crs_policy=MissingCrsPolicy.FAIL)
        # EXPORT_AS_IS succeeds
        export_layer_data(eng, "AttrOnly", tmp_path / "as_is.geojson", "geojson", ExportScope.ALL, missing_crs_policy=MissingCrsPolicy.EXPORT_AS_IS)
        assert (tmp_path / "as_is.geojson").exists()
