"""Lossless 2D/Z/M MDB -> GDB/GPKG upgrader preserving datasets, CRS, aliases, and domains."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal

from osgeo import gdal, ogr, osr

from arclite.core.engine_base import BaseGeoEngine, CancellationToken
from arclite.core.engine_ogr import _set_ogr_field, map_logical_to_ogr
from arclite.core.errors import EngineError
from arclite.core.models import DomainSpec, DomainType, GeometryKind, LayerInfo, LogicalFieldType

gdal.UseExceptions()


@dataclass
class UpgradeReport:
    target_path: Path
    layers_migrated: int = 0
    total_features: int = 0
    domains_migrated: int = 0
    linearized_curve_counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _ogr_geom_type(kind: GeometryKind, has_z: bool, has_m: bool) -> int:
    base = {
        GeometryKind.NONE: ogr.wkbNone,
        GeometryKind.POINT: ogr.wkbPoint,
        GeometryKind.MULTIPOINT: ogr.wkbMultiPoint,
        GeometryKind.LINESTRING: ogr.wkbLineString,
        GeometryKind.POLYGON: ogr.wkbPolygon,
    }.get(kind, ogr.wkbUnknown)
    if base == ogr.wkbNone:
        return ogr.wkbNone
    if has_z:
        base = ogr.GT_SetZ(base)
    if has_m:
        base = ogr.GT_SetM(base)
    return base


def _add_domain_to_gdb(ds: gdal.Dataset, dom: DomainSpec) -> bool:
    if not hasattr(ds, "AddFieldDomain"):
        return False
    ogr_t, ogr_st = map_logical_to_ogr(dom.field_type)
    if dom.domain_type == DomainType.CODED and dom.coded_values is not None:
        odom = ogr.CreateCodedFieldDomain(dom.name, dom.name, ogr_t, ogr_st, dict(dom.coded_values))
        return bool(ds.AddFieldDomain(odom))
    if dom.domain_type == DomainType.RANGE:
        min_v = dom.min_value if dom.min_value is not None else -1e38
        max_v = dom.max_value if dom.max_value is not None else 1e38
        odom = ogr.CreateRangeFieldDomain(dom.name, dom.name, ogr_t, ogr_st, min_v, True, max_v, True)
        return bool(ds.AddFieldDomain(odom))
    return False


def upgrade_engine_to_target(
    source_engine: BaseGeoEngine,
    layer_names: list[str],
    target_path: Path,
    target_format: Literal["gdb", "gpkg"] = "gdb",
    overwrite: bool = False,
    progress_cb: Callable[[int, int, str], None] | None = None,
    token: CancellationToken | None = None,
) -> UpgradeReport:
    if target_path.exists():
        if not overwrite:
            raise EngineError(f"目标路径已存在: {target_path}")
        if target_path.is_dir():
            shutil.rmtree(target_path)
        else:
            target_path.unlink()

    drv_name = "OpenFileGDB" if target_format == "gdb" else "GPKG"
    drv = ogr.GetDriverByName(drv_name)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    out_ds = drv.CreateDataSource(str(target_path))
    if out_ds is None:
        raise EngineError(f"无法创建目标数据库: {target_path}")

    report = UpgradeReport(target_path=target_path)
    migrated_domains: set[str] = set()

    try:
        total_layers = max(1, len(layer_names))
        for l_idx, lname in enumerate(layer_names):
            if token is not None:
                token.check()
            if progress_cb:
                progress_cb(l_idx, total_layers, f"正在升级图层: {lname}")

            info: LayerInfo = source_engine.get_layer_info(lname)
            if target_format == "gdb":
                for dname, dom in info.domains.items():
                    if dname not in migrated_domains:
                        try:
                            if _add_domain_to_gdb(out_ds, dom):
                                migrated_domains.add(dname)
                                report.domains_migrated += 1
                            else:
                                report.warnings.append(f"值域 '{dname}' 未能写入目标 GDB")
                        except Exception as exc:
                            report.warnings.append(f"值域 '{dname}' 迁移失败: {exc}")

            srs = None
            if info.crs and info.crs.wkt:
                srs = osr.SpatialReference()
                srs.ImportFromWkt(info.crs.wkt)
                srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

            opts: list[str] = []
            if target_format == "gdb" and info.dataset_name:
                opts.append(f"FEATURE_DATASET={info.dataset_name}")

            geom_type = _ogr_geom_type(info.geometry_kind, info.has_z, info.has_m)
            out_lyr = out_ds.CreateLayer(info.name, srs, geom_type, options=opts)
            if out_lyr is None:
                raise EngineError(f"创建目标图层失败: {info.name}")

            # Filter out FID/Shape system columns when creating OGR user fields
            export_fields = [
                (idx, f)
                for idx, f in enumerate(info.fields)
                if f.name.lower() != info.fid_column.lower() and f.name.lower() not in ("shape", "geom", "geometry", "shape_length", "shape_area")
            ]
            for _, f in export_fields:
                ogr_t, ogr_st = map_logical_to_ogr(f.field_type)
                fd = ogr.FieldDefn(f.name, ogr_t)
                if ogr_st != ogr.OFSTNone:
                    fd.SetSubType(ogr_st)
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
            for batch in source_engine.iter_features(lname, include_geom=(info.geometry_kind != GeometryKind.NONE), token=token):
                for _, attrs, wkb, had_curves in batch:
                    if had_curves:
                        curve_cnt += 1
                    feat = ogr.Feature(odefn)
                    for src_idx, fspec in export_fields:
                        val = attrs[src_idx]
                        if val is None or val == "<BLOB>":
                            feat.SetFieldNull(fspec.name)
                        else:
                            _set_ogr_field(feat, fspec.name, val, fspec)
                    if wkb:
                        geom = ogr.CreateGeometryFromWkb(wkb)
                        if geom is not None:
                            feat.SetGeometry(geom)
                    out_lyr.CreateFeature(feat)
                    report.total_features += 1
            if curve_cnt > 0:
                report.linearized_curve_counts[lname] = curve_cnt
            report.layers_migrated += 1
        out_ds.FlushCache()
    finally:
        out_ds = None
    return report
