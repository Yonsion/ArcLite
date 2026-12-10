"""Pure pyodbc engine for Esri .mdb Personal Geodatabases and plain Access .mdb files."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Iterator

import pyodbc
from osgeo import osr

from arclite.core.engine_base import BaseGeoEngine, CancellationToken
from arclite.core.errors import DriverMissingError, EngineError, ValidationError
from arclite.core.esri_shape_decoder import decode_esri_shape, extract_geometry_info
from arclite.core.mdb_metadata import MdbGeneration, MdbMetadata, MdbTableMeta, parse_mdb_metadata
from arclite.core.models import (
    CatalogNode,
    CommitResult,
    CrsInfo,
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
from arclite.utils.backup import BackupManager
from arclite.utils.odbc_checker import ACCESS_DRIVER_NAME, is_access_driver_ready

_DANGEROUS_SQL_RE = re.compile(
    r"(;|--|/\*|\*/|\b(?:DROP|DELETE|UPDATE|INSERT|ALTER|CREATE|EXEC|EXECUTE|INTO|UNION)\b)",
    re.IGNORECASE,
)

MDB_CAPABILITIES = EngineCapabilities(
    has_feature_datasets=True,
    has_standalone_tables=True,
    read_aliases=True,
    read_domains=True,
    edit_attributes=True,
    delete_features=False,
    add_fields=True,
    delete_fields=True,
    alter_fields=False,
    edit_geometry=False,
    transactional_rollback=True,
    atomic_file_rewrite=False,
    sql_dialect="Access SQL",
)


def validate_mdb_where_clause(where_sql: str) -> str:
    """Validate an Access SQL WHERE filter, blocking multi-statements and DDL/DML."""
    cleaned = (where_sql or "").strip()
    if not cleaned:
        return ""
    m = _DANGEROUS_SQL_RE.search(cleaned)
    if m:
        raise ValidationError(f"SQL 筛选条件包含不允许的关键字或符号: {m.group(0)!r}")
    return cleaned


def _access_type_to_logical(type_name: str) -> LogicalFieldType:
    key = (type_name or "").upper()
    if key in ("SMALLINT", "SHORT", "BYTE"):
        return LogicalFieldType.SHORT
    if key in ("INTEGER", "INT", "LONG", "COUNTER"):
        return LogicalFieldType.LONG
    if key in ("REAL", "SINGLE"):
        return LogicalFieldType.FLOAT
    if key in ("DOUBLE", "FLOAT", "NUMERIC", "DECIMAL", "CURRENCY"):
        return LogicalFieldType.DOUBLE
    if "DATE" in key or "TIME" in key:
        return LogicalFieldType.DATETIME
    if "BINARY" in key or "OLE" in key or "IMAGE" in key:
        return LogicalFieldType.BLOB
    if "GUID" in key:
        return LogicalFieldType.GUID
    return LogicalFieldType.TEXT


def _logical_to_access_ddl(spec: FieldSpec) -> str:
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
    if ft == LogicalFieldType.TEXT:
        width = spec.width or 50
        return "MEMO" if width > 255 else f"TEXT({width})"
    raise ValidationError(f"MDB 不支持新增字段类型: {ft.value}")


def _extract_epsg_code(srs: osr.SpatialReference, fallback_wkid: int | None = None) -> int | None:
    """尽最大努力从已解析的 OSR 空间参考中识别标准 EPSG 编码，绝不抛出异常。

    用法：
        依次尝试读取现有权威码、对副本执行 AutoIdentifyEPSG、调用 FindMatches 匹配，
        以及验证并回退使用 XML 中提供的 WKID；任意步骤失败均静默降级，确保不影响坐标系本身。

    参数：
        srs (osr.SpatialReference): 已成功导入 WKT 或 EPSG 的空间参考对象。
        fallback_wkid (int | None): 可选的 Esri WKID / LatestWKID 兜底编码。

    返回：
        int | None: 识别出的标准 EPSG 整数编码；若为地方独立坐标系等无匹配项则返回 None。
    """
    try:
        auth = (srs.GetAuthorityName(None) or "").upper()
        code = srs.GetAuthorityCode(None)
        if code and code.isdigit() and (not auth or auth == "EPSG"):
            return int(code)
    except Exception:
        pass

    # 独立捕获 AutoIdentifyEPSG，防止在 gdal.UseExceptions() 模式下因无法识别 EPSG 而抛出异常
    try:
        srs_copy = srs.Clone()
        if srs_copy is not None:
            srs_copy.AutoIdentifyEPSG()
            auth = (srs_copy.GetAuthorityName(None) or "").upper()
            code = srs_copy.GetAuthorityCode(None)
            if code and code.isdigit() and (not auth or auth == "EPSG"):
                return int(code)
    except Exception:
        pass

    # 使用 PROJ/GDAL FindMatches 匹配不含 AUTHORITY 的 Esri WKT（如 CGCS2000 3度带高斯投影）
    try:
        matches = srs.FindMatches() or []
        epsg_candidates: list[tuple[int, int]] = []
        for match_srs, confidence in matches:
            auth = (match_srs.GetAuthorityName(None) or "").upper()
            code = match_srs.GetAuthorityCode(None)
            if auth == "EPSG" and code and code.isdigit():
                epsg_candidates.append((int(confidence), int(code)))
        if epsg_candidates:
            epsg_candidates.sort(key=lambda item: item[0], reverse=True)
            best_conf, best_code = epsg_candidates[0]
            if best_conf >= 70 or (len(epsg_candidates) == 1 and best_conf >= 50):
                return best_code
    except Exception:
        pass

    # 兜底验证 XML 中的 WKID 是否为有效的标准 EPSG 编码
    if fallback_wkid is not None and fallback_wkid > 0:
        try:
            probe = osr.SpatialReference()
            if probe.ImportFromEPSG(int(fallback_wkid)) == 0:
                return int(fallback_wkid)
        except Exception:
            pass

    return None


def _build_crs_from_wkt(wkt: str, wkid: int | None = None) -> CrsInfo | None:
    """根据 WKT 文本与可选 WKID 构建图层坐标系信息。

    用法：
        优先解析 WKT（兼容标准 WKT 与 Esri WKT），若 WKT 为空但提供 WKID 则尝试按 EPSG 导入；
        EPSG 编码识别失败时仍保留完整坐标系名称、WKT 与投影属性，不会误返 None。

    参数：
        wkt (str): 空间参考 WKT 文本。
        wkid (int | None): 可选的 Esri WKID / EPSG 编码。

    返回：
        CrsInfo | None: 解析成功返回 CrsInfo 对象，无有效空间参考或解析失败时返回 None。
    """
    cleaned_wkt = (wkt or "").strip()
    if not cleaned_wkt and not wkid:
        return None

    srs = osr.SpatialReference()
    imported = False
    if cleaned_wkt:
        try:
            if srs.ImportFromWkt(cleaned_wkt) == 0:
                imported = True
        except Exception:
            imported = False
        if not imported:
            try:
                if srs.ImportFromESRI([cleaned_wkt]) == 0:
                    imported = True
            except Exception:
                imported = False

    if not imported and wkid is not None and wkid > 0:
        try:
            if srs.ImportFromEPSG(int(wkid)) == 0:
                imported = True
        except Exception:
            imported = False

    if not imported:
        return None

    try:
        epsg = _extract_epsg_code(srs, fallback_wkid=wkid)
        is_proj = bool(srs.IsProjected())
        unit = srs.GetLinearUnitsName() if is_proj else srs.GetAngularUnitsName()
        final_wkt = cleaned_wkt or (srs.ExportToWkt() or "")
        return CrsInfo(
            name=srs.GetName() or "Unknown CRS",
            epsg=epsg,
            wkt=final_wkt,
            is_projected=is_proj,
            unit_name=unit or "",
        )
    except Exception:
        return None


class MdbEngine(BaseGeoEngine):
    """Access/Personal Geodatabase (.mdb) engine powered by pyodbc."""

    def __init__(
        self,
        path: str,
        datasource_id: str,
        connection_factory: Callable[[str], Any] | None = None,
        backup_manager: BackupManager | None = None,
    ) -> None:
        super().__init__(path, datasource_id)
        self._conn_factory = connection_factory
        self._backup_mgr = backup_manager or BackupManager()
        self._conn: Any = None
        self._meta: MdbMetadata | None = None

    def open(self) -> None:
        if self._conn is not None:
            return
        if self._conn_factory is not None:
            self._conn = self._conn_factory(self.path)
        else:
            if not is_access_driver_ready():
                raise DriverMissingError("系统缺少 64 位 Microsoft Access ODBC 驱动。")
            conn_str = f"DRIVER={{{ACCESS_DRIVER_NAME}}};DBQ={self.path};"
            self._conn = pyodbc.connect(conn_str, autocommit=False)
        self._meta = parse_mdb_metadata(self._conn)

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _require_conn(self) -> Any:
        if self._conn is None:
            self.open()
        return self._conn

    def _require_meta(self) -> MdbMetadata:
        if self._meta is None:
            self._require_conn()
        assert self._meta is not None
        return self._meta

    def _require_table(self, layer_name: str) -> MdbTableMeta:
        meta = self._require_meta()
        if layer_name not in meta.tables:
            raise EngineError(f"表或图层 '{layer_name}' 不存在于 {self.path}")
        return meta.tables[layer_name]

    def get_catalog(self) -> CatalogNode:
        meta = self._require_meta()
        root = CatalogNode(
            node_id=self.datasource_id,
            label=Path(self.path).name,
            kind="datasource",
        )
        ds_nodes: dict[str, CatalogNode] = {}
        for ds_name in meta.datasets:
            dn = CatalogNode(
                node_id=f"{self.datasource_id}::ds::{ds_name}",
                label=ds_name,
                kind="dataset",
            )
            ds_nodes[ds_name] = dn
            root.children.append(dn)

        for tname, tm in meta.tables.items():
            nkind = "table" if tm.geometry_kind == GeometryKind.NONE else "layer"
            node = CatalogNode(
                node_id=f"{self.datasource_id}::{tname}",
                label=tname,
                kind=nkind,
                layer_name=tname,
                geometry_kind=tm.geometry_kind,
            )
            if tm.dataset_name and tm.dataset_name in ds_nodes:
                ds_nodes[tm.dataset_name].children.append(node)
            else:
                root.children.append(node)
        return root

    def _read_columns(self, tm: MdbTableMeta) -> list[FieldSpec]:
        conn = self._require_conn()
        cur = conn.cursor()
        cols = list(cur.columns(table=tm.name))
        fields: list[FieldSpec] = []
        for col in cols:
            cname = str(col.column_name)
            if tm.geom_column and cname.lower() == tm.geom_column.lower():
                continue
            ltype = _access_type_to_logical(str(col.type_name or ""))
            is_sys = is_system_field(cname) or cname.lower() == tm.oid_column.lower()
            fields.append(
                FieldSpec(
                    name=cname,
                    field_type=ltype,
                    alias=tm.field_aliases.get(cname, ""),
                    width=int(getattr(col, "column_size", 0) or 0),
                    nullable=tm.field_nullable.get(cname, bool(getattr(col, "nullable", 1))),
                    is_system=is_sys,
                    domain_name=tm.field_domains.get(cname),
                )
            )
        return fields

    def get_layer_info(self, layer_name: str) -> LayerInfo:
        meta = self._require_meta()
        tm = self._require_table(layer_name)
        conn = self._require_conn()
        cur = conn.cursor()
        cur.execute(f"SELECT COUNT(*) FROM [{tm.name}]")
        row = cur.fetchone()
        cnt = int(row[0]) if row else 0
        fields = self._read_columns(tm)
        referenced_domains = {
            f.domain_name: meta.domains[f.domain_name]
            for f in fields
            if f.domain_name and f.domain_name in meta.domains
        }
        return LayerInfo(
            datasource_id=self.datasource_id,
            name=tm.name,
            alias=tm.alias,
            dataset_name=tm.dataset_name,
            geometry_kind=tm.geometry_kind,
            has_z=tm.has_z,
            has_m=tm.has_m,
            feature_count=cnt,
            fid_column=tm.oid_column,
            geom_column=tm.geom_column,
            extent=tm.extent,
            crs=_build_crs_from_wkt(tm.sr_wkt, tm.sr_wkid),
            fields=fields,
            domains=referenced_domains,
            capabilities=MDB_CAPABILITIES,
        )

    def query_fids(self, layer_name: str, where_sql: str | None = None) -> list[int]:
        tm = self._require_table(layer_name)
        conn = self._require_conn()
        cur = conn.cursor()
        sql = f"SELECT [{tm.oid_column}] FROM [{tm.name}]"
        cleaned = validate_mdb_where_clause(where_sql or "")
        if cleaned:
            sql += f" WHERE {cleaned}"
        sql += f" ORDER BY [{tm.oid_column}]"
        try:
            cur.execute(sql)
            return [int(r[0]) for r in cur.fetchall()]
        except Exception as exc:
            raise ValidationError(f"MDB SQL 筛选失败: {exc}") from exc

    def fetch_page(self, layer_name: str, fids: list[int]) -> FeaturePage:
        if not fids:
            return FeaturePage(fids=[], rows=[])
        tm = self._require_table(layer_name)
        fields = self._read_columns(tm)
        col_sql = ", ".join(f"[{f.name}]" for f in fields)
        conn = self._require_conn()
        cur = conn.cursor()
        row_by_fid: dict[int, list[Any]] = {}
        chunk_size = 500
        for i in range(0, len(fids), chunk_size):
            chunk = fids[i : i + chunk_size]
            placeholders = ", ".join("?" for _ in chunk)
            sql = f"SELECT [{tm.oid_column}], {col_sql} FROM [{tm.name}] WHERE [{tm.oid_column}] IN ({placeholders})"
            cur.execute(sql, chunk)
            for db_row in cur.fetchall():
                oid = int(db_row[0])
                vals = [
                    "<BLOB>" if (fields[idx].field_type == LogicalFieldType.BLOB and db_row[idx + 1] is not None) else db_row[idx + 1]
                    for idx in range(len(fields))
                ]
                row_by_fid[oid] = vals
        ordered_fids = [f for f in fids if f in row_by_fid]
        return FeaturePage(fids=ordered_fids, rows=[row_by_fid[f] for f in ordered_fids])

    def iter_geometries(
        self,
        layer_name: str,
        where_sql: str | None = None,
        token: CancellationToken | None = None,
        batch_size: int = 2000,
    ) -> Iterator[list[tuple[int, bytes | None]]]:
        tm = self._require_table(layer_name)
        if not tm.geom_column:
            return
        conn = self._require_conn()
        cur = conn.cursor()
        sql = f"SELECT [{tm.oid_column}], [{tm.geom_column}] FROM [{tm.name}]"
        cleaned = validate_mdb_where_clause(where_sql or "")
        if cleaned:
            sql += f" WHERE {cleaned}"
        cur.execute(sql)
        while True:
            if token is not None:
                token.check()
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            yield [(int(r[0]), decode_esri_shape(r[1]).wkb) for r in rows]

    def iter_features(
        self,
        layer_name: str,
        where_sql: str | None = None,
        fids: list[int] | None = None,
        include_geom: bool = True,
        token: CancellationToken | None = None,
        batch_size: int = 2000,
    ) -> Iterator[list[tuple[int, list[Any], bytes | None, bool]]]:
        tm = self._require_table(layer_name)
        fields = self._read_columns(tm)
        conn = self._require_conn()
        cur = conn.cursor()
        col_sql = ", ".join(f"[{f.name}]" for f in fields)
        geom_select = f", [{tm.geom_column}]" if (include_geom and tm.geom_column) else ""
        base_sql = f"SELECT [{tm.oid_column}], {col_sql}{geom_select} FROM [{tm.name}]"

        def _row_to_item(db_row: Any) -> tuple[int, list[Any], bytes | None, bool]:
            oid = int(db_row[0])
            attrs = [
                "<BLOB>" if (fields[idx].field_type == LogicalFieldType.BLOB and db_row[idx + 1] is not None) else db_row[idx + 1]
                for idx in range(len(fields))
            ]
            wkb = None
            had_curves = False
            if include_geom and tm.geom_column:
                decoded = decode_esri_shape(db_row[1 + len(fields)])
                wkb = decoded.wkb
                had_curves = decoded.had_linearized_curves
            return (oid, attrs, wkb, had_curves)

        if fids is not None:
            chunk_size = min(batch_size, 500)
            for i in range(0, len(fids), chunk_size):
                if token is not None:
                    token.check()
                chunk = fids[i : i + chunk_size]
                placeholders = ", ".join("?" for _ in chunk)
                cur.execute(f"{base_sql} WHERE [{tm.oid_column}] IN ({placeholders})", chunk)
                yield [_row_to_item(r) for r in cur.fetchall()]
            return

        cleaned = validate_mdb_where_clause(where_sql or "")
        sql = f"{base_sql} WHERE {cleaned}" if cleaned else base_sql
        cur.execute(sql)
        while True:
            if token is not None:
                token.check()
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            yield [_row_to_item(r) for r in rows]

    def get_feature_detail(self, layer_name: str, fid: int) -> tuple[GeometryInfo | None, dict[str, Any]]:
        tm = self._require_table(layer_name)
        fields = self._read_columns(tm)
        col_sql = ", ".join(f"[{f.name}]" for f in fields)
        geom_select = f", [{tm.geom_column}]" if tm.geom_column else ""
        conn = self._require_conn()
        cur = conn.cursor()
        cur.execute(f"SELECT {col_sql}{geom_select} FROM [{tm.name}] WHERE [{tm.oid_column}] = ?", (fid,))
        row = cur.fetchone()
        if row is None:
            raise EngineError(f"MDB OID {fid} 不存在。")
        attrs = {fields[i].name: row[i] for i in range(len(fields))}
        ginfo = None
        if tm.geom_column:
            decoded = decode_esri_shape(row[len(fields)])
            if decoded.wkb:
                ginfo = extract_geometry_info(fid, decoded.wkb)
        return ginfo, attrs

    def commit_edits(self, layer_name: str, batch: EditBatch) -> CommitResult:
        if batch.deletes:
            raise ValidationError("MDB 暂不支持直接删除要素行以防损坏空间索引，请使用“一键无损升级为 GDB”。")
        info = self.get_layer_info(layer_name)
        fmap = {f.name: f for f in info.fields}
        for fid, changes in batch.updates.items():
            for fname, val in changes.items():
                if fname not in fmap:
                    raise ValidationError(f"未知字段: {fname}")
                fspec = fmap[fname]
                dom = info.domains.get(fspec.domain_name) if fspec.domain_name else None
                ok, coerced, msg = validate_cell_value(val, fspec, dom)
                if not ok:
                    raise ValidationError(f"OID {fid} 字段 {fname}: {msg}")
                changes[fname] = coerced

        if not batch.updates:
            return CommitResult(0, 0)

        bak_path = self._backup_mgr.ensure_first_write_backup(Path(self.path))
        conn = self._require_conn()
        cur = conn.cursor()
        try:
            for fid, changes in batch.updates.items():
                set_clause = ", ".join(f"[{k}] = ?" for k in changes.keys())
                params = list(changes.values()) + [fid]
                cur.execute(f"UPDATE [{layer_name}] SET {set_clause} WHERE [{info.fid_column}] = ?", params)
            conn.commit()
            return CommitResult(committed_updates=len(batch.updates), committed_deletes=0, backup_path=str(bak_path))
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            raise EngineError(f"MDB 属性保存失败已回滚: {exc}") from exc

    def add_fields(self, layer_name: str, fields: list[FieldSpec], insert_after: str | None = None) -> None:
        if insert_after is not None:
            raise ValidationError("MDB 仅支持在表末尾追加字段，请先一键无损升级为 GDB 后再调整字段顺序。")
        info = self.get_layer_info(layer_name)
        existing = {f.name for f in info.fields}
        for spec in fields:
            errs = validate_field_spec(spec, existing, MDB_CAPABILITIES)
            if errs:
                raise ValidationError("\n".join(errs))
            existing.add(spec.name)

        self._backup_mgr.ensure_first_write_backup(Path(self.path))
        conn = self._require_conn()
        cur = conn.cursor()
        try:
            for spec in fields:
                ddl_type = _logical_to_access_ddl(spec)
                cur.execute(f"ALTER TABLE [{layer_name}] ADD COLUMN [{spec.name}] {ddl_type}")
            conn.commit()
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            raise EngineError(f"MDB 新增字段失败: {exc}") from exc

    def delete_fields(self, layer_name: str, field_names: list[str]) -> None:
        info = self.get_layer_info(layer_name)
        meta = self._require_meta()
        fmap = {f.name: f for f in info.fields}
        for name in field_names:
            if name not in fmap:
                raise ValidationError(f"字段 '{name}' 不存在。")
            if fmap[name].is_system or is_system_field(name):
                raise ValidationError(f"系统字段 '{name}' 禁止删除。")

        self._backup_mgr.ensure_first_write_backup(Path(self.path))
        conn = self._require_conn()
        cur = conn.cursor()
        try:
            stats = list(cur.statistics(table=layer_name))
            for col_name in field_names:
                for st in stats:
                    idx_name = getattr(st, "index_name", None)
                    scol = getattr(st, "column_name", None)
                    if idx_name and scol and str(scol).lower() == col_name.lower():
                        cur.execute(f"DROP INDEX [{idx_name}] ON [{layer_name}]")
                cur.execute(f"ALTER TABLE [{layer_name}] DROP COLUMN [{col_name}]")
                if meta.generation == MdbGeneration.ARCGIS_9X:
                    try:
                        cur.execute("DELETE FROM [GDB_FieldInfo] WHERE ClassName = ? AND FieldName = ?", (layer_name, col_name))
                    except Exception:
                        pass
            conn.commit()
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            raise EngineError(f"MDB 删除字段失败: {exc}") from exc

    def alter_field(self, layer_name: str, old_name: str, new_spec: FieldSpec) -> None:
        raise EngineError("MDB 暂不支持直接修改字段定义，请使用“一键无损升级为 GDB”后再修改。")
