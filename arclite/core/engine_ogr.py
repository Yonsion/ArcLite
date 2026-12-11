"""GDAL/OGR unified data engine for .gdb, .gpkg, .shp, and .geojson."""

from __future__ import annotations

import datetime
import os
import struct
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Iterator

from osgeo import gdal, ogr, osr

from arclite.core.engine_base import BaseGeoEngine, CancellationToken
from arclite.core.errors import EngineError, PartialCommitError, ValidationError
from arclite.core.models import (
    CatalogNode,
    CommitResult,
    CrsInfo,
    DataSourceFormat,
    DomainSpec,
    DomainType,
    EditBatch,
    EngineCapabilities,
    FeaturePage,
    FieldSpec,
    GeometryInfo,
    GeometryKind,
    LayerInfo,
    LogicalFieldType,
)
from arclite.core.validator import is_system_field, validate_cell_value, validate_field_spec

gdal.UseExceptions()


def detect_ogr_format(path: str) -> DataSourceFormat:
    p = Path(path)
    suf = p.suffix.lower()
    if suf == ".gdb" or p.is_dir():
        return DataSourceFormat.GDB
    if suf == ".gpkg":
        return DataSourceFormat.GPKG
    if suf == ".shp":
        return DataSourceFormat.SHP
    if suf in (".geojson", ".json"):
        return DataSourceFormat.GEOJSON
    raise EngineError(f"Unsupported OGR format: {path}")


def _capabilities_for(fmt: DataSourceFormat) -> EngineCapabilities:
    if fmt == DataSourceFormat.GDB:
        return EngineCapabilities(
            has_feature_datasets=True,
            has_standalone_tables=True,
            read_aliases=True,
            read_domains=True,
            edit_attributes=True,
            delete_features=True,
            add_fields=True,
            delete_fields=True,
            alter_fields=True,
            edit_geometry=False,
            transactional_rollback=False,
            atomic_file_rewrite=False,
            sql_dialect="OGRSQL",
            reorder_fields=True,
        )
    if fmt == DataSourceFormat.GPKG:
        return EngineCapabilities(
            has_feature_datasets=False,
            has_standalone_tables=True,
            read_aliases=True,
            read_domains=False,
            edit_attributes=True,
            delete_features=True,
            add_fields=True,
            delete_fields=True,
            alter_fields=True,
            edit_geometry=False,
            transactional_rollback=True,
            atomic_file_rewrite=False,
            sql_dialect="SQLite",
            reorder_fields=True,
        )
    if fmt == DataSourceFormat.SHP:
        return EngineCapabilities(
            has_feature_datasets=False,
            has_standalone_tables=False,
            read_aliases=False,
            read_domains=False,
            edit_attributes=True,
            delete_features=True,
            add_fields=True,
            delete_fields=True,
            alter_fields=True,
            edit_geometry=False,
            transactional_rollback=False,
            atomic_file_rewrite=False,
            sql_dialect="OGRSQL",
            max_field_name_bytes=10,
            max_text_width=254,
            reorder_fields=True,
        )
    return EngineCapabilities(
        has_feature_datasets=False,
        has_standalone_tables=False,
        read_aliases=False,
        read_domains=False,
        edit_attributes=True,
        delete_features=True,
        add_fields=True,
        delete_fields=True,
        alter_fields=True,
        edit_geometry=False,
        transactional_rollback=True,
        atomic_file_rewrite=True,
        sql_dialect="OGRSQL",
        reorder_fields=True,
    )


def map_ogr_to_logical(ogr_type: int, ogr_subtype: int) -> LogicalFieldType:
    if ogr_type == ogr.OFTInteger:
        if ogr_subtype == ogr.OFSTInt16:
            return LogicalFieldType.SHORT
        return LogicalFieldType.LONG
    if ogr_type == ogr.OFTInteger64:
        return LogicalFieldType.BIGINT
    if ogr_type == ogr.OFTReal:
        if ogr_subtype == ogr.OFSTFloat32:
            return LogicalFieldType.FLOAT
        return LogicalFieldType.DOUBLE
    if ogr_type == ogr.OFTString:
        if ogr_subtype == getattr(ogr, "OFSTUUID", -1):
            return LogicalFieldType.GUID
        return LogicalFieldType.TEXT
    if ogr_type == ogr.OFTDate:
        return LogicalFieldType.DATE
    if ogr_type == ogr.OFTDateTime:
        return LogicalFieldType.DATETIME
    if ogr_type == ogr.OFTBinary:
        return LogicalFieldType.BLOB
    return LogicalFieldType.TEXT


def map_logical_to_ogr(field_type: LogicalFieldType) -> tuple[int, int]:
    mapping = {
        LogicalFieldType.SHORT: (ogr.OFTInteger, ogr.OFSTInt16),
        LogicalFieldType.LONG: (ogr.OFTInteger, ogr.OFSTNone),
        LogicalFieldType.BIGINT: (ogr.OFTInteger64, ogr.OFSTNone),
        LogicalFieldType.FLOAT: (ogr.OFTReal, ogr.OFSTFloat32),
        LogicalFieldType.DOUBLE: (ogr.OFTReal, ogr.OFSTNone),
        LogicalFieldType.TEXT: (ogr.OFTString, ogr.OFSTNone),
        LogicalFieldType.DATE: (ogr.OFTDate, ogr.OFSTNone),
        LogicalFieldType.DATETIME: (ogr.OFTDateTime, ogr.OFSTNone),
        LogicalFieldType.BLOB: (ogr.OFTBinary, ogr.OFSTNone),
        LogicalFieldType.GUID: (ogr.OFTString, getattr(ogr, "OFSTUUID", ogr.OFSTNone)),
    }
    return mapping[field_type]


def _geom_kind_from_ogr(wkb_type: int) -> GeometryKind:
    flat = ogr.GT_Flatten(wkb_type)
    if flat == ogr.wkbNone:
        return GeometryKind.NONE
    if flat == ogr.wkbPoint:
        return GeometryKind.POINT
    if flat == ogr.wkbMultiPoint:
        return GeometryKind.MULTIPOINT
    if flat in (ogr.wkbLineString, ogr.wkbMultiLineString, ogr.wkbCircularString, ogr.wkbCompoundCurve, ogr.wkbMultiCurve):
        return GeometryKind.LINESTRING
    if flat in (ogr.wkbPolygon, ogr.wkbMultiPolygon, ogr.wkbCurvePolygon, ogr.wkbMultiSurface):
        return GeometryKind.POLYGON
    return GeometryKind.UNKNOWN


def _build_crs_info(srs: osr.SpatialReference | None) -> CrsInfo | None:
    if srs is None:
        return None
    try:
        srs_copy = srs.Clone()
        srs_copy.AutoIdentifyEPSG()
    except Exception:
        srs_copy = srs
    epsg_str = srs_copy.GetAuthorityCode(None)
    epsg = int(epsg_str) if epsg_str and epsg_str.isdigit() else None
    is_proj = bool(srs_copy.IsProjected())
    unit = srs_copy.GetLinearUnitsName() if is_proj else srs_copy.GetAngularUnitsName()
    return CrsInfo(
        name=srs_copy.GetName() or "Unknown CRS",
        epsg=epsg,
        wkt=srs_copy.ExportToWkt() or "",
        is_projected=is_proj,
        unit_name=unit or "",
    )


def _format_feature_value(feat: ogr.Feature, field_idx: int, spec: FieldSpec) -> Any:
    if not feat.IsFieldSetAndNotNull(field_idx):
        return None
    if spec.field_type == LogicalFieldType.BLOB:
        return "<BLOB>"
    val = feat.GetField(field_idx)
    if spec.field_type == LogicalFieldType.DATE and isinstance(val, str):
        return val[:10]
    return val


def _set_ogr_field(feat: ogr.Feature, field_name: str, value: Any, spec: FieldSpec) -> None:
    if value is None:
        feat.SetFieldNull(field_name)
        return
    if spec.field_type == LogicalFieldType.DATE and isinstance(value, (datetime.date, datetime.datetime)):
        feat.SetField(field_name, value.year, value.month, value.day, 0, 0, 0, 0)
    elif spec.field_type == LogicalFieldType.DATETIME and isinstance(value, datetime.datetime):
        feat.SetField(field_name, value.year, value.month, value.day, value.hour, value.minute, value.second, 0)
    else:
        feat.SetField(field_name, value)


def _count_vertices(geom: ogr.Geometry) -> tuple[int, int]:
    gtype = ogr.GT_Flatten(geom.GetGeometryType())
    if gtype == ogr.wkbPoint:
        return 1, 1
    if geom.GetGeometryCount() == 0:
        return 1, geom.GetPointCount()
    parts = 0
    verts = 0
    for i in range(geom.GetGeometryCount()):
        p_cnt, v_cnt = _count_vertices(geom.GetGeometryRef(i))
        parts += p_cnt
        verts += v_cnt
    return max(1, parts), verts


class OgrEngine(BaseGeoEngine):
    """Unified GDAL/OGR engine for .gdb, .gpkg, .shp, and .geojson."""

    def __init__(self, path: str, datasource_id: str, fmt: DataSourceFormat | None = None) -> None:
        super().__init__(path, datasource_id)
        self.format = fmt or detect_ogr_format(path)
        self.capabilities = _capabilities_for(self.format)
        self._ds: gdal.Dataset | None = None
        self._dataset_map: dict[str, str] = {}

    @property
    def is_large_geojson(self) -> bool:
        if self.format != DataSourceFormat.GEOJSON:
            return False
        try:
            return Path(self.path).stat().st_size > 50 * 1024 * 1024
        except OSError:
            return False

    def open(self) -> None:
        if self._ds is not None:
            return
        flags = gdal.OF_VECTOR | (gdal.OF_READONLY if self.format == DataSourceFormat.GEOJSON else gdal.OF_UPDATE)
        open_opts: list[str] = []
        if self.format == DataSourceFormat.SHP:
            cpg_path = Path(self.path).with_suffix(".cpg")
            if not cpg_path.exists():
                open_opts = [self._detect_shp_encoding_option()]
        try:
            self._ds = gdal.OpenEx(self.path, flags, open_options=open_opts)
        except Exception as exc:
            if flags & gdal.OF_UPDATE:
                self._ds = gdal.OpenEx(self.path, gdal.OF_VECTOR | gdal.OF_READONLY, open_options=open_opts)
                self.capabilities = replace(
                    self.capabilities,
                    edit_attributes=False,
                    delete_features=False,
                    add_fields=False,
                    delete_fields=False,
                    alter_fields=False,
                )
            else:
                raise EngineError(f"Failed to open {self.path}: {exc}") from exc
        if self._ds is None:
            raise EngineError(f"GDAL returned null dataset for {self.path}")
        self._refresh_dataset_map()

    def _detect_shp_encoding_option(self) -> str:
        dbf = Path(self.path).with_suffix(".dbf")
        if dbf.exists():
            raw = dbf.read_bytes()
            header_len = struct.unpack_from("<H", raw, 8)[0] if len(raw) >= 10 else 32
            payload = raw[header_len : header_len + 65536]
            # Trim up to 3 trailing incomplete UTF-8 continuation bytes
            for trim in range(4):
                chunk = payload[: len(payload) - trim] if trim else payload
                try:
                    chunk.decode("utf-8")
                    return "ENCODING=UTF-8"
                except UnicodeDecodeError:
                    continue
            return "ENCODING=GB18030"
        return "ENCODING=UTF-8"

    def close(self) -> None:
        if self._ds is not None:
            try:
                self._ds.FlushCache()
            except Exception:
                pass
            self._ds = None

    def _require_ds(self) -> gdal.Dataset:
        if self._ds is None:
            self.open()
        assert self._ds is not None
        return self._ds

    def _require_layer(self, layer_name: str) -> ogr.Layer:
        ds = self._require_ds()
        lyr = ds.GetLayerByName(layer_name)
        if lyr is None:
            raise EngineError(f"Layer '{layer_name}' not found in {self.path}")
        return lyr

    def _refresh_dataset_map(self) -> None:
        self._dataset_map.clear()
        ds = self._require_ds()
        if self.format != DataSourceFormat.GDB:
            return
        try:
            rg = ds.GetRootGroup()
            if rg is None:
                return
            for grp_name in rg.GetGroupNames():
                sub = rg.OpenGroup(grp_name)
                if sub is not None:
                    for lyr_name in sub.GetVectorLayerNames():
                        self._dataset_map[lyr_name] = grp_name
        except Exception:
            pass

    def get_catalog(self) -> CatalogNode:
        ds = self._require_ds()
        root = CatalogNode(
            node_id=self.datasource_id,
            label=Path(self.path).name,
            kind="datasource",
        )
        dataset_nodes: dict[str, CatalogNode] = {}
        for idx in range(ds.GetLayerCount()):
            lyr = ds.GetLayer(idx)
            if lyr is None:
                continue
            name = lyr.GetName()
            gkind = _geom_kind_from_ogr(lyr.GetGeomType())
            node_kind = "table" if gkind == GeometryKind.NONE else "layer"
            node = CatalogNode(
                node_id=f"{self.datasource_id}::{name}",
                label=name,
                kind=node_kind,
                layer_name=name,
                geometry_kind=gkind,
            )
            ds_name = self._dataset_map.get(name)
            if ds_name:
                if ds_name not in dataset_nodes:
                    dnode = CatalogNode(
                        node_id=f"{self.datasource_id}::ds::{ds_name}",
                        label=ds_name,
                        kind="dataset",
                    )
                    dataset_nodes[ds_name] = dnode
                    root.children.append(dnode)
                dataset_nodes[ds_name].children.append(node)
            else:
                root.children.append(node)
        return root

    def get_layer_info(self, layer_name: str) -> LayerInfo:
        ds = self._require_ds()
        lyr = self._require_layer(layer_name)
        defn = lyr.GetLayerDefn()
        fid_col = lyr.GetFIDColumn() or "FID"
        geom_col = lyr.GetGeometryColumn() or None
        wkb_type = lyr.GetGeomType()
        gkind = _geom_kind_from_ogr(wkb_type)
        has_z = bool(ogr.GT_HasZ(wkb_type))
        has_m = bool(ogr.GT_HasM(wkb_type))

        fields: list[FieldSpec] = []
        ogr_names = [defn.GetFieldDefn(i).GetName() for i in range(defn.GetFieldCount())]
        if fid_col.lower() not in {n.lower() for n in ogr_names}:
            fields.append(
                FieldSpec(
                    name=fid_col,
                    field_type=LogicalFieldType.LONG,
                    alias=fid_col,
                    nullable=False,
                    is_system=True,
                )
            )

        domains: dict[str, DomainSpec] = {}
        for i in range(defn.GetFieldCount()):
            fd = defn.GetFieldDefn(i)
            fname = fd.GetName()
            ltype = map_ogr_to_logical(fd.GetType(), fd.GetSubType())
            alias = fd.GetAlternativeName() if hasattr(fd, "GetAlternativeName") else ""
            dom_name = fd.GetDomainName() if hasattr(fd, "GetDomainName") else ""
            if dom_name and dom_name not in domains:
                dom_spec = self._read_ogr_domain(ds, dom_name, ltype)
                if dom_spec is not None:
                    domains[dom_name] = dom_spec
            fields.append(
                FieldSpec(
                    name=fname,
                    field_type=ltype,
                    alias=alias or "",
                    width=fd.GetWidth(),
                    precision=fd.GetPrecision(),
                    nullable=bool(fd.IsNullable()),
                    default_value=fd.GetDefault(),
                    is_system=is_system_field(fname),
                    domain_name=dom_name or None,
                )
            )

        extent: tuple[float, float, float, float] | None = None
        if gkind != GeometryKind.NONE:
            try:
                minx, maxx, miny, maxy = lyr.GetExtent(force=False)
                extent = (float(minx), float(miny), float(maxx), float(maxy))
            except Exception:
                try:
                    minx, maxx, miny, maxy = lyr.GetExtent(force=True)
                    extent = (float(minx), float(miny), float(maxx), float(maxy))
                except Exception:
                    extent = None

        return LayerInfo(
            datasource_id=self.datasource_id,
            name=layer_name,
            alias=layer_name,
            dataset_name=self._dataset_map.get(layer_name),
            geometry_kind=gkind,
            has_z=has_z,
            has_m=has_m,
            feature_count=lyr.GetFeatureCount(),
            fid_column=fid_col,
            geom_column=geom_col,
            extent=extent,
            crs=_build_crs_info(lyr.GetSpatialRef()),
            fields=fields,
            domains=domains,
            capabilities=self.capabilities,
        )

    def _read_ogr_domain(
        self, ds: gdal.Dataset, dom_name: str, fallback_type: LogicalFieldType
    ) -> DomainSpec | None:
        if not hasattr(ds, "GetFieldDomain"):
            return None
        try:
            dom = ds.GetFieldDomain(dom_name)
        except Exception:
            return None
        if dom is None:
            return None
        dtype = dom.GetDomainType()
        ltype = map_ogr_to_logical(dom.GetFieldType(), dom.GetFieldSubType()) if hasattr(dom, "GetFieldType") else fallback_type
        if dtype == ogr.OFDT_CODED:
            return DomainSpec(
                name=dom_name,
                domain_type=DomainType.CODED,
                field_type=ltype,
                coded_values=dict(dom.GetEnumeration()),
            )
        if dtype == ogr.OFDT_RANGE:
            return DomainSpec(
                name=dom_name,
                domain_type=DomainType.RANGE,
                field_type=ltype,
                min_value=dom.GetMinAsDouble(),
                max_value=dom.GetMaxAsDouble(),
            )
        return None

    def query_fids(self, layer_name: str, where_sql: str | None = None) -> list[int]:
        lyr = self._require_layer(layer_name)
        try:
            if where_sql and where_sql.strip():
                lyr.SetAttributeFilter(where_sql.strip())
            else:
                lyr.SetAttributeFilter(None)
            lyr.ResetReading()
            return [feat.GetFID() for feat in lyr]
        except Exception as exc:
            raise ValidationError(f"SQL 筛选执行失败: {exc}") from exc
        finally:
            lyr.SetAttributeFilter(None)

    def fetch_page(self, layer_name: str, fids: list[int]) -> FeaturePage:
        info = self.get_layer_info(layer_name)
        lyr = self._require_layer(layer_name)
        defn = lyr.GetLayerDefn()
        ogr_index = {defn.GetFieldDefn(i).GetName(): i for i in range(defn.GetFieldCount())}
        rows: list[list[Any]] = []
        valid_fids: list[int] = []
        for fid in fids:
            feat = lyr.GetFeature(fid)
            if feat is None:
                continue
            valid_fids.append(fid)
            row: list[Any] = []
            for fspec in info.fields:
                if fspec.name == info.fid_column and fspec.name not in ogr_index:
                    row.append(fid)
                else:
                    idx = ogr_index[fspec.name]
                    row.append(_format_feature_value(feat, idx, fspec))
            rows.append(row)
        return FeaturePage(fids=valid_fids, rows=rows)

    def iter_geometries(
        self,
        layer_name: str,
        where_sql: str | None = None,
        token: CancellationToken | None = None,
        batch_size: int = 2000,
    ) -> Iterator[list[tuple[int, bytes | None]]]:
        lyr = self._require_layer(layer_name)
        batch: list[tuple[int, bytes | None]] = []
        try:
            lyr.SetAttributeFilter(where_sql.strip() if where_sql and where_sql.strip() else None)
            lyr.ResetReading()
            for feat in lyr:
                if token is not None:
                    token.check()
                geom = feat.GetGeometryRef()
                wkb = bytes(geom.ExportToWkb(ogr.wkbNDR)) if geom is not None else None
                batch.append((feat.GetFID(), wkb))
                if len(batch) >= batch_size:
                    yield batch
                    batch = []
            if batch:
                yield batch
        finally:
            lyr.SetAttributeFilter(None)

    def iter_features(
        self,
        layer_name: str,
        where_sql: str | None = None,
        fids: list[int] | None = None,
        include_geom: bool = True,
        token: CancellationToken | None = None,
        batch_size: int = 2000,
    ) -> Iterator[list[tuple[int, list[Any], bytes | None, bool]]]:
        info = self.get_layer_info(layer_name)
        lyr = self._require_layer(layer_name)
        defn = lyr.GetLayerDefn()
        ogr_index = {defn.GetFieldDefn(i).GetName(): i for i in range(defn.GetFieldCount())}

        def _extract(feat: ogr.Feature) -> tuple[int, list[Any], bytes | None, bool]:
            fid = feat.GetFID()
            vals: list[Any] = []
            for fspec in info.fields:
                if fspec.name == info.fid_column and fspec.name not in ogr_index:
                    vals.append(fid)
                else:
                    vals.append(_format_feature_value(feat, ogr_index[fspec.name], fspec))
            wkb: bytes | None = None
            if include_geom:
                geom = feat.GetGeometryRef()
                if geom is not None:
                    wkb = bytes(geom.ExportToWkb(ogr.wkbNDR))
            return (fid, vals, wkb, False)

        batch: list[tuple[int, list[Any], bytes | None, bool]] = []
        if fids is not None:
            for fid in fids:
                if token is not None:
                    token.check()
                feat = lyr.GetFeature(fid)
                if feat is None:
                    continue
                batch.append(_extract(feat))
                if len(batch) >= batch_size:
                    yield batch
                    batch = []
            if batch:
                yield batch
            return

        try:
            lyr.SetAttributeFilter(where_sql.strip() if where_sql and where_sql.strip() else None)
            lyr.ResetReading()
            for feat in lyr:
                if token is not None:
                    token.check()
                batch.append(_extract(feat))
                if len(batch) >= batch_size:
                    yield batch
                    batch = []
            if batch:
                yield batch
        finally:
            lyr.SetAttributeFilter(None)

    def get_feature_detail(self, layer_name: str, fid: int) -> tuple[GeometryInfo | None, dict[str, Any]]:
        info = self.get_layer_info(layer_name)
        lyr = self._require_layer(layer_name)
        feat = lyr.GetFeature(fid)
        if feat is None:
            raise EngineError(f"Feature OID {fid} not found in {layer_name}")
        defn = lyr.GetLayerDefn()
        ogr_index = {defn.GetFieldDefn(i).GetName(): i for i in range(defn.GetFieldCount())}
        attrs: dict[str, Any] = {}
        for fspec in info.fields:
            if fspec.name == info.fid_column and fspec.name not in ogr_index:
                attrs[fspec.name] = fid
            else:
                attrs[fspec.name] = _format_feature_value(feat, ogr_index[fspec.name], fspec)

        geom = feat.GetGeometryRef()
        if geom is None:
            return None, attrs
        parts, verts = _count_vertices(geom)
        minx, maxx, miny, maxy = geom.GetEnvelope()
        flat = ogr.GT_Flatten(geom.GetGeometryType())
        area = float(geom.GetArea()) if flat in (ogr.wkbPolygon, ogr.wkbMultiPolygon) else None
        length = float(geom.Length()) if flat != ogr.wkbPoint else None
        wkt = geom.ExportToWkt()
        ginfo = GeometryInfo(
            fid=fid,
            geom_type=geom.GetGeometryName(),
            has_z=bool(geom.Is3D()),
            has_m=bool(geom.IsMeasured()),
            part_count=parts,
            vertex_count=verts,
            area=area,
            length=length,
            bbox=(float(minx), float(miny), float(maxx), float(maxy)),
            wkt_preview=wkt[:500] + ("..." if len(wkt) > 500 else ""),
        )
        return ginfo, attrs

    def _prevalidate_batch(self, info: LayerInfo, batch: EditBatch) -> dict[str, FieldSpec]:
        field_map = {f.name: f for f in info.fields}
        for fid, changes in batch.updates.items():
            for fname, val in changes.items():
                if fname not in field_map:
                    raise ValidationError(f"未知字段: {fname}")
                fspec = field_map[fname]
                dom = info.domains.get(fspec.domain_name) if fspec.domain_name else None
                ok, coerced, msg = validate_cell_value(val, fspec, dom)
                if not ok:
                    raise ValidationError(f"OID {fid} 字段 {fname}: {msg}")
                changes[fname] = coerced
        return field_map

    def commit_edits(self, layer_name: str, batch: EditBatch) -> CommitResult:
        info = self.get_layer_info(layer_name)
        field_map = self._prevalidate_batch(info, batch)

        if self.format == DataSourceFormat.GEOJSON:
            return self._commit_geojson_atomic(layer_name, info, field_map, batch)

        ds = self._require_ds()
        lyr = self._require_layer(layer_name)
        if self.capabilities.transactional_rollback:
            ds.StartTransaction()
            try:
                res = self._apply_edits_sequential(lyr, field_map, batch, transactional=True)
                ds.CommitTransaction()
                return res
            except Exception as exc:
                try:
                    ds.RollbackTransaction()
                except Exception:
                    pass
                raise EngineError(f"事务提交失败已回滚: {exc}") from exc

        res = self._apply_edits_sequential(lyr, field_map, batch, transactional=False)
        if self.format == DataSourceFormat.SHP and batch.deletes:
            ds.ExecuteSQL(f"REPACK {layer_name}")
        ds.FlushCache()
        return res

    def _apply_edits_sequential(
        self,
        lyr: ogr.Layer,
        field_map: dict[str, FieldSpec],
        batch: EditBatch,
        transactional: bool,
    ) -> CommitResult:
        committed_fids: list[int] = []
        delete_set = set(batch.deletes)
        updates_count = 0
        deletes_count = 0

        for fid, changes in batch.updates.items():
            if fid in delete_set:
                continue
            try:
                feat = lyr.GetFeature(fid)
                if feat is None:
                    raise EngineError(f"OID {fid} 不存在或已被删除")
                for fname, val in changes.items():
                    _set_ogr_field(feat, fname, val, field_map[fname])
                err = lyr.SetFeature(feat)
                if err != 0:
                    raise EngineError(f"OGR SetFeature error code {err}")
                committed_fids.append(fid)
                updates_count += 1
            except Exception as exc:
                if transactional:
                    raise
                raise PartialCommitError(committed_fids, fid, str(exc)) from exc

        for fid in batch.deletes:
            try:
                err = lyr.DeleteFeature(fid)
                if err != 0:
                    raise EngineError(f"OGR DeleteFeature error code {err}")
                committed_fids.append(fid)
                deletes_count += 1
            except Exception as exc:
                if transactional:
                    raise
                raise PartialCommitError(committed_fids, fid, str(exc)) from exc

        return CommitResult(committed_updates=updates_count, committed_deletes=deletes_count)

    def _rewrite_geojson_atomic(
        self,
        layer_name: str,
        mutator: Callable[[ogr.Layer, ogr.Layer], None],
    ) -> None:
        src_path = Path(self.path)
        tmp_path = src_path.with_name(f".{src_path.stem}.arclite.tmp{src_path.suffix}")
        if tmp_path.exists():
            tmp_path.unlink()
        try:
            src_ds = self._require_ds()
            src_lyr = src_ds.GetLayerByName(layer_name)
            if src_lyr is None:
                raise EngineError(f"Layer {layer_name} not found")
            drv = ogr.GetDriverByName("GeoJSON")
            out_ds = drv.CreateDataSource(str(tmp_path))
            out_lyr = out_ds.CreateLayer(
                src_lyr.GetName(),
                src_lyr.GetSpatialRef(),
                src_lyr.GetGeomType(),
            )
            mutator(src_lyr, out_lyr)
            out_lyr = None
            out_ds.FlushCache()
            out_ds = None
            src_lyr = None
            src_ds = None
            self.close()
            os.replace(str(tmp_path), str(src_path))
        except Exception as exc:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            if self._ds is None:
                try:
                    self.open()
                except Exception:
                    pass
            raise EngineError(f"GeoJSON 原子重写失败，原文件未受影响: {exc}") from exc
        self.open()

    def _commit_geojson_atomic(
        self,
        layer_name: str,
        info: LayerInfo,
        field_map: dict[str, FieldSpec],
        batch: EditBatch,
    ) -> CommitResult:
        del_set = set(batch.deletes)

        def _copy_and_mutate(src_lyr: ogr.Layer, out_lyr: ogr.Layer) -> None:
            sdefn = src_lyr.GetLayerDefn()
            for i in range(sdefn.GetFieldCount()):
                out_lyr.CreateField(sdefn.GetFieldDefn(i))
            odefn = out_lyr.GetLayerDefn()
            src_lyr.ResetReading()
            for sfeat in src_lyr:
                fid = sfeat.GetFID()
                if fid in del_set:
                    continue
                dfeat = ogr.Feature(odefn)
                dfeat.SetFrom(sfeat)
                if fid in batch.updates:
                    for fname, val in batch.updates[fid].items():
                        _set_ogr_field(dfeat, fname, val, field_map[fname])
                out_lyr.CreateFeature(dfeat)

        self._rewrite_geojson_atomic(layer_name, _copy_and_mutate)
        return CommitResult(
            committed_updates=len([k for k in batch.updates if k not in del_set]),
            committed_deletes=len(del_set),
        )

    def _build_ogr_field_defn(self, spec: FieldSpec, *, preserve_zero_width: bool = False) -> ogr.FieldDefn:
        """根据逻辑字段定义构造 GDAL/OGR 的 FieldDefn 对象。

        参数：
            spec (FieldSpec): 逻辑字段定义。
            preserve_zero_width (bool): 为 True 时保留文本字段 width=0（不限长度），不自动回填 50。

        返回：
            ogr.FieldDefn: 构造完成的 OGR 字段定义对象。
        """
        ogr_t, ogr_st = map_logical_to_ogr(spec.field_type)
        fd = ogr.FieldDefn(spec.name, ogr_t)
        if ogr_st != ogr.OFSTNone:
            fd.SetSubType(ogr_st)
        if spec.field_type == LogicalFieldType.TEXT:
            if spec.width > 0:
                fd.SetWidth(spec.width)
            elif not preserve_zero_width:
                fd.SetWidth(50)
        elif spec.width > 0:
            fd.SetWidth(spec.width)
        if spec.precision > 0:
            fd.SetPrecision(spec.precision)
        fd.SetNullable(1 if spec.nullable else 0)
        if self.capabilities.read_aliases and hasattr(fd, "SetAlternativeName"):
            fd.SetAlternativeName(spec.alias or "")
        return fd

    def add_fields(self, layer_name: str, fields: list[FieldSpec], insert_after: str | None = None) -> None:
        info = self.get_layer_info(layer_name)
        existing = {f.name for f in info.fields}
        for spec in fields:
            errs = validate_field_spec(spec, existing, self.capabilities)
            if errs:
                raise ValidationError("\n".join(errs))
            existing.add(spec.name)

        if self.format == DataSourceFormat.GEOJSON:
            def _add_gj(src_lyr: ogr.Layer, out_lyr: ogr.Layer) -> None:
                sdefn = src_lyr.GetLayerDefn()
                fid_col = src_lyr.GetFIDColumn() or "FID"
                inserted = False
                if insert_after and insert_after.lower() == fid_col.lower():
                    for spec in fields:
                        out_lyr.CreateField(self._build_ogr_field_defn(spec))
                    inserted = True
                for i in range(sdefn.GetFieldCount()):
                    fd = sdefn.GetFieldDefn(i)
                    out_lyr.CreateField(fd)
                    if not inserted and insert_after and fd.GetName().lower() == insert_after.lower():
                        for spec in fields:
                            out_lyr.CreateField(self._build_ogr_field_defn(spec))
                        inserted = True
                if not inserted:
                    for spec in fields:
                        out_lyr.CreateField(self._build_ogr_field_defn(spec))

                odefn = out_lyr.GetLayerDefn()
                src_lyr.ResetReading()
                for sfeat in src_lyr:
                    dfeat = ogr.Feature(odefn)
                    dfeat.SetFrom(sfeat)
                    for spec in fields:
                        dfeat.SetFieldNull(spec.name)
                    out_lyr.CreateFeature(dfeat)

            self._rewrite_geojson_atomic(layer_name, _add_gj)
            return

        ds = self._require_ds()
        lyr = self._require_layer(layer_name)
        if insert_after is None:
            for spec in fields:
                err = lyr.CreateField(self._build_ogr_field_defn(spec))
                if err != 0:
                    raise EngineError(f"创建字段 '{spec.name}' 失败 (OGR code {err})")
            ds.FlushCache()
            return

        if lyr.TestCapability(ogr.OLCReorderFields):
            defn = lyr.GetLayerDefn()
            fid_col = lyr.GetFIDColumn() or "FID"
            if insert_after.lower() == fid_col.lower() and defn.GetFieldIndex(insert_after) < 0:
                target_idx = 0
            else:
                pos = defn.GetFieldIndex(insert_after)
                if pos < 0:
                    raise ValidationError(f"未找到目标参考字段 '{insert_after}'")
                target_idx = pos + 1
            for spec in fields:
                err = lyr.CreateField(self._build_ogr_field_defn(spec))
                if err != 0:
                    raise EngineError(f"创建字段 '{spec.name}' 失败 (OGR code {err})")
                new_idx = lyr.GetLayerDefn().GetFieldCount() - 1
                if target_idx < new_idx:
                    rc = lyr.ReorderField(new_idx, target_idx)
                    if rc != 0:
                        raise EngineError(f"调整字段 '{spec.name}' 顺序失败 (OGR code {rc})")
                target_idx += 1
            ds.FlushCache()
            return

        # OpenFileGDB lacks OLCReorderFields: safely rebuild layer via temp layer + Rename
        self._gdb_insert_fields_rebuild(ds, lyr, layer_name, fields, insert_after)

    def _gdb_insert_fields_rebuild(
        self,
        ds: gdal.Dataset,
        src_lyr: ogr.Layer,
        layer_name: str,
        fields: list[FieldSpec],
        insert_after: str,
    ) -> None:
        sdefn = src_lyr.GetLayerDefn()
        fid_col = src_lyr.GetFIDColumn() or "OBJECTID"
        if insert_after.lower() == fid_col.lower() and sdefn.GetFieldIndex(insert_after) < 0:
            insert_pos = 0
        else:
            pos = sdefn.GetFieldIndex(insert_after)
            if pos < 0:
                raise ValidationError(f"未找到目标参考字段 '{insert_after}'")
            insert_pos = pos + 1

        tmp_name = f"{layer_name}__arclite_reord"
        for i in range(ds.GetLayerCount()):
            if ds.GetLayer(i).GetName() == tmp_name:
                ds.DeleteLayer(i)
                break

        opts: list[str] = []
        ds_name = self._dataset_map.get(layer_name)
        if ds_name:
            opts.append(f"FEATURE_DATASET={ds_name}")

        tmp_lyr = ds.CreateLayer(tmp_name, src_lyr.GetSpatialRef(), src_lyr.GetGeomType(), options=opts)
        if tmp_lyr is None:
            raise EngineError("创建临时重建图层失败，未修改原图层。")
        try:
            for i in range(sdefn.GetFieldCount()):
                if i == insert_pos:
                    for spec in fields:
                        tmp_lyr.CreateField(self._build_ogr_field_defn(spec))
                tmp_lyr.CreateField(sdefn.GetFieldDefn(i))
            if insert_pos >= sdefn.GetFieldCount():
                for spec in fields:
                    tmp_lyr.CreateField(self._build_ogr_field_defn(spec))

            odefn = tmp_lyr.GetLayerDefn()
            src_lyr.ResetReading()
            src_count = src_lyr.GetFeatureCount()
            copied = 0
            for sfeat in src_lyr:
                dfeat = ogr.Feature(odefn)
                dfeat.SetFrom(sfeat)
                if sfeat.GetFID() > 0:
                    dfeat.SetFID(sfeat.GetFID())
                tmp_lyr.CreateFeature(dfeat)
                copied += 1
            if src_count >= 0 and copied != src_count:
                raise EngineError(f"重建校验要素数不匹配 ({copied} != {src_count})，已中止替换。")

            src_lyr = None
            src_idx = next(i for i in range(ds.GetLayerCount()) if ds.GetLayer(i).GetName() == layer_name)
            ds.DeleteLayer(src_idx)
            rc = tmp_lyr.Rename(layer_name)
            if rc != 0:
                raise EngineError(f"重命名重建图层失败 (OGR code {rc})")
            tmp_lyr = None
            ds.FlushCache()
            ds = None
            self.close()
            self.open()
        except Exception:
            try:
                for i in range(ds.GetLayerCount()):
                    if ds.GetLayer(i).GetName() == tmp_name:
                        ds.DeleteLayer(i)
                        break
            except Exception:
                pass
            raise

    def delete_fields(self, layer_name: str, field_names: list[str]) -> None:
        info = self.get_layer_info(layer_name)
        fmap = {f.name: f for f in info.fields}
        for name in field_names:
            if name not in fmap:
                raise ValidationError(f"字段 '{name}' 不存在。")
            if fmap[name].is_system or is_system_field(name):
                raise ValidationError(f"系统字段 '{name}' 禁止删除。")

        if self.format == DataSourceFormat.GEOJSON:
            del_set = set(field_names)

            def _del_gj(src_lyr: ogr.Layer, out_lyr: ogr.Layer) -> None:
                sdefn = src_lyr.GetLayerDefn()
                for i in range(sdefn.GetFieldCount()):
                    fd = sdefn.GetFieldDefn(i)
                    if fd.GetName() not in del_set:
                        out_lyr.CreateField(fd)
                odefn = out_lyr.GetLayerDefn()
                src_lyr.ResetReading()
                for sfeat in src_lyr:
                    dfeat = ogr.Feature(odefn)
                    dfeat.SetGeometry(sfeat.GetGeometryRef())
                    for j in range(odefn.GetFieldCount()):
                        fn = odefn.GetFieldDefn(j).GetName()
                        idx = sdefn.GetFieldIndex(fn)
                        if idx >= 0 and sfeat.IsFieldSetAndNotNull(idx):
                            dfeat.SetField(fn, sfeat.GetField(idx))
                    out_lyr.CreateFeature(dfeat)

            self._rewrite_geojson_atomic(layer_name, _del_gj)
            return

        ds = self._require_ds()
        lyr = self._require_layer(layer_name)
        defn = lyr.GetLayerDefn()
        indices = sorted([defn.GetFieldIndex(n) for n in field_names], reverse=True)
        for idx in indices:
            if idx < 0:
                continue
            err = lyr.DeleteField(idx)
            if err != 0:
                raise EngineError(f"删除字段失败 (OGR code {err})")
        ds.FlushCache()

    def alter_field(self, layer_name: str, old_name: str, new_spec: FieldSpec) -> None:
        """修改指定图层的字段定义（名称、别名、宽度、精度、可空性）。

        参数：
            layer_name (str): 目标图层名称。
            old_name (str): 原字段名称。
            new_spec (FieldSpec): 修改后的字段定义。

        返回：
            None
        """
        info = self.get_layer_info(layer_name)
        fmap = {f.name: f for f in info.fields}
        if old_name not in fmap:
            raise ValidationError(f"字段 '{old_name}' 不存在。")
        old_spec = fmap[old_name]
        if old_spec.is_system or is_system_field(old_name):
            raise ValidationError(f"系统字段 '{old_name}' 禁止修改。")
        others = {f.name for f in info.fields if f.name.lower() != old_name.lower()}
        errs = validate_field_spec(new_spec, others, self.capabilities, unchanged_name=old_name)
        if errs:
            raise ValidationError("\n".join(errs))

        old_alias = old_spec.alias or ""
        new_alias = new_spec.alias or ""
        if not self.capabilities.read_aliases and new_alias != old_alias:
            raise ValidationError("当前格式不支持设置或修改字段别名，如需维护别名请导出为 GDB 或 GPKG。")

        if self.format == DataSourceFormat.GEOJSON:
            def _alt_gj(src_lyr: ogr.Layer, out_lyr: ogr.Layer) -> None:
                sdefn = src_lyr.GetLayerDefn()
                for i in range(sdefn.GetFieldCount()):
                    fd = sdefn.GetFieldDefn(i)
                    if fd.GetName() == old_name:
                        out_lyr.CreateField(self._build_ogr_field_defn(new_spec, preserve_zero_width=True))
                    else:
                        out_lyr.CreateField(fd)
                odefn = out_lyr.GetLayerDefn()
                src_lyr.ResetReading()
                for sfeat in src_lyr:
                    dfeat = ogr.Feature(odefn)
                    dfeat.SetGeometry(sfeat.GetGeometryRef())
                    for j in range(sdefn.GetFieldCount()):
                        sfn = sdefn.GetFieldDefn(j).GetName()
                        target_fn = new_spec.name if sfn == old_name else sfn
                        if sfeat.IsFieldSetAndNotNull(j):
                            dfeat.SetField(target_fn, sfeat.GetField(j))
                    out_lyr.CreateFeature(dfeat)

            self._rewrite_geojson_atomic(layer_name, _alt_gj)
            return

        ds = self._require_ds()
        lyr = self._require_layer(layer_name)
        defn = lyr.GetLayerDefn()
        idx = defn.GetFieldIndex(old_name)

        # 仅按实际变更的属性组合 OGR ALTER 标志，避免修改别名时误改宽度或触发不必要的表重建
        flags = 0
        if new_spec.name != old_spec.name:
            flags |= ogr.ALTER_NAME_FLAG
        width_prec_changed = (
            new_spec.width != old_spec.width or new_spec.precision != old_spec.precision
        )
        if width_prec_changed:
            flags |= ogr.ALTER_WIDTH_PRECISION_FLAG
        if self.capabilities.read_aliases and new_alias != old_alias and hasattr(ogr, "ALTER_ALTERNATIVE_NAME_FLAG"):
            flags |= ogr.ALTER_ALTERNATIVE_NAME_FLAG
        if new_spec.nullable != old_spec.nullable and hasattr(ogr, "ALTER_NULLABLE_FLAG"):
            flags |= ogr.ALTER_NULLABLE_FLAG

        if flags == 0:
            return

        new_fd = self._build_ogr_field_defn(new_spec, preserve_zero_width=True)
        err = lyr.AlterFieldDefn(idx, new_fd, flags)
        if err != 0:
            raise EngineError(f"修改字段 '{old_name}' 失败 (OGR code {err})")
        ds.FlushCache()
