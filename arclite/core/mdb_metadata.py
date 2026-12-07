"""Dual-generation Esri Personal Geodatabase (.mdb) metadata parser (10.x XML & 9.x tables)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from arclite.core.models import DomainSpec, DomainType, GeometryKind, LogicalFieldType
from arclite.core.validator import is_system_table


class MdbGeneration(str, Enum):
    ARCGIS_10X = "arcgis_10x"
    ARCGIS_9X = "arcgis_9x"
    PLAIN_ACCESS = "plain_access"


@dataclass
class MdbTableMeta:
    name: str
    alias: str = ""
    dataset_name: str | None = None
    oid_column: str = "OBJECTID"
    geom_column: str | None = None
    geometry_kind: GeometryKind = GeometryKind.NONE
    has_z: bool = False
    has_m: bool = False
    extent: tuple[float, float, float, float] | None = None
    sr_id: int | None = None
    sr_wkt: str = ""
    field_aliases: dict[str, str] = field(default_factory=dict)
    field_domains: dict[str, str] = field(default_factory=dict)
    field_nullable: dict[str, bool] = field(default_factory=dict)


@dataclass
class MdbMetadata:
    generation: MdbGeneration
    datasets: dict[str, list[str]] = field(default_factory=dict)
    tables: dict[str, MdbTableMeta] = field(default_factory=dict)
    domains: dict[str, DomainSpec] = field(default_factory=dict)


def _esri_shape_type_to_kind(shape_type: int | None) -> GeometryKind:
    if shape_type is None:
        return GeometryKind.NONE
    mapping = {
        1: GeometryKind.POINT,
        2: GeometryKind.MULTIPOINT,
        3: GeometryKind.LINESTRING,
        4: GeometryKind.POLYGON,
        5: GeometryKind.POLYGON,
        8: GeometryKind.MULTIPOINT,
    }
    return mapping.get(int(shape_type), GeometryKind.UNKNOWN)


def _esri_field_type_to_logical(raw: str | None) -> LogicalFieldType:
    key = (raw or "").upper()
    if "SMALLINTEGER" in key:
        return LogicalFieldType.SHORT
    if "INTEGER" in key:
        return LogicalFieldType.LONG
    if "SINGLE" in key:
        return LogicalFieldType.FLOAT
    if "DOUBLE" in key:
        return LogicalFieldType.DOUBLE
    if "DATE" in key:
        return LogicalFieldType.DATETIME
    if "GUID" in key or "GLOBALID" in key:
        return LogicalFieldType.GUID
    if "BLOB" in key or "RASTER" in key:
        return LogicalFieldType.BLOB
    return LogicalFieldType.TEXT


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find_text(elem: ET.Element, tag_name: str) -> str | None:
    for child in elem.iter():
        if _strip_ns(child.tag) == tag_name and child.text:
            return child.text.strip()
    return None


def _find_direct_text(elem: ET.Element, tag_name: str) -> str | None:
    for child in elem:
        if _strip_ns(child.tag) == tag_name and child.text:
            return child.text.strip()
    return None


def _parse_domain_xml(root: ET.Element) -> DomainSpec | None:
    tag = _strip_ns(root.tag)
    dname = _find_text(root, "DomainName")
    if not dname:
        return None
    ftype = _esri_field_type_to_logical(_find_text(root, "FieldType"))
    if "CodedValueDomain" in tag:
        coded: dict[Any, str] = {}
        for cv in root.iter():
            if _strip_ns(cv.tag) == "CodedValue":
                c = _find_text(cv, "Code")
                n = _find_text(cv, "Name")
                if c is not None:
                    coded[c] = n or str(c)
        return DomainSpec(dname, DomainType.CODED, ftype, coded_values=coded)
    if "RangeDomain" in tag:
        min_s = _find_text(root, "MinValue")
        max_s = _find_text(root, "MaxValue")
        return DomainSpec(
            dname,
            DomainType.RANGE,
            ftype,
            min_value=float(min_s) if min_s is not None else None,
            max_value=float(max_s) if max_s is not None else None,
        )
    return None


def _load_spatial_refs(conn: Any, table_set_upper: dict[str, str]) -> dict[int, str]:
    sr_map: dict[int, str] = {}
    if "GDB_SPATIALREFS" not in table_set_upper:
        return sr_map
    tname = table_set_upper["GDB_SPATIALREFS"]
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT SRID, SRTEXT FROM [{tname}]")
        for row in cur.fetchall():
            if row[0] is not None:
                sr_map[int(row[0])] = str(row[1] or "")
    except Exception:
        pass
    return sr_map


def _apply_geom_columns(conn: Any, table_set_upper: dict[str, str], meta: MdbMetadata, sr_map: dict[int, str]) -> None:
    if "GDB_GEOMCOLUMNS" not in table_set_upper:
        return
    tname = table_set_upper["GDB_GEOMCOLUMNS"]
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT TableName, FieldName, ShapeType, SRID, ExtentLeft, ExtentBottom, ExtentRight, ExtentTop FROM [{tname}]")
        for row in cur.fetchall():
            tbl = str(row[0])
            if is_system_table(tbl):
                continue
            if tbl not in meta.tables:
                meta.tables[tbl] = MdbTableMeta(name=tbl, alias=tbl)
            tm = meta.tables[tbl]
            tm.geom_column = str(row[1]) if row[1] else "Shape"
            tm.geometry_kind = _esri_shape_type_to_kind(row[2])
            if row[3] is not None:
                tm.sr_id = int(row[3])
                tm.sr_wkt = sr_map.get(tm.sr_id, "")
            if all(v is not None for v in row[4:8]):
                tm.extent = (float(row[4]), float(row[5]), float(row[6]), float(row[7]))
    except Exception:
        pass


def parse_mdb_metadata(conn: Any) -> MdbMetadata:
    """Inspect an Access/MDB DB-API connection and parse 10.x, 9.x, or plain Access metadata."""
    cur = conn.cursor()
    all_tables = [str(r.table_name) for r in cur.tables(tableType="TABLE")]
    table_set_upper = {t.upper(): t for t in all_tables}
    user_tables = [t for t in all_tables if not is_system_table(t)]

    sr_map = _load_spatial_refs(conn, table_set_upper)

    # 1. ArcGIS 10.x Personal Geodatabase (GDB_Items + GDB_ItemRelationships)
    if "GDB_ITEMS" in table_set_upper:
        meta = MdbMetadata(generation=MdbGeneration.ARCGIS_10X)
        items_tbl = table_set_upper["GDB_ITEMS"]
        uuid_to_ds: dict[str, str] = {}
        uuid_to_table: dict[str, str] = {}
        cur.execute(f"SELECT UUID, Name, Definition FROM [{items_tbl}]")
        for uuid_val, name_val, def_xml in cur.fetchall():
            uid = str(uuid_val or "")
            nm = str(name_val or "")
            if not def_xml:
                continue
            try:
                root = ET.fromstring(str(def_xml))
            except ET.ParseError:
                continue
            tag = _strip_ns(root.tag)
            if "FeatureDataset" in tag:
                ds_name = _find_direct_text(root, "Name") or nm
                if ds_name:
                    uuid_to_ds[uid] = ds_name
                    meta.datasets.setdefault(ds_name, [])
            elif "FeatureClass" in tag or "Table" in tag:
                tbl_name = _find_direct_text(root, "Name") or nm
                if not tbl_name or is_system_table(tbl_name):
                    continue
                alias = _find_direct_text(root, "AliasName") or tbl_name
                oid_col = _find_direct_text(root, "OIDFieldName") or "OBJECTID"
                geom_col = _find_direct_text(root, "ShapeFieldName")
                tm = MdbTableMeta(name=tbl_name, alias=alias, oid_column=oid_col, geom_column=geom_col)
                has_z_txt = _find_direct_text(root, "HasZ")
                has_m_txt = _find_direct_text(root, "HasM")
                tm.has_z = (has_z_txt or "").lower() == "true"
                tm.has_m = (has_m_txt or "").lower() == "true"
                for fi in root.iter():
                    if _strip_ns(fi.tag) in ("GPFieldInfoEx", "Field"):
                        fn = _find_text(fi, "Name")
                        if not fn:
                            continue
                        fa = _find_text(fi, "AliasName")
                        fd = _find_text(fi, "DomainName")
                        fnull = _find_text(fi, "IsNullable")
                        if fa:
                            tm.field_aliases[fn] = fa
                        if fd:
                            tm.field_domains[fn] = fd
                        if fnull is not None:
                            tm.field_nullable[fn] = fnull.lower() != "false"
                meta.tables[tbl_name] = tm
                uuid_to_table[uid] = tbl_name
            elif "Domain" in tag:
                dom = _parse_domain_xml(root)
                if dom is not None:
                    meta.domains[dom.name] = dom

        if "GDB_ITEMRELATIONSHIPS" in table_set_upper:
            rel_tbl = table_set_upper["GDB_ITEMRELATIONSHIPS"]
            try:
                cur.execute(f"SELECT OriginID, DestID FROM [{rel_tbl}]")
                for orig, dest in cur.fetchall():
                    ds_name = uuid_to_ds.get(str(orig))
                    tbl_name = uuid_to_table.get(str(dest))
                    if ds_name and tbl_name and tbl_name in meta.tables:
                        meta.tables[tbl_name].dataset_name = ds_name
                        if tbl_name not in meta.datasets[ds_name]:
                            meta.datasets[ds_name].append(tbl_name)
            except Exception:
                pass

        for utbl in user_tables:
            if utbl not in meta.tables:
                meta.tables[utbl] = MdbTableMeta(name=utbl, alias=utbl)

        _apply_geom_columns(conn, table_set_upper, meta, sr_map)
        return meta

    # 2. ArcGIS 9.x Personal Geodatabase (GDB_ObjectClasses + GDB_FeatureDataset + GDB_FieldInfo)
    if "GDB_OBJECTCLASSES" in table_set_upper:
        meta = MdbMetadata(generation=MdbGeneration.ARCGIS_9X)
        ds_id_to_name: dict[int, str] = {}
        if "GDB_FEATUREDATASET" in table_set_upper:
            try:
                cur.execute(f"SELECT ID, Name FROM [{table_set_upper['GDB_FEATUREDATASET']}]")
                for row in cur.fetchall():
                    did, dname = row[0], row[1]
                    if did is not None and dname:
                        ds_id_to_name[int(did)] = str(dname)
                        meta.datasets.setdefault(str(dname), [])
            except Exception:
                pass

        try:
            cur.execute(f"SELECT ID, Name, DatasetID, AliasName FROM [{table_set_upper['GDB_OBJECTCLASSES']}]")
            for row in cur.fetchall():
                _, tname, dsid, alias = row[0], row[1], row[2], row[3]
                if not tname or is_system_table(str(tname)):
                    continue
                ds_name = ds_id_to_name.get(int(dsid)) if dsid is not None else None
                meta.tables[str(tname)] = MdbTableMeta(
                    name=str(tname),
                    alias=str(alias or tname),
                    dataset_name=ds_name,
                )
                if ds_name:
                    meta.datasets.setdefault(ds_name, []).append(str(tname))
        except Exception:
            pass

        if "GDB_FIELDINFO" in table_set_upper:
            try:
                cur.execute(f"SELECT ClassName, FieldName, AliasName FROM [{table_set_upper['GDB_FIELDINFO']}]")
                for row in cur.fetchall():
                    cname, fname, falias = row[0], row[1], row[2]
                    if str(cname) in meta.tables and fname and falias:
                        meta.tables[str(cname)].field_aliases[str(fname)] = str(falias)
            except Exception:
                pass

        for utbl in user_tables:
            if utbl not in meta.tables:
                meta.tables[utbl] = MdbTableMeta(name=utbl, alias=utbl)

        _apply_geom_columns(conn, table_set_upper, meta, sr_map)
        return meta

    # 3. Plain Access .mdb fallback
    meta = MdbMetadata(generation=MdbGeneration.PLAIN_ACCESS)
    for utbl in user_tables:
        meta.tables[utbl] = MdbTableMeta(name=utbl, alias=utbl)
    return meta
