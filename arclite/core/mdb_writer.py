"""双引擎 Esri Personal Geodatabase (.mdb) 写入器（ArcGIS 10.x arcpy 主引擎 + pyodbc 回退引擎）。"""

from __future__ import annotations

import datetime
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Literal
from xml.sax.saxutils import escape as xml_escape

import pyodbc
from osgeo import gdal, ogr, osr

from arclite.core.arcgis_locator import detect_arcgis10_python
from arclite.core.engine_base import CancellationToken
from arclite.core.engine_ogr import _set_ogr_field, map_logical_to_ogr
from arclite.core.errors import CancelledError, DriverMissingError, EngineError
from arclite.core.esri_shape_encoder import encode_esri_shape
from arclite.core.mdb_upgrader import _add_domain_to_gdb, _ogr_geom_type
from arclite.core.models import (
    CrsInfo,
    DomainSpec,
    DomainType,
    FieldSpec,
    GeometryKind,
    LayerInfo,
    LogicalFieldType,
)
from arclite.utils.logger import get_logger
from arclite.utils.odbc_checker import ACCESS_DRIVER_NAME, is_access_driver_ready

gdal.UseExceptions()

_LOG = get_logger("arclite.core.mdb_writer")

# ArcGIS 10.x 系统项类型与关系类型固定 GUID
_TYPE_FEATURE_DATASET = "{74737149-DCB5-4257-8904-B9724E32A530}"
_TYPE_FEATURE_CLASS = "{70737809-852C-4A03-9E22-2CECEA5B9BFA}"
_TYPE_TABLE = "{CD06BC3B-789D-4C51-AAFA-A467912B8965}"
_TYPE_CODED_DOMAIN = "{8C368B12-A12E-4C7E-9638-C9C64E69E98F}"
_TYPE_RANGE_DOMAIN = "{C29DA988-8C3E-45F7-8B5C-18E51EE7BEB4}"

_REL_DATASET_IN_FOLDER = "{DC78F1AB-34E4-43AC-BA47-1C4EABD0E7C7}"
_REL_DATASET_IN_FD = "{A1633A59-46BA-4448-8706-D8ABE2B2B02E}"
_REL_DOMAIN_IN_DATASET = "{17E08ADB-2B31-4DCD-8FDD-DF529E88F843}"

_SYSTEM_SKIP_FIELDS = frozenset({"shape", "geom", "geometry", "shape_length", "shape_area"})

# Access .mdb 硬上限为 2 GB，提前在 1.85 GB 处拦截防止库损坏
_MDB_SAFE_SIZE_LIMIT = int(1.85 * 1024 * 1024 * 1024)

# 兼容 Python 2.7（ArcGIS 10.x 32 位）的 arcpy 导入子进程脚本
_ARCPY_IMPORT_SCRIPT = r"""# -*- coding: utf-8 -*-
import io
import json
import os
import sys
import traceback

import arcpy


def main():
    cfg_path = sys.argv[1]
    with io.open(cfg_path, "r", encoding="utf-8") as fp:
        cfg = json.load(fp)

    src_gdb = cfg["src_gdb"]
    out_dir = cfg["out_dir"]
    out_name = cfg["out_name"]
    datasets = cfg.get("datasets", [])
    root_items = cfg.get("root_items", [])
    out_mdb = os.path.join(out_dir, out_name)

    if os.path.exists(out_mdb):
        os.remove(out_mdb)

    arcpy.CreatePersonalGDB_management(out_dir, out_name, "CURRENT")

    # 1. 复制要素数据集（自动带入内部全部要素类、别名、值域、坐标系与 Z/M）
    for ds_name in datasets:
        arcpy.Copy_management(os.path.join(src_gdb, ds_name), os.path.join(out_mdb, ds_name))

    # 2. 复制根目录要素类与纯属性表
    for item_name in root_items:
        arcpy.Copy_management(os.path.join(src_gdb, item_name), os.path.join(out_mdb, item_name))

    sys.stdout.write("ARCPY_MDB_OK\n")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.stderr.write(traceback.format_exc())
        sys.exit(1)
"""


@dataclass
class MdbLayerSource:
    """待写入 `.mdb` 的单个图层或纯属性表数据源描述。

    用途：
        解耦上游数据源（GDB/MDB/SHP/GPKG 或筛选子集）与底层 MDB 写入引擎。
    用法：
        传入 `LayerInfo` 及要素列表/可迭代对象 `(fid, attr_values, wkb_bytes, had_curves)`；
        可选通过 `target_name` 与 `target_dataset` 覆盖输出名称和要素数据集归属。
    """

    layer_info: LayerInfo
    features: Iterable[tuple[int, list[Any], bytes | None, bool]]
    target_name: str | None = None
    target_dataset: str | None = None


@dataclass
class MdbWriteResult:
    """`.mdb` 写入执行结果汇总。

    用途：
        返回实际采用的写入引擎（`arcpy` 或 `pyodbc`）、写入图层/要素/值域计数及告警列表。
    """

    target_path: Path
    engine_used: Literal["arcpy", "pyodbc"]
    layers_written: int = 0
    total_features: int = 0
    domains_written: int = 0
    linearized_curve_counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def find_mdb_template() -> Path:
    """定位随程序内置的空白 ArcGIS 10.x `.mdb` 模板文件路径。

    用途：
        兼容 PyInstaller 单文件/目录冻结环境与源码开发环境。

    返回：
        Path: `assets/template_arcgis10.mdb` 的绝对路径。
    """
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        if hasattr(sys, "_MEIPASS"):
            candidates.append(Path(sys._MEIPASS) / "assets" / "template_arcgis10.mdb")
        candidates.append(Path(sys.executable).parent / "assets" / "template_arcgis10.mdb")
    candidates.append(Path(__file__).resolve().parents[2] / "assets" / "template_arcgis10.mdb")

    for cand in candidates:
        if cand.is_file():
            return cand
    raise EngineError("未找到内置空白 ArcGIS 10.x 模板文件 (assets/template_arcgis10.mdb)。")


def _new_guid() -> str:
    """生成带花括号的大写标准 GUID 字符串。

    返回：
        str: 形如 `{XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX}` 的 GUID 文本。
    """
    return "{" + str(uuid.uuid4()).upper() + "}"


def _normalize_guid(raw: Any) -> str:
    """将数据库读取到的 GUID 统一规整为带花括号的大写格式。

    参数：
        raw (Any): 原始 GUID 值。

    返回：
        str: 规整后的 GUID 文本。
    """
    txt = str(raw or "").strip().strip("{}").upper()
    return "{" + txt + "}"


def _logical_to_esri_field_type(ft: LogicalFieldType) -> str:
    """将逻辑字段类型映射为 ArcGIS 10.x XML `FieldType` 枚举名。

    参数：
        ft (LogicalFieldType): 逻辑字段类型。

    返回：
        str: Esri XML 字段类型名。
    """
    mapping = {
        LogicalFieldType.SHORT: "esriFieldTypeSmallInteger",
        LogicalFieldType.LONG: "esriFieldTypeInteger",
        LogicalFieldType.BIGINT: "esriFieldTypeDouble",
        LogicalFieldType.FLOAT: "esriFieldTypeSingle",
        LogicalFieldType.DOUBLE: "esriFieldTypeDouble",
        LogicalFieldType.TEXT: "esriFieldTypeString",
        LogicalFieldType.DATE: "esriFieldTypeDate",
        LogicalFieldType.DATETIME: "esriFieldTypeDate",
        LogicalFieldType.BLOB: "esriFieldTypeBlob",
        LogicalFieldType.GUID: "esriFieldTypeGUID",
    }
    return mapping.get(ft, "esriFieldTypeString")


def _logical_to_access_sql_type(spec: FieldSpec) -> str:
    """将逻辑字段定义映射为 Access SQL DDL 列类型定义。

    参数：
        spec (FieldSpec): 字段定义对象。

    返回：
        str: Access `CREATE TABLE` 支持的列类型片段。
    """
    ft = spec.field_type
    if ft == LogicalFieldType.SHORT:
        return "SHORT"
    if ft == LogicalFieldType.LONG:
        return "LONG"
    if ft == LogicalFieldType.BIGINT:
        return "DOUBLE"
    if ft == LogicalFieldType.FLOAT:
        return "SINGLE"
    if ft == LogicalFieldType.DOUBLE:
        return "DOUBLE"
    if ft in (LogicalFieldType.DATE, LogicalFieldType.DATETIME):
        return "DATETIME"
    if ft == LogicalFieldType.GUID:
        return "TEXT(38)"
    if ft == LogicalFieldType.BLOB:
        return "LONGBINARY"
    width = spec.width
    if width <= 0 or width > 255:
        return "MEMO"
    return f"TEXT({width})"


def _geom_kind_to_gdb_shape_type(kind: GeometryKind) -> int:
    """将逻辑几何类型映射为 `GDB_GeomColumns.ShapeType` 整数编码。

    参数：
        kind (GeometryKind): 逻辑几何类型。

    返回：
        int: Esri 几何列类型编号（1=点，2=多点，3=线，4=面）。
    """
    return {
        GeometryKind.POINT: 1,
        GeometryKind.MULTIPOINT: 2,
        GeometryKind.LINESTRING: 3,
        GeometryKind.POLYGON: 4,
    }.get(kind, 4)


def _geom_kind_to_esri_xml_shape(kind: GeometryKind) -> str:
    """将逻辑几何类型映射为 `DEFeatureClassInfo` XML `ShapeType` 字符串。

    参数：
        kind (GeometryKind): 逻辑几何类型。

    返回：
        str: Esri XML 几何类型枚举名。
    """
    return {
        GeometryKind.POINT: "esriGeometryPoint",
        GeometryKind.MULTIPOINT: "esriGeometryMultipoint",
        GeometryKind.LINESTRING: "esriGeometryPolyline",
        GeometryKind.POLYGON: "esriGeometryPolygon",
    }.get(kind, "esriGeometryPolygon")


def _build_esri_sr_params(crs: CrsInfo | None) -> dict[str, Any]:
    """根据 `CrsInfo` 构造 ArcGIS 10.x `GDB_SpatialRefs` 与 XML 空间参考参数字典。

    参数：
        crs (CrsInfo | None): 源图层坐标系信息。

    返回：
        dict[str, Any]: 包含 `srtext`、`is_projected`、`wkid`、`xml_type` 及高精度坐标域参数的字典。
    """
    if crs is None or not (crs.wkt or "").strip():
        return {
            "srtext": "Unknown",
            "is_projected": False,
            "wkid": None,
            "xml_type": "UnknownCoordinateSystem",
            "false_x": -10000000.0,
            "false_y": -10000000.0,
            "xy_units": 10000.0,
            "xy_tol": 0.001,
            "false_z": -100000.0,
            "z_units": 10000.0,
            "z_tol": 0.001,
            "false_m": -100000.0,
            "m_units": 10000.0,
            "m_tol": 0.001,
        }

    esri_wkt = crs.wkt
    is_proj = crs.is_projected
    try:
        srs = osr.SpatialReference()
        srs.ImportFromWkt(crs.wkt)
        is_proj = bool(srs.IsProjected())
        srs.MorphToESRI()
        exported = srs.ExportToWkt()
        if exported:
            esri_wkt = exported
    except Exception:
        pass

    if is_proj:
        return {
            "srtext": esri_wkt,
            "is_projected": True,
            "wkid": crs.epsg,
            "xml_type": "ProjectedCoordinateSystem",
            "false_x": -5123200.0,
            "false_y": -10000000.0,
            "xy_units": 10000.0,
            "xy_tol": 0.001,
            "false_z": -100000.0,
            "z_units": 10000.0,
            "z_tol": 0.001,
            "false_m": -100000.0,
            "m_units": 10000.0,
            "m_tol": 0.001,
        }
    return {
        "srtext": esri_wkt,
        "is_projected": False,
        "wkid": crs.epsg,
        "xml_type": "GeographicCoordinateSystem",
        "false_x": -400.0,
        "false_y": -400.0,
        "xy_units": 1000000000.0,
        "xy_tol": 8.983152841195213e-09,
        "false_z": -100000.0,
        "z_units": 10000.0,
        "z_tol": 0.001,
        "false_m": -100000.0,
        "m_units": 10000.0,
        "m_tol": 0.001,
    }


def _build_spatial_ref_xml(sr_params: dict[str, Any]) -> str:
    """生成 ArcGIS 10.x `SpatialReference` XML 节点片段。

    参数：
        sr_params (dict[str, Any]): 由 `_build_esri_sr_params()` 返回的参数字典。

    返回：
        str: `<SpatialReference ...>...</SpatialReference>` XML 字符串。
    """
    xml_type = sr_params["xml_type"]
    wkid = sr_params["wkid"]
    wkid_xml = f"<WKID>{wkid}</WKID><LatestWKID>{wkid}</LatestWKID>" if wkid else ""
    wkt_xml = f"<WKT>{xml_escape(sr_params['srtext'])}</WKT>" if sr_params["srtext"] != "Unknown" else ""
    return (
        f"<SpatialReference xsi:type='typens:{xml_type}'>"
        f"{wkt_xml}"
        f"<XOrigin>{sr_params['false_x']}</XOrigin>"
        f"<YOrigin>{sr_params['false_y']}</YOrigin>"
        f"<XYScale>{sr_params['xy_units']}</XYScale>"
        f"<ZOrigin>{sr_params['false_z']}</ZOrigin>"
        f"<ZScale>{sr_params['z_units']}</ZScale>"
        f"<MOrigin>{sr_params['false_m']}</MOrigin>"
        f"<MScale>{sr_params['m_units']}</MScale>"
        f"<XYTolerance>{sr_params['xy_tol']}</XYTolerance>"
        f"<ZTolerance>{sr_params['z_tol']}</ZTolerance>"
        f"<MTolerance>{sr_params['m_tol']}</MTolerance>"
        f"<HighPrecision>true</HighPrecision>"
        f"{wkid_xml}"
        f"</SpatialReference>"
    )


def _build_extent_xml(extent: tuple[float, float, float, float] | None, sr_params: dict[str, Any]) -> str:
    """生成 ArcGIS 10.x `Extent` XML 节点片段。

    参数：
        extent (tuple[float, float, float, float] | None): 图层空间范围 `(minx, miny, maxx, maxy)`。
        sr_params (dict[str, Any]): 空间参考参数字典。

    返回：
        str: `<Extent .../>` XML 字符串。
    """
    if extent is None:
        return "<Extent xsi:nil='true'/>"
    minx, miny, maxx, maxy = extent
    return (
        "<Extent xsi:type='typens:EnvelopeN'>"
        f"<XMin>{minx}</XMin><YMin>{miny}</YMin><XMax>{maxx}</XMax><YMax>{maxy}</YMax>"
        f"{_build_spatial_ref_xml(sr_params)}"
        "</Extent>"
    )


def _build_domain_xml(dom: DomainSpec) -> tuple[str, str]:
    """生成编码值域或范围值域对应的 `GDB_Items.Definition` XML 与类型 GUID。

    参数：
        dom (DomainSpec): 逻辑值域定义。

    返回：
        tuple[str, str]: `(xml_text, item_type_guid)`。
    """
    esri_ft = _logical_to_esri_field_type(dom.field_type)
    ns = (
        "xmlns:xsi='http://www.w3.org/2001/XMLSchema-instance' "
        "xmlns:xs='http://www.w3.org/2001/XMLSchema' "
        "xmlns:typens='http://www.esri.com/schemas/ArcGIS/10.7'"
    )
    if dom.domain_type == DomainType.CODED and dom.coded_values is not None:
        xs_type = "xs:string"
        if dom.field_type in (LogicalFieldType.SHORT, LogicalFieldType.LONG):
            xs_type = "xs:int"
        elif dom.field_type in (LogicalFieldType.FLOAT, LogicalFieldType.DOUBLE, LogicalFieldType.BIGINT):
            xs_type = "xs:double"
        items_xml = "".join(
            f"<CodedValue xsi:type='typens:CodedValue'>"
            f"<Name>{xml_escape(str(label))}</Name>"
            f"<Code xsi:type='{xs_type}'>{xml_escape(str(code))}</Code>"
            f"</CodedValue>"
            for code, label in dom.coded_values.items()
        )
        xml = (
            f"<GPCodedValueDomain2 xsi:type='typens:GPCodedValueDomain2' {ns}>"
            f"<DomainName>{xml_escape(dom.name)}</DomainName>"
            f"<FieldType>{esri_ft}</FieldType>"
            "<MergePolicy>esriMPTDefaultValue</MergePolicy>"
            "<SplitPolicy>esriSPTDefaultValue</SplitPolicy>"
            "<Description></Description><Owner></Owner>"
            f"<CodedValues xsi:type='typens:ArrayOfCodedValue'>{items_xml}</CodedValues>"
            "</GPCodedValueDomain2>"
        )
        return xml, _TYPE_CODED_DOMAIN

    min_v = dom.min_value if dom.min_value is not None else -1e38
    max_v = dom.max_value if dom.max_value is not None else 1e38
    xml = (
        f"<GPRangeDomain2 xsi:type='typens:GPRangeDomain2' {ns}>"
        f"<DomainName>{xml_escape(dom.name)}</DomainName>"
        f"<FieldType>{esri_ft}</FieldType>"
        "<MergePolicy>esriMPTDefaultValue</MergePolicy>"
        "<SplitPolicy>esriSPTDefaultValue</SplitPolicy>"
        "<Description></Description><Owner></Owner>"
        f"<MaxValue xsi:type='xs:double'>{max_v}</MaxValue>"
        f"<MinValue xsi:type='xs:double'>{min_v}</MinValue>"
        "</GPRangeDomain2>"
    )
    return xml, _TYPE_RANGE_DOMAIN


def _build_feature_dataset_xml(ds_name: str, dsid: int, sr_params: dict[str, Any]) -> str:
    """生成 `DEFeatureDataset` XML 定义文本。

    参数：
        ds_name (str): 要素数据集名称。
        dsid (int): `GDB_Items.ObjectID`。
        sr_params (dict[str, Any]): 空间参考参数字典。

    返回：
        str: `DEFeatureDataset` XML 字符串。
    """
    ns = (
        "xmlns:xsi='http://www.w3.org/2001/XMLSchema-instance' "
        "xmlns:xs='http://www.w3.org/2001/XMLSchema' "
        "xmlns:typens='http://www.esri.com/schemas/ArcGIS/10.7'"
    )
    return (
        f"<DEFeatureDataset xsi:type='typens:DEFeatureDataset' {ns}>"
        f"<CatalogPath>\\{xml_escape(ds_name)}</CatalogPath>"
        f"<Name>{xml_escape(ds_name)}</Name>"
        "<ChildrenExpanded>false</ChildrenExpanded>"
        "<DatasetType>esriDTFeatureDataset</DatasetType>"
        f"<DSID>{dsid}</DSID>"
        "<Versioned>false</Versioned><CanVersion>false</CanVersion>"
        "<ConfigurationKeyword></ConfigurationKeyword>"
        "<RequiredGeodatabaseClientVersion>10.0</RequiredGeodatabaseClientVersion>"
        "<Extent xsi:nil='true'/>"
        f"{_build_spatial_ref_xml(sr_params)}"
        "</DEFeatureDataset>"
    )


def _build_field_info_xml(
    user_fields: list[FieldSpec],
    *,
    is_spatial: bool,
    geom_kind: GeometryKind,
    written_domains: set[str],
) -> str:
    """构建 `GPFieldInfoExs` 字段元数据 XML 节点列表。

    参数：
        user_fields (list[FieldSpec]): 用户业务字段定义列表。
        is_spatial (bool): 是否为空间要素类。
        geom_kind (GeometryKind): 几何类型。
        written_domains (set[str]): 已写入目标 MDB 的值域名称集合。

    返回：
        str: `<GPFieldInfoExs ...>...</GPFieldInfoExs>` XML 字符串。
    """
    chunks = [
        "<GPFieldInfoEx xsi:type='typens:GPFieldInfoEx'>"
        "<Name>OBJECTID</Name><ModelName>OBJECTID</ModelName>"
        "<FieldType>esriFieldTypeOID</FieldType>"
        "<IsNullable>false</IsNullable><Required>true</Required><Editable>false</Editable>"
        "</GPFieldInfoEx>"
    ]
    if is_spatial:
        chunks.append(
            "<GPFieldInfoEx xsi:type='typens:GPFieldInfoEx'>"
            "<Name>Shape</Name><ModelName>Shape</ModelName>"
            "<FieldType>esriFieldTypeGeometry</FieldType>"
            "<IsNullable>true</IsNullable><Required>true</Required>"
            "</GPFieldInfoEx>"
        )
        if geom_kind in (GeometryKind.LINESTRING, GeometryKind.POLYGON):
            chunks.append(
                "<GPFieldInfoEx xsi:type='typens:GPFieldInfoEx'>"
                "<Name>Shape_Length</Name><ModelName>Shape_Length</ModelName>"
                "<FieldType>esriFieldTypeDouble</FieldType>"
                "<IsNullable>true</IsNullable><Required>true</Required><Editable>false</Editable>"
                "</GPFieldInfoEx>"
            )
        if geom_kind == GeometryKind.POLYGON:
            chunks.append(
                "<GPFieldInfoEx xsi:type='typens:GPFieldInfoEx'>"
                "<Name>Shape_Area</Name><ModelName>Shape_Area</ModelName>"
                "<FieldType>esriFieldTypeDouble</FieldType>"
                "<IsNullable>true</IsNullable><Required>true</Required><Editable>false</Editable>"
                "</GPFieldInfoEx>"
            )

    for f in user_fields:
        alias_tag = f"<AliasName>{xml_escape(f.alias)}</AliasName>" if f.alias else ""
        dom_tag = (
            f"<DomainName>{xml_escape(f.domain_name)}</DomainName>"
            if f.domain_name and f.domain_name in written_domains
            else ""
        )
        nullable_str = "true" if f.nullable else "false"
        chunks.append(
            "<GPFieldInfoEx xsi:type='typens:GPFieldInfoEx'>"
            f"<Name>{xml_escape(f.name)}</Name>"
            f"{alias_tag}"
            f"<FieldType>{_logical_to_esri_field_type(f.field_type)}</FieldType>"
            f"<IsNullable>{nullable_str}</IsNullable>"
            f"{dom_tag}"
            "</GPFieldInfoEx>"
        )
    return f"<GPFieldInfoExs xsi:type='typens:ArrayOfGPFieldInfoEx'>{''.join(chunks)}</GPFieldInfoExs>"


def _build_layer_definition_xml(
    table_name: str,
    alias: str,
    dataset_name: str | None,
    dsid: int,
    user_fields: list[FieldSpec],
    *,
    geom_kind: GeometryKind,
    has_z: bool,
    has_m: bool,
    extent: tuple[float, float, float, float] | None,
    sr_params: dict[str, Any],
    written_domains: set[str],
) -> str:
    """生成 `DEFeatureClassInfo` 或 `DETableInfo` XML 定义文本。

    参数：
        table_name (str): 表或要素类物理名称。
        alias (str): 表别名。
        dataset_name (str | None): 所属要素数据集名，根目录为 None。
        dsid (int): `GDB_Items.ObjectID`。
        user_fields (list[FieldSpec]): 用户字段列表。
        geom_kind (GeometryKind): 几何类型（纯属性表为 `GeometryKind.NONE`）。
        has_z (bool): 是否含 Z 维度。
        has_m (bool): 是否含 M 维度。
        extent (tuple[float, float, float, float] | None): 真实空间范围。
        sr_params (dict[str, Any]): 空间参考参数字典。
        written_domains (set[str]): 已写入目标库的值域名称集合。

    返回：
        str: ArcGIS 10.x 兼容的 XML 定义文本。
    """
    ns = (
        "xmlns:xsi='http://www.w3.org/2001/XMLSchema-instance' "
        "xmlns:xs='http://www.w3.org/2001/XMLSchema' "
        "xmlns:typens='http://www.esri.com/schemas/ArcGIS/10.7'"
    )
    is_spatial = geom_kind != GeometryKind.NONE
    cat_path = f"\\{dataset_name}\\{table_name}" if dataset_name else f"\\{table_name}"
    fields_xml = _build_field_info_xml(
        user_fields,
        is_spatial=is_spatial,
        geom_kind=geom_kind,
        written_domains=written_domains,
    )

    if not is_spatial:
        return (
            f"<DETableInfo xsi:type='typens:DETableInfo' {ns}>"
            f"<CatalogPath>{xml_escape(cat_path)}</CatalogPath>"
            f"<Name>{xml_escape(table_name)}</Name>"
            "<ChildrenExpanded>false</ChildrenExpanded>"
            "<DatasetType>esriDTTable</DatasetType>"
            f"<DSID>{dsid}</DSID>"
            "<Versioned>false</Versioned><CanVersion>false</CanVersion>"
            "<ConfigurationKeyword></ConfigurationKeyword>"
            "<RequiredGeodatabaseClientVersion>10.0</RequiredGeodatabaseClientVersion>"
            "<HasOID>true</HasOID><OIDFieldName>OBJECTID</OIDFieldName>"
            f"{fields_xml}"
            "<CLSID>{7A566981-C114-11D2-8A28-006097AFF44E}</CLSID>"
            "<EXTCLSID></EXTCLSID>"
            "<RelationshipClassNames xsi:type='typens:Names'></RelationshipClassNames>"
            f"<AliasName>{xml_escape(alias or table_name)}</AliasName>"
            f"<ModelName>{xml_escape(table_name)}</ModelName>"
            "<HasGlobalID>false</HasGlobalID><GlobalIDFieldName></GlobalIDFieldName>"
            "<RasterFieldName></RasterFieldName>"
            "<ExtensionProperties xsi:type='typens:PropertySet'><PropertyArray xsi:type='typens:ArrayOfPropertySetProperty'></PropertyArray></ExtensionProperties>"
            "<ControllerMemberships xsi:type='typens:ArrayOfControllerMembership'></ControllerMemberships>"
            "<EditorTrackingEnabled>false</EditorTrackingEnabled>"
            "</DETableInfo>"
        )

    len_field = "Shape_Length" if geom_kind in (GeometryKind.LINESTRING, GeometryKind.POLYGON) else ""
    area_field = "Shape_Area" if geom_kind == GeometryKind.POLYGON else ""
    return (
        f"<DEFeatureClassInfo xsi:type='typens:DEFeatureClassInfo' {ns}>"
        f"<CatalogPath>{xml_escape(cat_path)}</CatalogPath>"
        f"<Name>{xml_escape(table_name)}</Name>"
        "<ChildrenExpanded>false</ChildrenExpanded>"
        "<DatasetType>esriDTFeatureClass</DatasetType>"
        f"<DSID>{dsid}</DSID>"
        "<Versioned>false</Versioned><CanVersion>false</CanVersion>"
        "<ConfigurationKeyword></ConfigurationKeyword>"
        "<RequiredGeodatabaseClientVersion>10.0</RequiredGeodatabaseClientVersion>"
        "<HasOID>true</HasOID><OIDFieldName>OBJECTID</OIDFieldName>"
        f"{fields_xml}"
        "<CLSID>{52353152-891A-11D0-BEC6-00805F7C4268}</CLSID>"
        "<EXTCLSID></EXTCLSID>"
        "<RelationshipClassNames xsi:type='typens:Names'></RelationshipClassNames>"
        f"<AliasName>{xml_escape(alias or table_name)}</AliasName>"
        f"<ModelName>{xml_escape(table_name)}</ModelName>"
        "<HasGlobalID>false</HasGlobalID><GlobalIDFieldName></GlobalIDFieldName>"
        "<RasterFieldName></RasterFieldName>"
        "<ExtensionProperties xsi:type='typens:PropertySet'><PropertyArray xsi:type='typens:ArrayOfPropertySetProperty'></PropertyArray></ExtensionProperties>"
        "<ControllerMemberships xsi:type='typens:ArrayOfControllerMembership'></ControllerMemberships>"
        "<EditorTrackingEnabled>false</EditorTrackingEnabled>"
        "<FeatureType>esriFTSimple</FeatureType>"
        f"<ShapeType>{_geom_kind_to_esri_xml_shape(geom_kind)}</ShapeType>"
        "<ShapeFieldName>Shape</ShapeFieldName>"
        f"<HasM>{'true' if has_m else 'false'}</HasM>"
        f"<HasZ>{'true' if has_z else 'false'}</HasZ>"
        "<HasSpatialIndex>true</HasSpatialIndex>"
        f"<AreaFieldName>{area_field}</AreaFieldName>"
        f"<LengthFieldName>{len_field}</LengthFieldName>"
        f"{_build_extent_xml(extent, sr_params)}"
        f"{_build_spatial_ref_xml(sr_params)}"
        "</DEFeatureClassInfo>"
    )


def _coerce_access_value(val: Any, spec: FieldSpec) -> Any:
    """将 Python 属性值转换为 Access pyodbc 可安全插入的值。

    参数：
        val (Any): 原始属性值。
        spec (FieldSpec): 字段定义。

    返回：
        Any: 适合 `pyodbc` 参数化插入的值。
    """
    if val is None or val == "<BLOB>":
        return None
    ft = spec.field_type
    if ft in (LogicalFieldType.FLOAT, LogicalFieldType.DOUBLE, LogicalFieldType.BIGINT):
        fval = float(val)
        return None if (math.isnan(fval) or math.isinf(fval)) else fval
    if ft in (LogicalFieldType.SHORT, LogicalFieldType.LONG):
        return int(val)
    if ft in (LogicalFieldType.DATE, LogicalFieldType.DATETIME):
        if isinstance(val, datetime.datetime):
            return val
        if isinstance(val, datetime.date):
            return datetime.datetime(val.year, val.month, val.day)
        txt = str(val).strip().replace("/", "-")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.datetime.strptime(txt[:19], fmt)
            except ValueError:
                continue
        return None
    if ft == LogicalFieldType.BLOB:
        return bytes(val) if isinstance(val, (bytes, bytearray, memoryview)) else None
    text = str(val)
    if spec.width and 0 < spec.width <= 255 and len(text) > spec.width:
        return text[: spec.width]
    return text


def _clamp_grid(val: float, origin: float, grid_size: float) -> int:
    """计算空间索引网格整数坐标并夹紧在 32 位有符号整数范围内。

    参数：
        val (float): 坐标值。
        origin (float): 网格原点。
        grid_size (float): 网格单元大小。

    返回：
        int: 网格索引整数。
    """
    gx = int(math.floor((val - origin) / max(grid_size, 1e-12)))
    return max(-2_000_000_000, min(2_000_000_000, gx))


def _write_temp_gdb_for_arcpy(
    sources: list[MdbLayerSource],
    tmp_gdb: Path,
    progress_cb: Callable[[int, int, str], None] | None,
    token: CancellationToken | None,
) -> tuple[list[str], list[str], int, int, dict[str, int], list[str]]:
    """先通过 GDAL 生成 ArcGIS 10.x 兼容临时 `.gdb`，供 32 位 `arcpy` 导入 `.mdb`。

    参数：
        sources (list[MdbLayerSource]): 待写入图层源列表。
        tmp_gdb (Path): 临时 `.gdb` 输出路径。
        progress_cb (Callable[[int, int, str], None] | None): 可选进度回调。
        token (CancellationToken | None): 可选取消令牌。

    返回：
        tuple: `(datasets, root_items, total_features, domains_written, curve_counts, warnings)`。
    """
    drv = ogr.GetDriverByName("OpenFileGDB")
    out_ds = drv.CreateDataSource(str(tmp_gdb))
    if out_ds is None:
        raise EngineError(f"无法创建临时中转 GDB: {tmp_gdb}")

    datasets: list[str] = []
    datasets_seen: set[str] = set()
    root_items: list[str] = []
    migrated_domains: set[str] = set()
    total_features = 0
    domains_written = 0
    curve_counts: dict[str, int] = {}
    warnings: list[str] = []

    try:
        total = max(1, len(sources))
        for idx, src in enumerate(sources):
            if token is not None:
                token.check()
            info = src.layer_info
            out_name = src.target_name or info.name
            out_ds_name = src.target_dataset if src.target_dataset is not None else info.dataset_name
            if progress_cb:
                progress_cb(idx, total + 1, f"准备中转图层 ({idx + 1}/{total}): {out_name}")

            for dname, dom in info.domains.items():
                if dname not in migrated_domains:
                    try:
                        if _add_domain_to_gdb(out_ds, dom):
                            migrated_domains.add(dname)
                            domains_written += 1
                        else:
                            warnings.append(f"值域 '{dname}' 未能写入中转 GDB")
                    except Exception as exc:
                        warnings.append(f"值域 '{dname}' 写入失败: {exc}")

            srs = None
            if info.crs and info.crs.wkt:
                srs = osr.SpatialReference()
                srs.ImportFromWkt(info.crs.wkt)
                srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

            opts: list[str] = []
            if out_ds_name:
                opts.append(f"FEATURE_DATASET={out_ds_name}")
                if out_ds_name not in datasets_seen:
                    datasets_seen.add(out_ds_name)
                    datasets.append(out_ds_name)
            else:
                root_items.append(out_name)

            gtype = _ogr_geom_type(info.geometry_kind, info.has_z, info.has_m)
            out_lyr = out_ds.CreateLayer(out_name, srs, gtype, options=opts)
            if out_lyr is None:
                raise EngineError(f"创建中转图层失败: {out_name}")

            export_fields = [
                (fi, f)
                for fi, f in enumerate(info.fields)
                if f.name.lower() != info.fid_column.lower() and f.name.lower() not in _SYSTEM_SKIP_FIELDS
            ]
            for _, f in export_fields:
                ot, ost = map_logical_to_ogr(f.field_type)
                fd = ogr.FieldDefn(f.name, ot)
                if ost != ogr.OFSTNone:
                    fd.SetSubType(ost)
                if f.field_type == LogicalFieldType.TEXT:
                    fd.SetWidth(f.width or 50)
                elif f.width > 0:
                    fd.SetWidth(f.width)
                fd.SetNullable(1 if f.nullable else 0)
                if f.alias and hasattr(fd, "SetAlternativeName"):
                    fd.SetAlternativeName(f.alias)
                if f.domain_name and f.domain_name in migrated_domains and hasattr(fd, "SetDomainName"):
                    fd.SetDomainName(f.domain_name)
                out_lyr.CreateField(fd)

            odefn = out_lyr.GetLayerDefn()
            curve_cnt = 0
            for _, attrs, wkb, had_curves in src.features:
                if token is not None:
                    token.check()
                if had_curves:
                    curve_cnt += 1
                feat = ogr.Feature(odefn)
                for src_i, fspec in export_fields:
                    val = attrs[src_i]
                    if val is None or val == "<BLOB>":
                        feat.SetFieldNull(fspec.name)
                    else:
                        _set_ogr_field(feat, fspec.name, val, fspec)
                if wkb and gtype != ogr.wkbNone:
                    geom = ogr.CreateGeometryFromWkb(wkb)
                    if geom is not None:
                        feat.SetGeometry(geom)
                out_lyr.CreateFeature(feat)
                total_features += 1
            if curve_cnt > 0:
                curve_counts[out_name] = curve_cnt
        out_ds.FlushCache()
    finally:
        out_ds = None

    return datasets, root_items, total_features, domains_written, curve_counts, warnings


def _write_mdb_via_arcpy(
    sources: list[MdbLayerSource],
    target_path: Path,
    python_exe: Path,
    progress_cb: Callable[[int, int, str], None] | None,
    token: CancellationToken | None,
) -> MdbWriteResult:
    """通过本机 ArcGIS 10.x 32 位 `arcpy` 子进程生成 `.mdb`。

    参数：
        sources (list[MdbLayerSource]): 待写入图层列表。
        target_path (Path): 最终 `.mdb` 文件路径。
        python_exe (Path): ArcGIS 10.x Python 2.7 解释器路径。
        progress_cb (Callable[[int, int, str], None] | None): 进度回调。
        token (CancellationToken | None): 取消令牌。

    返回：
        MdbWriteResult: 写入结果报告。
    """
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="arclite_mdb_arcpy_", dir=str(target_path.parent)))
    try:
        tmp_gdb = tmp_dir / "stage.gdb"
        datasets, root_items, total_features, domains_written, curve_counts, warnings = _write_temp_gdb_for_arcpy(
            sources, tmp_gdb, progress_cb, token
        )
        if token is not None:
            token.check()
        if progress_cb:
            progress_cb(len(sources), len(sources) + 1, "正在调用 ArcGIS 10.x arcpy 生成 MDB...")

        script_path = tmp_dir / "run_arcpy_mdb.py"
        cfg_path = tmp_dir / "job.json"
        tmp_mdb_name = "output.mdb"
        tmp_mdb = tmp_dir / tmp_mdb_name
        script_path.write_text(_ARCPY_IMPORT_SCRIPT, encoding="utf-8")
        cfg_path.write_text(
            json.dumps(
                {
                    "src_gdb": str(tmp_gdb),
                    "out_dir": str(tmp_dir),
                    "out_name": tmp_mdb_name,
                    "datasets": datasets,
                    "root_items": root_items,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # 清理当前 64 位 Conda GDAL/PROJ 环境变量，避免干扰 32 位 ArcGIS 10.x 运行时
        env = os.environ.copy()
        for k in ("PYTHONHOME", "PYTHONPATH", "PROJ_DATA", "PROJ_LIB", "GDAL_DATA", "GDAL_DRIVER_PATH"):
            env.pop(k, None)

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            [str(python_exe), str(script_path), str(cfg_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            creationflags=creation_flags,
        )
        while proc.poll() is None:
            if token is not None and token.is_cancelled:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise CancelledError("已取消 MDB 转换任务。")
            time.sleep(0.1)

        out_b, err_b = proc.communicate()
        stdout_txt = out_b.decode("utf-8", errors="replace") if out_b else ""
        stderr_txt = err_b.decode("utf-8", errors="replace") if err_b else ""
        if proc.returncode != 0 or not tmp_mdb.is_file():
            detail = (stderr_txt or stdout_txt).strip()[-800:]
            raise EngineError(f"ArcGIS 10.x arcpy 生成 MDB 失败: {detail}")

        os.replace(str(tmp_mdb), str(target_path))
        _LOG.info("已通过 ArcGIS 10.x arcpy 生成 MDB: %s（%d 个图层，%d 条要素）", target_path, len(sources), total_features)
        return MdbWriteResult(
            target_path=target_path,
            engine_used="arcpy",
            layers_written=len(sources),
            total_features=total_features,
            domains_written=domains_written,
            linearized_curve_counts=curve_counts,
            warnings=warnings,
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _write_mdb_via_pyodbc(
    sources: list[MdbLayerSource],
    target_path: Path,
    progress_cb: Callable[[int, int, str], None] | None,
    token: CancellationToken | None,
) -> MdbWriteResult:
    """通过内置空白 ArcGIS 10.x 模板 + `pyodbc` + Esri Shape 编码器免 ArcGIS 生成 `.mdb`。

    参数：
        sources (list[MdbLayerSource]): 待写入图层列表。
        target_path (Path): 最终 `.mdb` 文件路径。
        progress_cb (Callable[[int, int, str], None] | None): 进度回调。
        token (CancellationToken | None): 取消令牌。

    返回：
        MdbWriteResult: 写入结果报告。
    """
    if not is_access_driver_ready():
        raise DriverMissingError("缺少 64 位 Microsoft Access ODBC 驱动，无法使用免 ArcGIS 模式写入 .mdb。")

    tpl_path = find_mdb_template()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="arclite_mdb_odbc_", dir=str(target_path.parent)))
    tmp_mdb = tmp_dir / "output.mdb"
    conn: pyodbc.Connection | None = None

    try:
        shutil.copy2(str(tpl_path), str(tmp_mdb))
        conn_str = f"DRIVER={{{ACCESS_DRIVER_NAME}}};DBQ={tmp_mdb};"
        conn = pyodbc.connect(conn_str, autocommit=False)
        cur = conn.cursor()

        # 1. 读取根目录 Folder UUID
        cur.execute("SELECT UUID FROM [GDB_Items] WHERE [Path] = '\\'")
        row = cur.fetchone()
        if row is None or not row[0]:
            raise EngineError("内置空白 MDB 模板缺少根目录元数据节点。")
        root_folder_uuid = _normalize_guid(row[0])

        # 2. 写入全局值域（Domains）
        domain_uuids: dict[str, str] = {}
        written_domains: set[str] = set()
        for src in sources:
            for dname, dom in src.layer_info.domains.items():
                if dname in domain_uuids:
                    continue
                dom_uuid = _new_guid()
                dom_xml, dom_type = _build_domain_xml(dom)
                cur.execute(
                    "INSERT INTO [GDB_Items] ([UUID], [Type], [Name], [PhysicalName], [Path], [Definition], [Properties]) "
                    "VALUES (?, ?, ?, ?, '', ?, 1)",
                    (dom_uuid, dom_type, dname, dname.upper(), dom_xml),
                )
                domain_uuids[dname] = dom_uuid
                written_domains.add(dname)

        # 3. 写入要素数据集（Feature Datasets）
        dataset_uuids: dict[str, str] = {}
        for src in sources:
            ds_name = src.target_dataset if src.target_dataset is not None else src.layer_info.dataset_name
            if not ds_name or ds_name in dataset_uuids:
                continue
            ds_uuid = _new_guid()
            sr_params = _build_esri_sr_params(src.layer_info.crs)
            cur.execute(
                "INSERT INTO [GDB_Items] ([UUID], [Type], [Name], [PhysicalName], [Path], [Definition], [Properties]) "
                "VALUES (?, ?, ?, ?, ?, '', 1)",
                (ds_uuid, _TYPE_FEATURE_DATASET, ds_name, ds_name.upper(), f"\\{ds_name}"),
            )
            cur.execute("SELECT @@IDENTITY")
            ds_oid = int(cur.fetchone()[0])
            ds_xml = _build_feature_dataset_xml(ds_name, ds_oid, sr_params)
            cur.execute("UPDATE [GDB_Items] SET [Definition] = ? WHERE [ObjectID] = ?", (ds_xml, ds_oid))
            cur.execute(
                "INSERT INTO [GDB_ItemRelationships] ([UUID], [OriginID], [DestID], [Type]) VALUES (?, ?, ?, ?)",
                (_new_guid(), root_folder_uuid, ds_uuid, _REL_DATASET_IN_FOLDER),
            )
            dataset_uuids[ds_name] = ds_uuid

        conn.commit()

        # 4. 逐图层建表、写入属性/几何、索引与元数据
        sr_cache: dict[tuple[str, bool], int] = {}
        total_features = 0
        curve_counts: dict[str, int] = {}
        warnings: list[str] = []
        total_layers = max(1, len(sources))

        for l_idx, src in enumerate(sources):
            if token is not None:
                token.check()
            info = src.layer_info
            table_name = src.target_name or info.name
            ds_name = src.target_dataset if src.target_dataset is not None else info.dataset_name
            is_spatial = info.geometry_kind != GeometryKind.NONE
            if progress_cb:
                progress_cb(l_idx, total_layers, f"正在写入 MDB 图层 ({l_idx + 1}/{total_layers}): {table_name}")

            export_fields = [
                (fi, f)
                for fi, f in enumerate(info.fields)
                if f.name.lower() != info.fid_column.lower() and f.name.lower() not in _SYSTEM_SKIP_FIELDS
            ]
            user_specs = [f for _, f in export_fields]

            # 构建 CREATE TABLE DDL
            col_defs = ["[OBJECTID] COUNTER CONSTRAINT [PK_" + uuid.uuid4().hex[:8] + "] PRIMARY KEY"]
            insert_cols: list[str] = []
            if is_spatial:
                col_defs.append("[Shape] LONGBINARY")
                insert_cols.append("Shape")
                if info.geometry_kind in (GeometryKind.LINESTRING, GeometryKind.POLYGON):
                    col_defs.append("[Shape_Length] DOUBLE")
                    insert_cols.append("Shape_Length")
                if info.geometry_kind == GeometryKind.POLYGON:
                    col_defs.append("[Shape_Area] DOUBLE")
                    insert_cols.append("Shape_Area")

            for f in user_specs:
                col_defs.append(f"[{f.name}] {_logical_to_access_sql_type(f)}")
                insert_cols.append(f.name)

            cur.execute(f"CREATE TABLE [{table_name}] ({', '.join(col_defs)})")

            sr_params = _build_esri_sr_params(info.crs)
            srid: int | None = None
            idx_table = f"{table_name}_Shape_Index"
            if is_spatial:
                sr_key = (sr_params["srtext"], bool(sr_params["is_projected"]))
                if sr_key in sr_cache:
                    srid = sr_cache[sr_key]
                else:
                    cur.execute(
                        "INSERT INTO [GDB_SpatialRefs] "
                        "([SRTEXT], [FalseX], [FalseY], [XYUnits], [FalseZ], [ZUnits], [FalseM], [MUnits], "
                        "[IsHighPrecision], [XYTolerance], [ZTolerance], [MTolerance]) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
                        (
                            sr_params["srtext"],
                            sr_params["false_x"],
                            sr_params["false_y"],
                            sr_params["xy_units"],
                            sr_params["false_z"],
                            sr_params["z_units"],
                            sr_params["false_m"],
                            sr_params["m_units"],
                            sr_params["xy_tol"],
                            sr_params["z_tol"],
                            sr_params["m_tol"],
                        ),
                    )
                    cur.execute("SELECT @@IDENTITY")
                    srid = int(cur.fetchone()[0])
                    sr_cache[sr_key] = srid

                cur.execute(
                    f"CREATE TABLE [{idx_table}] ("
                    "[IndexedObjectId] LONG, [MinGX] LONG, [MinGY] LONG, [MaxGX] LONG, [MaxGY] LONG)"
                )

            # 写入要素行并累计真实外包框与空间索引缓存
            placeholders = ", ".join("?" for _ in insert_cols)
            col_sql = ", ".join(f"[{c}]" for c in insert_cols)
            insert_sql = f"INSERT INTO [{table_name}] ({col_sql}) VALUES ({placeholders})"

            ext_minx = float("inf")
            ext_miny = float("inf")
            ext_maxx = float("-inf")
            ext_maxy = float("-inf")
            z_low = float("inf")
            z_high = float("-inf")
            m_low = float("inf")
            m_high = float("-inf")
            index_entries: list[tuple[int, float, float, float, float]] = []
            curve_cnt = 0
            row_seq = 0

            for _, attrs, wkb, had_curves in src.features:
                if token is not None:
                    token.check()
                if had_curves:
                    curve_cnt += 1
                row_seq += 1
                params: list[Any] = []
                if is_spatial:
                    enc = encode_esri_shape(
                        wkb,
                        target_kind=info.geometry_kind,
                        force_z=info.has_z,
                        force_m=info.has_m,
                    )
                    params.append(pyodbc.Binary(enc.blob) if enc.blob is not None else None)
                    if info.geometry_kind in (GeometryKind.LINESTRING, GeometryKind.POLYGON):
                        params.append(enc.length)
                    if info.geometry_kind == GeometryKind.POLYGON:
                        params.append(enc.area)
                    if enc.bbox is not None:
                        b0, b1, b2, b3 = enc.bbox
                        ext_minx = min(ext_minx, b0)
                        ext_miny = min(ext_miny, b1)
                        ext_maxx = max(ext_maxx, b2)
                        ext_maxy = max(ext_maxy, b3)
                        index_entries.append((row_seq, b0, b1, b2, b3))
                    if enc.z_range is not None:
                        z_low = min(z_low, enc.z_range[0])
                        z_high = max(z_high, enc.z_range[1])
                    if enc.m_range is not None:
                        m_low = min(m_low, enc.m_range[0])
                        m_high = max(m_high, enc.m_range[1])

                for src_i, fspec in export_fields:
                    params.append(_coerce_access_value(attrs[src_i], fspec))

                cur.execute(insert_sql, params)
                total_features += 1

                if row_seq % 500 == 0:
                    conn.commit()
                    if tmp_mdb.stat().st_size > _MDB_SAFE_SIZE_LIMIT:
                        raise EngineError("写入数据接近 Access .mdb 2 GB 容量上限，已安全中止，建议改用 .gdb。")

            if curve_cnt > 0:
                curve_counts[table_name] = curve_cnt

            actual_extent: tuple[float, float, float, float] | None = None
            if is_spatial:
                if ext_minx <= ext_maxx and ext_miny <= ext_maxy:
                    actual_extent = (ext_minx, ext_miny, ext_maxx, ext_maxy)
                    span = max(ext_maxx - ext_minx, ext_maxy - ext_miny)
                    grid_size = max(span / 50.0, 100.0 if sr_params["is_projected"] else 0.05)
                else:
                    grid_size = 1000.0 if sr_params["is_projected"] else 1.0

                ox = sr_params["false_x"]
                oy = sr_params["false_y"]
                for oid_val, b0, b1, b2, b3 in index_entries:
                    cur.execute(
                        f"INSERT INTO [{idx_table}] ([IndexedObjectId], [MinGX], [MinGY], [MaxGX], [MaxGY]) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (
                            oid_val,
                            _clamp_grid(b0, ox, grid_size),
                            _clamp_grid(b1, oy, grid_size),
                            _clamp_grid(b2, ox, grid_size),
                            _clamp_grid(b3, oy, grid_size),
                        ),
                    )

                el, eb, er, et = actual_extent if actual_extent is not None else (1.0, 1.0, -1.0, -1.0)
                cur.execute(
                    "INSERT INTO [GDB_GeomColumns] "
                    "([TableName], [FieldName], [ShapeType], [ExtentLeft], [ExtentBottom], [ExtentRight], [ExtentTop], "
                    "[IdxOriginX], [IdxOriginY], [IdxGridSize], [SRID], [HasZ], [HasM], [ZLow], [ZHigh], [MLow], [MHigh]) "
                    "VALUES (?, 'Shape', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        table_name,
                        _geom_kind_to_gdb_shape_type(info.geometry_kind),
                        el,
                        eb,
                        er,
                        et,
                        ox,
                        oy,
                        grid_size,
                        srid,
                        bool(info.has_z),
                        bool(info.has_m),
                        z_low if info.has_z and z_low <= z_high else None,
                        z_high if info.has_z and z_low <= z_high else None,
                        m_low if info.has_m and m_low <= m_high else None,
                        m_high if info.has_m and m_low <= m_high else None,
                    ),
                )

            # 写入 GDB_Items 元数据与关系
            item_uuid = _new_guid()
            item_type = _TYPE_FEATURE_CLASS if is_spatial else _TYPE_TABLE
            item_path = f"\\{ds_name}\\{table_name}" if ds_name else f"\\{table_name}"
            subtype1 = 1 if is_spatial else None
            subtype2 = _geom_kind_to_gdb_shape_type(info.geometry_kind) if is_spatial else None
            ds_info1 = "Shape" if is_spatial else None

            cur.execute(
                "INSERT INTO [GDB_Items] "
                "([UUID], [Type], [Name], [PhysicalName], [Path], [DatasetSubtype1], [DatasetSubtype2], "
                "[DatasetInfo1], [Definition], [Properties]) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', 1)",
                (item_uuid, item_type, table_name, table_name.upper(), item_path, subtype1, subtype2, ds_info1),
            )
            cur.execute("SELECT @@IDENTITY")
            item_oid = int(cur.fetchone()[0])

            def_xml = _build_layer_definition_xml(
                table_name=table_name,
                alias=info.alias or table_name,
                dataset_name=ds_name,
                dsid=item_oid,
                user_fields=user_specs,
                geom_kind=info.geometry_kind,
                has_z=info.has_z,
                has_m=info.has_m,
                extent=actual_extent,
                sr_params=sr_params,
                written_domains=written_domains,
            )
            cur.execute("UPDATE [GDB_Items] SET [Definition] = ? WHERE [ObjectID] = ?", (def_xml, item_oid))

            if ds_name and ds_name in dataset_uuids:
                cur.execute(
                    "INSERT INTO [GDB_ItemRelationships] ([UUID], [OriginID], [DestID], [Type]) VALUES (?, ?, ?, ?)",
                    (_new_guid(), dataset_uuids[ds_name], item_uuid, _REL_DATASET_IN_FD),
                )
            else:
                cur.execute(
                    "INSERT INTO [GDB_ItemRelationships] ([UUID], [OriginID], [DestID], [Type]) VALUES (?, ?, ?, ?)",
                    (_new_guid(), root_folder_uuid, item_uuid, _REL_DATASET_IN_FOLDER),
                )

            linked_domains: set[str] = set()
            for f in user_specs:
                if f.domain_name and f.domain_name in domain_uuids and f.domain_name not in linked_domains:
                    linked_domains.add(f.domain_name)
                    cur.execute(
                        "INSERT INTO [GDB_ItemRelationships] ([UUID], [OriginID], [DestID], [Type]) VALUES (?, ?, ?, ?)",
                        (_new_guid(), item_uuid, domain_uuids[f.domain_name], _REL_DOMAIN_IN_DATASET),
                    )

            conn.commit()

        conn.close()
        conn = None
        os.replace(str(tmp_mdb), str(target_path))
        _LOG.info("已通过免 ArcGIS pyodbc 引擎生成 MDB: %s（%d 个图层，%d 条要素）", target_path, len(sources), total_features)
        return MdbWriteResult(
            target_path=target_path,
            engine_used="pyodbc",
            layers_written=len(sources),
            total_features=total_features,
            domains_written=len(written_domains),
            linearized_curve_counts=curve_counts,
            warnings=warnings,
        )
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


def write_layers_to_mdb(
    sources: list[MdbLayerSource],
    target_path: Path,
    *,
    mode: Literal["auto", "arcpy", "pyodbc"] = "auto",
    arcgis_python: str | None = None,
    overwrite: bool = False,
    progress_cb: Callable[[int, int, str], None] | None = None,
    token: CancellationToken | None = None,
) -> MdbWriteResult:
    """将多个空间图层或纯属性表写入目标 `.mdb` 个人地理数据库。

    用途：
        实现双引擎写 `.mdb` 调度：在 `auto` 模式下优先探测并使用本机 ArcGIS 10.x `arcpy`，
        未检测到时自动回退至内置空白 10.x 模板 + `pyodbc` + Esri Shape 编码器；全程临时文件
        原子替换，失败或取消绝不破坏已有目标文件。
    用法：
        构造 `MdbLayerSource` 列表并调用本函数，传入目标 `.mdb` 路径及可选写入模式。

    参数：
        sources (list[MdbLayerSource]): 待写入的图层或属性表数据源列表。
        target_path (Path): 输出 `.mdb` 目标路径。
        mode (Literal["auto", "arcpy", "pyodbc"]): 写入引擎模式，默认 `"auto"`。
        arcgis_python (str | None): 可选手动指定的 ArcGIS 10.x `python.exe` 路径。
        overwrite (bool): 目标文件已存在时是否允许覆盖，默认 False。
        progress_cb (Callable[[int, int, str], None] | None): 可选进度回调函数 `(已完成, 总数, 状态消息)`。
        token (CancellationToken | None): 可选协作取消令牌。

    返回：
        MdbWriteResult: 包含实际使用引擎、图层/要素/值域计数及告警的写入报告。
    """
    if not sources:
        raise EngineError("待写入 MDB 的图层列表为空。")
    if target_path.exists() and not overwrite:
        raise EngineError(f"目标 MDB 文件已存在: {target_path}")

    if mode == "pyodbc":
        return _write_mdb_via_pyodbc(sources, target_path, progress_cb, token)

    arc_info = detect_arcgis10_python(arcgis_python)
    if mode == "arcpy":
        if arc_info is None:
            raise EngineError("未检测到本机 ArcGIS Desktop 10.x 32 位 Python 环境，无法使用 arcpy 模式写入 MDB。")
        return _write_mdb_via_arcpy(sources, target_path, arc_info.python_exe, progress_cb, token)

    # auto 模式：优先 arcpy，无 10.x 时自动回退 pyodbc
    if arc_info is not None:
        _LOG.info("检测到 ArcGIS %s (%s)，优先使用 arcpy 主引擎写入 MDB。", arc_info.version, arc_info.python_exe)
        return _write_mdb_via_arcpy(sources, target_path, arc_info.python_exe, progress_cb, token)

    _LOG.info("未检测到本机 ArcGIS Desktop 10.x，自动回退至免 ArcGIS pyodbc 引擎写入 MDB。")
    return _write_mdb_via_pyodbc(sources, target_path, progress_cb, token)
