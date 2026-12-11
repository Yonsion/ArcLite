"""Multi-format streaming data exporter (XLSX, CSV, GeoJSON, GPKG)."""

from __future__ import annotations

import csv
from enum import Enum
from pathlib import Path
from typing import Callable, Literal

from openpyxl import Workbook
from osgeo import gdal, ogr, osr

from arclite.core.engine_base import BaseGeoEngine, CancellationToken
from arclite.core.engine_ogr import _set_ogr_field, map_logical_to_ogr
from arclite.core.errors import EngineError, ValidationError
from arclite.core.esri_shape_decoder import extract_geometry_info
from arclite.core.mdb_upgrader import _ogr_geom_type
from arclite.core.models import GeometryKind, LogicalFieldType

gdal.UseExceptions()

_MAX_XLSX_ROWS = 1_048_575


class ExportScope(str, Enum):
    ALL = "ALL"
    FILTERED = "FILTERED"
    SELECTED = "SELECTED"


class MissingCrsPolicy(str, Enum):
    FAIL = "FAIL"
    EXPORT_AS_IS = "EXPORT_AS_IS"


def export_layer_data(
    engine: BaseGeoEngine,
    layer_name: str,
    output_path: Path,
    fmt: Literal["xlsx", "csv", "geojson", "gpkg", "shp", "gdb", "mdb"],
    scope: ExportScope,
    where_sql: str | None = None,
    selected_fids: list[int] | None = None,
    include_geom_summary: bool = False,
    missing_crs_policy: MissingCrsPolicy = MissingCrsPolicy.FAIL,
    progress_cb: Callable[[int, int, str], None] | None = None,
    token: CancellationToken | None = None,
    *,
    shp_encoding: Literal["UTF-8", "GB18030"] = "UTF-8",
    mdb_engine_mode: Literal["auto", "arcpy", "pyodbc"] = "auto",
    arcgis_python_path: str | None = None,
    overwrite: bool = True,
) -> int:
    """将单图层按指定范围导出为表格或矢量格式（XLSX / CSV / GeoJSON / GPKG / SHP / GDB / MDB）。

    参数：
        engine (BaseGeoEngine): 已打开的数据源引擎。
        layer_name (str): 待导出图层或纯属性表名称。
        output_path (Path): 输出文件或 `.gdb` 目标路径。
        fmt (Literal["xlsx", "csv", "geojson", "gpkg", "shp", "gdb", "mdb"]): 目标格式标识。
        scope (ExportScope): 导出记录范围（全部、SQL 筛选结果、选中记录）。
        where_sql (str | None): 当 `scope == FILTERED` 时的 SQL 条件。
        selected_fids (list[int] | None): 当 `scope == SELECTED` 时的 FID 列表。
        include_geom_summary (bool): 导出 XLSX/CSV 时是否附带面积/长度/WKT 摘要列。
        missing_crs_policy (MissingCrsPolicy): GeoJSON 缺失坐标系时的处理策略。
        progress_cb (Callable[[int, int, str], None] | None): 可选进度回调。
        token (CancellationToken | None): 可选取消令牌。
        shp_encoding (Literal["UTF-8", "GB18030"]): 导出 Shapefile 时的字符编码。
        mdb_engine_mode (Literal["auto", "arcpy", "pyodbc"]): 导出 MDB 时的写入引擎模式。
        arcgis_python_path (str | None): 可选自定义 ArcGIS 10.x Python 路径。
        overwrite (bool): 输出目标已存在时是否允许覆盖，默认 True。

    返回：
        int: 实际导出的要素/记录条数。
    """
    info = engine.get_layer_info(layer_name)
    fids: list[int] | None = None
    eff_where: str | None = None
    if scope == ExportScope.SELECTED:
        fids = list(selected_fids or [])
    elif scope == ExportScope.FILTERED:
        eff_where = where_sql

    # SHP / GDB / MDB 复用统一格式转换引擎，共享严格预检、编码与双引擎 MDB 写入能力
    if fmt in ("shp", "gdb", "mdb"):
        from arclite.core.format_converter import ConversionOptions, convert_engine_layers

        rep = convert_engine_layers(
            engine,
            [layer_name],
            output_path,
            ConversionOptions(
                target_format=fmt,
                overwrite=overwrite,
                shp_encoding=shp_encoding,
                mdb_engine_mode=mdb_engine_mode,
                arcgis_python_path=arcgis_python_path,
            ),
            where_sql=eff_where,
            selected_fids=fids,
            progress_cb=progress_cb,
            token=token,
        )
        return rep.total_features

    if fmt == "xlsx":
        row_total = len(fids) if fids is not None else len(engine.query_fids(layer_name, eff_where))
        if row_total > _MAX_XLSX_ROWS:
            raise ValidationError(f"导出行数 ({row_total}) 超过 Excel 单表上限 ({_MAX_XLSX_ROWS})，请改用 CSV 格式。")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    headers = [f.name for f in info.fields]
    if include_geom_summary and fmt in ("xlsx", "csv"):
        headers += ["geom_area", "geom_length", "geom_wkt"]

    exported = 0
    if fmt == "csv":
        with output_path.open("w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.writer(fp)
            writer.writerow(headers)
            for batch in engine.iter_features(layer_name, eff_where, fids, include_geom=include_geom_summary, token=token):
                for fid, attrs, wkb, _ in batch:
                    row = list(attrs)
                    if include_geom_summary:
                        gi = extract_geometry_info(fid, wkb)
                        row.extend([gi.area, gi.length, gi.wkt_preview])
                    writer.writerow(row)
                    exported += 1
                    if progress_cb:
                        progress_cb(exported, info.feature_count, f"已导出 {exported} 行")
        return exported

    if fmt == "xlsx":
        wb = Workbook(write_only=True)
        ws = wb.create_sheet(layer_name[:31] or "Sheet1")
        ws.append(headers)
        for batch in engine.iter_features(layer_name, eff_where, fids, include_geom=include_geom_summary, token=token):
            for fid, attrs, wkb, _ in batch:
                row = [str(v) if isinstance(v, (bytes, bytearray)) else v for v in attrs]
                if include_geom_summary:
                    gi = extract_geometry_info(fid, wkb)
                    row.extend([gi.area, gi.length, gi.wkt_preview])
                ws.append(row)
                exported += 1
                if progress_cb:
                    progress_cb(exported, info.feature_count, f"已导出 {exported} 行")
        wb.save(str(output_path))
        return exported

    # Vector formats: geojson / gpkg
    ct: osr.CoordinateTransformation | None = None
    out_srs: osr.SpatialReference | None = None
    if fmt == "geojson":
        out_srs = osr.SpatialReference()
        out_srs.ImportFromEPSG(4326)
        out_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        if info.crs is None or not info.crs.wkt:
            if missing_crs_policy == MissingCrsPolicy.FAIL:
                raise ValidationError("当前图层缺失坐标系，无法自动重投影至 GeoJSON (WGS84)。")
        else:
            src_srs = osr.SpatialReference()
            src_srs.ImportFromWkt(info.crs.wkt)
            src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            if info.crs.epsg != 4326:
                ct = osr.CoordinateTransformation(src_srs, out_srs)
    elif info.crs and info.crs.wkt:
        out_srs = osr.SpatialReference()
        out_srs.ImportFromWkt(info.crs.wkt)
        out_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    if output_path.exists():
        output_path.unlink()
    drv = ogr.GetDriverByName("GeoJSON" if fmt == "geojson" else "GPKG")
    out_ds = drv.CreateDataSource(str(output_path))
    if out_ds is None:
        raise EngineError(f"无法创建导出文件: {output_path}")

    try:
        if fmt == "gpkg":
            gtype = _ogr_geom_type(info.geometry_kind, info.has_z, info.has_m)
        else:
            gtype = {
                GeometryKind.NONE: ogr.wkbNone,
                GeometryKind.POINT: ogr.wkbPoint,
                GeometryKind.MULTIPOINT: ogr.wkbMultiPoint,
                GeometryKind.LINESTRING: ogr.wkbLineString,
                GeometryKind.POLYGON: ogr.wkbPolygon,
            }.get(info.geometry_kind, ogr.wkbUnknown)
        out_lyr = out_ds.CreateLayer(info.name, out_srs, gtype)
        export_fields = [
            (i, f)
            for i, f in enumerate(info.fields)
            if f.name.lower() != info.fid_column.lower()
        ]
        for _, f in export_fields:
            ot, ost = map_logical_to_ogr(f.field_type)
            fd = ogr.FieldDefn(f.name, ot)
            if ost != ogr.OFSTNone:
                fd.SetSubType(ost)
            if f.field_type == LogicalFieldType.TEXT and f.width > 0:
                fd.SetWidth(f.width)
            out_lyr.CreateField(fd)

        odefn = out_lyr.GetLayerDefn()
        for batch in engine.iter_features(layer_name, eff_where, fids, include_geom=(gtype != ogr.wkbNone), token=token):
            for _, attrs, wkb, _ in batch:
                feat = ogr.Feature(odefn)
                for src_i, fspec in export_fields:
                    val = attrs[src_i]
                    if val is None or val == "<BLOB>":
                        feat.SetFieldNull(fspec.name)
                    else:
                        _set_ogr_field(feat, fspec.name, val, fspec)
                if wkb:
                    geom = ogr.CreateGeometryFromWkb(wkb)
                    if geom is not None:
                        if ct is not None:
                            geom.Transform(ct)
                        feat.SetGeometry(geom)
                out_lyr.CreateFeature(feat)
                exported += 1
        out_ds.FlushCache()
    finally:
        out_ds = None
    return exported
