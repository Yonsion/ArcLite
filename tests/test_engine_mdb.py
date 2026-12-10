"""Tests for dual-generation MDB metadata, auto-backup, SQL guard, and MdbEngine."""

from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from arclite.core.engine_mdb import MdbEngine, validate_mdb_where_clause
from arclite.core.errors import EngineError, ValidationError
from arclite.core.mdb_metadata import MdbGeneration, parse_mdb_metadata
from arclite.core.models import DomainType, EditBatch, FieldSpec, GeometryKind, LogicalFieldType
from arclite.utils.backup import BackupManager


class FakeCursor:
    def __init__(self, conn: FakeOdbcConnection) -> None:
        self.conn = conn
        self._rows: list[tuple] = []
        self.description = None

    def tables(self, tableType: str = "TABLE"):
        return [SimpleNamespace(table_name=t) for t in self.conn.tables.keys()]

    def columns(self, table: str):
        return [
            SimpleNamespace(column_name=c[0], type_name=c[1], column_size=c[2], nullable=c[3])
            for c in self.conn.columns.get(table, [])
        ]

    def statistics(self, table: str):
        return [SimpleNamespace(index_name=idx, column_name=col) for idx, col in self.conn.indexes.get(table, [])]

    def execute(self, sql: str, params=()):
        self.conn.executed_sql.append((sql, tuple(params) if params else ()))
        if self.conn.fail_on_sql_substr and self.conn.fail_on_sql_substr in sql and self.conn.fail_after_count <= 0:
            raise RuntimeError("Simulated ODBC SQL error")
        if self.conn.fail_on_sql_substr and self.conn.fail_on_sql_substr in sql:
            self.conn.fail_after_count -= 1
        upper = sql.strip().upper()
        for tbl, rows in self.conn.tables.items():
            if f"FROM [{tbl.upper()}]" in upper or f"FROM {tbl.upper()}" in upper:
                if "SELECT COUNT(*)" in upper:
                    self._rows = [(len(rows),)]
                elif "SELECT OBJECTID FROM" in upper or f"SELECT [{self.conn.oid_col.upper()}]" in upper and ", " not in upper.split("FROM")[0]:
                    self._rows = [(r[0],) for r in rows]
                else:
                    col_names = [c[0] for c in self.conn.columns.get(tbl, [])]
                    select_part = sql[: upper.find(" FROM ")].replace("SELECT ", "", 1)
                    if col_names and "[" in select_part:
                        wanted = [s.strip().strip("[]") for s in select_part.split(",")]
                        idx_map = {n.upper(): i for i, n in enumerate(col_names)}
                        self._rows = [tuple(r[idx_map[w.upper()]] for w in wanted) for r in rows]
                    else:
                        self._rows = list(rows)
                return self
        self._rows = []
        return self

    def fetchall(self):
        return list(self._rows)

    def fetchmany(self, size: int):
        chunk = self._rows[:size]
        self._rows = self._rows[size:]
        return chunk

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeOdbcConnection:
    def __init__(self, tables: dict, columns: dict | None = None, indexes: dict | None = None) -> None:
        self.tables = tables
        self.columns = columns or {}
        self.indexes = indexes or {}
        self.oid_col = "OBJECTID"
        self.executed_sql: list[tuple[str, tuple]] = []
        self.committed = 0
        self.rolled_back = 0
        self.closed = False
        self.fail_on_sql_substr: str | None = None
        self.fail_after_count = 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.committed += 1

    def rollback(self):
        self.rolled_back += 1

    def close(self):
        self.closed = True


def _make_10x_conn() -> FakeOdbcConnection:
    ds_xml = "<DEFeatureDataset><Name>基本要素集</Name></DEFeatureDataset>"
    fc_xml = """
    <DEFeatureClass>
      <Name>宗地</Name>
      <AliasName>宗地图斑</AliasName>
      <OIDFieldName>OBJECTID</OIDFieldName>
      <ShapeFieldName>Shape</ShapeFieldName>
      <GPFieldInfoExs>
        <GPFieldInfoEx><Name>DLBM</Name><AliasName>地类编码</AliasName><DomainName>DM_DL</DomainName><IsNullable>true</IsNullable></GPFieldInfoEx>
        <GPFieldInfoEx><Name>BZ</Name><AliasName>备注</AliasName><IsNullable>true</IsNullable></GPFieldInfoEx>
      </GPFieldInfoExs>
    </DEFeatureClass>
    """
    dom_xml = """
    <GPCodedValueDomain2>
      <DomainName>DM_DL</DomainName>
      <FieldType>esriFieldTypeString</FieldType>
      <CodedValues>
        <CodedValue><Code>0101</Code><Name>水田</Name></CodedValue>
      </CodedValues>
    </GPCodedValueDomain2>
    """
    pt_blob = struct.pack("<Idd", 1, 38500000.0, 3400000.0)
    tables = {
        "GDB_Items": [
            ("{DS-1}", "基本要素集", ds_xml),
            ("{FC-1}", "宗地", fc_xml),
            ("{DM-1}", "DM_DL", dom_xml),
        ],
        "GDB_ItemRelationships": [("{DS-1}", "{FC-1}")],
        "GDB_GeomColumns": [
            ("GDB_Items", "Shape", 1, 1, 0.0, 0.0, 1.0, 1.0),
            ("宗地", "Shape", 1, 1, 38500000.0, 3400000.0, 38500100.0, 34000100.0),
        ],
        "GDB_SpatialRefs": [(1, 'GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137.0,298.257223563]],PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]]')],
        "宗地": [
            (1, pt_blob, "0101", "正常"),
            (2, pt_blob, "0101", "待核"),
        ],
    }
    columns = {
        "宗地": [
            ("OBJECTID", "COUNTER", 4, 0),
            ("Shape", "LONGBINARY", 0, 1),
            ("DLBM", "VARCHAR", 20, 1),
            ("BZ", "VARCHAR", 100, 1),
        ]
    }
    indexes = {"宗地": [("IDX_BZ", "BZ")]}
    return FakeOdbcConnection(tables, columns, indexes)


def test_parse_arcgis_10x_gdb_items_xml_with_chinese_names_and_domains():
    conn = _make_10x_conn()
    meta = parse_mdb_metadata(conn)
    assert meta.generation == MdbGeneration.ARCGIS_10X
    assert "GDB_Items" not in meta.tables
    assert "基本要素集" in meta.datasets and "宗地" in meta.datasets["基本要素集"]
    tmeta = meta.tables["宗地"]
    assert tmeta.alias == "宗地图斑"
    assert tmeta.field_aliases["DLBM"] == "地类编码"
    assert tmeta.field_domains["DLBM"] == "DM_DL"
    assert "DM_DL" in meta.domains and meta.domains["DM_DL"].domain_type == DomainType.CODED
    assert meta.domains["DM_DL"].coded_values["0101"] == "水田"


def test_parse_arcgis_9x_and_plain_access_fallback():
    conn_9x = FakeOdbcConnection(
        tables={
            "GDB_FeatureDataset": [(10, "FD9", 1)],
            "GDB_ObjectClasses": [(1, "Roads", 10, "道路")],
            "GDB_GeomColumns": [("Roads", "Shape", 3, 1, 0.0, 0.0, 10.0, 10.0)],
            "GDB_SpatialRefs": [(1, "")],
            "GDB_FieldInfo": [("Roads", "MC", "名称")],
            "Roads": [],
        }
    )
    meta_9x = parse_mdb_metadata(conn_9x)
    assert meta_9x.generation == MdbGeneration.ARCGIS_9X
    assert "FD9" in meta_9x.datasets and meta_9x.tables["Roads"].field_aliases["MC"] == "名称"

    conn_plain = FakeOdbcConnection(tables={"MSysObjects": [], "Users": [(1, "Alice")]})
    meta_plain = parse_mdb_metadata(conn_plain)
    assert meta_plain.generation == MdbGeneration.PLAIN_ACCESS
    assert "Users" in meta_plain.tables and "MSysObjects" not in meta_plain.tables


def test_backup_manager_never_overwrites_existing_bak(tmp_path: Path):
    mdb = tmp_path / "data.mdb"
    mdb.write_bytes(b"v2")
    existing = tmp_path / "data.mdb.bak"
    existing.write_bytes(b"v1")
    bm = BackupManager()
    bak = bm.ensure_first_write_backup(mdb)
    assert bak != existing and bak.exists() and existing.read_bytes() == b"v1"
    assert bm.ensure_first_write_backup(mdb) == bak


def test_mdb_sql_guard_blocks_injection_and_allows_valid_where():
    assert validate_mdb_where_clause("DLBM = '0101' AND MJ > 100") == "DLBM = '0101' AND MJ > 100"
    for bad in ("1=1; DROP TABLE Parcels", "1=1 UNION DELETE FROM X", "ALTER TABLE X ADD Y", "1=1 -- comment"):
        with pytest.raises(ValidationError):
            validate_mdb_where_clause(bad)


def test_mdb_drop_column_drops_indexes_first_and_backs_up(tmp_path: Path):
    mdb = tmp_path / "test10.mdb"
    mdb.write_bytes(b"dummy")
    conn = _make_10x_conn()
    with MdbEngine(str(mdb), "ds_mdb", connection_factory=lambda _: conn) as eng:
        info = eng.get_layer_info("宗地")
        assert info.geometry_kind == GeometryKind.POINT
        eng.delete_fields("宗地", ["BZ"])
        with pytest.raises(ValidationError):
            eng.delete_fields("宗地", ["OBJECTID"])

    sql_list = [s for s, _ in conn.executed_sql]
    drop_idx_pos = next(i for i, s in enumerate(sql_list) if "DROP INDEX [IDX_BZ]" in s)
    drop_col_pos = next(i for i, s in enumerate(sql_list) if "DROP COLUMN [BZ]" in s)
    assert drop_idx_pos < drop_col_pos
    assert not any("GDB_Items" in s and ("UPDATE" in s or "DELETE" in s) for s in sql_list)
    assert (tmp_path / "test10.mdb.bak").exists()


def test_mdb_commit_edits_rolls_back_on_sql_error(tmp_path: Path):
    mdb = tmp_path / "edit.mdb"
    mdb.write_bytes(b"dummy")
    conn = _make_10x_conn()
    conn.fail_on_sql_substr = "UPDATE [宗地]"
    conn.fail_after_count = 1
    with MdbEngine(str(mdb), "ds_mdb", connection_factory=lambda _: conn) as eng:
        with pytest.raises(EngineError):
            eng.commit_edits("宗地", EditBatch(updates={1: {"BZ": "A"}, 2: {"BZ": "B"}}))
    assert conn.rolled_back == 1 and conn.committed == 0


def test_mdb_iter_features_chunks_in_clause_under_500_and_no_xml_alias_leak(tmp_path: Path):
    mdb = tmp_path / "chunk.mdb"
    mdb.write_bytes(b"dummy")
    conn = _make_10x_conn()
    # Replace AliasName on DEFeatureClass with empty tag so only GPFieldInfoEx has AliasName
    fc_xml_empty_alias = """
    <DEFeatureClass>
      <Name>宗地</Name>
      <AliasName></AliasName>
      <OIDFieldName>OBJECTID</OIDFieldName>
      <ShapeFieldName>Shape</ShapeFieldName>
      <GPFieldInfoExs>
        <GPFieldInfoEx><Name>DLBM</Name><AliasName>地类编码</AliasName></GPFieldInfoEx>
      </GPFieldInfoExs>
    </DEFeatureClass>
    """
    conn.tables["GDB_Items"][1] = ("{FC-1}", "宗地", fc_xml_empty_alias)
    with MdbEngine(str(mdb), "ds_mdb", connection_factory=lambda _: conn) as eng:
        info = eng.get_layer_info("宗地")
        assert info.alias == "宗地"  # Must NOT leak field alias "地类编码"
        conn.executed_sql.clear()
        list(eng.iter_features("宗地", fids=list(range(1, 1201)), include_geom=False, batch_size=2000))
        in_queries = [params for sql, params in conn.executed_sql if " IN (" in sql]
        assert len(in_queries) >= 3 and all(len(p) <= 500 for p in in_queries)


def test_mdb_crs_parses_esri_wkt_under_osr_exceptions(tmp_path: Path):
    """验证在开启 GDAL/OSR 异常模式时，不含 AUTHORITY 的 Esri WKT 仍能正确解析坐标系与 EPSG。

    用法：
        模拟 ArcLite 运行时全局开启异常模式，读取仅在 GDB_SpatialRefs 中存在
        CGCS2000 3 度带 Esri WKT 的 MDB 图层，确认不会因 AutoIdentifyEPSG 抛异常而丢失坐标系。

    参数：
        tmp_path (Path): pytest 提供的临时目录路径。

    返回：
        None
    """
    from osgeo import gdal, osr

    # 模拟 GDAL 3.8+ / 3.13 在调用 gdal.UseExceptions() 后 OSR 同步抛出异常的运行行为
    gdal.UseExceptions()
    osr.UseExceptions()

    cgcs2000_esri_wkt = (
        'PROJCS["CGCS2000_3_Degree_GK_Zone_37",'
        'GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",'
        'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],'
        'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],'
        'PROJECTION["Gauss_Kruger"],'
        'PARAMETER["False_Easting",37500000.0],'
        'PARAMETER["False_Northing",0.0],'
        'PARAMETER["Central_Meridian",111.0],'
        'PARAMETER["Scale_Factor",1.0],'
        'PARAMETER["Latitude_Of_Origin",0.0],'
        'UNIT["Meter",1.0]]'
    )
    mdb = tmp_path / "cgcs2000.mdb"
    mdb.write_bytes(b"dummy")
    conn = _make_10x_conn()
    conn.tables["GDB_SpatialRefs"] = [(1, cgcs2000_esri_wkt)]

    with MdbEngine(str(mdb), "ds_mdb", connection_factory=lambda _: conn) as eng:
        info = eng.get_layer_info("宗地")
        assert info.crs is not None
        assert "CGCS2000" in info.crs.name
        assert info.crs.is_projected is True
        assert info.crs.epsg == 4525
        assert info.crs.wkt


def test_mdb_crs_parses_10x_xml_spatial_reference_and_local_crs(tmp_path: Path):
    """验证 ArcGIS 10.x GDB_Items XML 空间参考提取以及无 EPSG 地方独立坐标系的容错保留。

    用法：
        测试两条路径：
        1. GDB_SpatialRefs 缺失时，从 GDB_Items 的 <SpatialReference> XML 读取 WKT 与 WKID；
        2. 无法匹配任何 EPSG 码的地方独立坐标系，仍保留完整名称、投影标识与 WKT，不返回 None。

    参数：
        tmp_path (Path): pytest 提供的临时目录路径。

    返回：
        None
    """
    from osgeo import gdal, osr

    gdal.UseExceptions()
    osr.UseExceptions()

    xml_wkt = (
        'PROJCS["CGCS2000_3_Degree_GK_Zone_37",'
        'GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",'
        'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],'
        'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],'
        'PROJECTION["Gauss_Kruger"],'
        'PARAMETER["False_Easting",37500000.0],'
        'PARAMETER["False_Northing",0.0],'
        'PARAMETER["Central_Meridian",111.0],'
        'PARAMETER["Scale_Factor",1.0],'
        'PARAMETER["Latitude_Of_Origin",0.0],'
        'UNIT["Meter",1.0],AUTHORITY["EPSG",4525]]'
    )
    fc_xml_with_sr = f"""
    <DEFeatureClassInfo>
      <Name>宗地</Name>
      <AliasName>宗地图斑</AliasName>
      <OIDFieldName>OBJECTID</OIDFieldName>
      <ShapeFieldName>Shape</ShapeFieldName>
      <SpatialReference>
        <WKT>{xml_wkt}</WKT>
        <WKID>4525</WKID>
        <LatestWKID>4525</LatestWKID>
      </SpatialReference>
    </DEFeatureClassInfo>
    """
    mdb = tmp_path / "xml_sr.mdb"
    mdb.write_bytes(b"dummy")
    conn = _make_10x_conn()
    conn.tables["GDB_Items"][1] = ("{FC-1}", "宗地", fc_xml_with_sr)
    # 清空 GDB_SpatialRefs，验证直接从 GDB_Items XML 提取空间参考
    conn.tables["GDB_SpatialRefs"] = []

    with MdbEngine(str(mdb), "ds_mdb", connection_factory=lambda _: conn) as eng:
        info = eng.get_layer_info("宗地")
        assert info.crs is not None
        assert info.crs.epsg == 4525
        assert "CGCS2000" in info.crs.name

    # 测试无 EPSG 对应的地方独立坐标系（中央经线 109.5321，非标准分带）
    local_wkt = (
        'PROJCS["Local_Custom_TM_109_5321",'
        'GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",'
        'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],'
        'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],'
        'PROJECTION["Gauss_Kruger"],'
        'PARAMETER["False_Easting",500000.0],'
        'PARAMETER["False_Northing",0.0],'
        'PARAMETER["Central_Meridian",109.5321],'
        'PARAMETER["Scale_Factor",1.0],'
        'PARAMETER["Latitude_Of_Origin",0.0],'
        'UNIT["Meter",1.0]]'
    )
    conn_local = _make_10x_conn()
    conn_local.tables["GDB_SpatialRefs"] = [(1, local_wkt)]
    with MdbEngine(str(mdb), "ds_mdb_local", connection_factory=lambda _: conn_local) as eng:
        info_local = eng.get_layer_info("宗地")
        assert info_local.crs is not None
        assert info_local.crs.name == "Local_Custom_TM_109_5321"
        assert info_local.crs.epsg is None
        assert info_local.crs.is_projected is True


