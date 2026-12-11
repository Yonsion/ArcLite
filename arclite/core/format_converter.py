"""统一矢量格式转换引擎（支持 GDB ↔ MDB ↔ Shapefile / GPKG 全向互转、严格预检与原子写入）。"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

from osgeo import gdal, ogr, osr

from arclite.core.engine_base import BaseGeoEngine, CancellationToken
from arclite.core.engine_mdb import MdbEngine
from arclite.core.engine_ogr import OgrEngine, _set_ogr_field, map_logical_to_ogr
from arclite.core.errors import EngineError, ValidationError
from arclite.core.mdb_upgrader import _add_domain_to_gdb, _ogr_geom_type
from arclite.core.mdb_writer import MdbLayerSource, write_layers_to_mdb
from arclite.core.models import CatalogNode, GeometryKind, LayerInfo, LogicalFieldType
from arclite.core.reprojector import is_same_crs
from arclite.core.validator import _SQL_RESERVED_WORDS, is_system_field, is_system_table
from arclite.utils.logger import get_logger

gdal.UseExceptions()

_LOG = get_logger("arclite.core.format_converter")

TargetFormat = Literal["gdb", "mdb", "shp", "gpkg"]

_LAYER_NAME_RE = re.compile(r"^[A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]*$")
_SYSTEM_SKIP_FIELDS = frozenset({"shape", "geom", "geometry", "shape_length", "shape_area"})
_SHP_COMPANION_EXTS = (".shp", ".dbf", ".shx", ".prj", ".cpg", ".sbn", ".sbx", ".qix", ".fix")
_SUPPORTED_SOURCE_EXTS = {".gdb", ".mdb", ".gpkg", ".shp", ".geojson", ".json"}


@dataclass(frozen=True)
class SourceLayerCandidate:
    """扫描磁盘源路径后发现的可转换图层或纯属性表候选信息。

    用途：
        供格式转换弹窗展示源图层清单（名称、所属要素集、几何类型、要素数、坐标系）。
    """

    source_path: Path
    layer_name: str
    display_name: str
    dataset_name: str | None
    geometry_kind: GeometryKind
    feature_count: int
    crs_name: str


@dataclass(frozen=True)
class ConversionInputItem:
    """单个待转换的源图层任务项。

    用途：
        支持来自同一数据库或不同磁盘文件（如多 `.shp`）的混合转换，并可指定输出图层名、
        要素数据集归属以及筛选/选中要素范围。
    """

    source_path: Path
    layer_name: str
    target_name: str | None = None
    target_dataset: str | None = None
    where_sql: str | None = None
    selected_fids: list[int] | None = None


@dataclass(frozen=True)
class ConversionOptions:
    """格式转换执行配置选项。

    用途：
        统一配置目标格式、覆盖策略、Shapefile 编码、MDB 写入引擎模式及合并要素数据集名称。
    """

    target_format: TargetFormat
    overwrite: bool = False
    shp_encoding: Literal["UTF-8", "GB18030"] = "UTF-8"
    mdb_engine_mode: Literal["auto", "arcpy", "pyodbc"] = "auto"
    arcgis_python_path: str | None = None
    target_dataset: str | None = None


@dataclass
class ConversionReport:
    """格式转换执行结果汇总报告。

    用途：
        记录输出路径、目标格式、图层/要素/值域迁移计数、实际 MDB 写入引擎与告警明细。
    """

    target_path: Path
    target_format: TargetFormat
    layers_converted: int = 0
    total_features: int = 0
    domains_migrated: int = 0
    output_files: list[Path] = field(default_factory=list)
    mdb_engine_used: str | None = None
    linearized_curve_counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _open_engine_for_path(path: Path) -> BaseGeoEngine:
    """根据源路径扩展名创建并打开对应数据引擎。

    参数：
        path (Path): 源数据库或矢量文件路径。

    返回：
        BaseGeoEngine: 已打开的 `MdbEngine` 或 `OgrEngine` 实例。
    """
    ds_id = f"conv_{uuid.uuid4().hex[:8]}"
    eng: BaseGeoEngine = MdbEngine(str(path), ds_id) if path.suffix.lower() == ".mdb" else OgrEngine(str(path), ds_id)
    eng.open()
    return eng


def _walk_catalog_layer_names(node: CatalogNode) -> list[str]:
    """深度遍历目录树节点并提取全部图层与纯属性表名称。

    参数：
        node (CatalogNode): 目录树根节点。

    返回：
        list[str]: 保持目录顺序的图层/表名称列表。
    """
    names: list[str] = []
    if node.layer_name:
        names.append(node.layer_name)
    for ch in node.children:
        names.extend(_walk_catalog_layer_names(ch))
    return names


def _expand_source_paths(paths: list[Path]) -> list[Path]:
    """将输入的文件/文件夹列表展开为可直接打开的数据源路径列表。

    用法：
        - `.gdb` 目录直接视为 File Geodatabase；
        - 普通文件夹自动扫描其下全部 `.shp`（递归并按路径排序）；
        - 支持 `.mdb` / `.gpkg` / `.shp` / `.geojson` / `.json` 文件。

    参数：
        paths (list[Path]): 用户选择的文件或文件夹路径列表。

    返回：
        list[Path]: 去重后的标准数据源路径列表。
    """
    expanded: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        key = str(p.resolve()).lower()
        if key not in seen:
            seen.add(key)
            expanded.append(p)

    for raw in paths:
        p = Path(raw)
        if not p.exists():
            raise ValidationError(f"源路径不存在: {p}")
        if p.is_dir():
            if p.suffix.lower() == ".gdb":
                _add(p)
            else:
                shps = sorted(p.rglob("*.shp"))
                if not shps:
                    raise ValidationError(f"文件夹中未找到任何 Shapefile (.shp): {p}")
                for s in shps:
                    _add(s)
        else:
            if p.suffix.lower() not in _SUPPORTED_SOURCE_EXTS:
                raise ValidationError(f"不支持的源文件格式: {p.name}")
            _add(p)
    return expanded


def inspect_conversion_sources(paths: list[Path]) -> list[SourceLayerCandidate]:
    """扫描一个或多个磁盘源路径（支持 GDB/MDB/GPKG/SHP/文件夹），返回可转换图层清单。

    参数：
        paths (list[Path]): 用户选择的源文件或文件夹路径列表。

    返回：
        list[SourceLayerCandidate]: 扫描到的图层与纯属性表候选清单。
    """
    expanded = _expand_source_paths(paths)
    candidates: list[SourceLayerCandidate] = []
    for src_path in expanded:
        eng = _open_engine_for_path(src_path)
        try:
            cat = eng.get_catalog()
            for lname in _walk_catalog_layer_names(cat):
                info = eng.get_layer_info(lname)
                crs_txt = (
                    f"{info.crs.name} (EPSG:{info.crs.epsg})"
                    if info.crs and info.crs.epsg
                    else (info.crs.name if info.crs else "无坐标系")
                )
                candidates.append(
                    SourceLayerCandidate(
                        source_path=src_path,
                        layer_name=lname,
                        display_name=f"{src_path.name} / {lname}" if len(expanded) > 1 else lname,
                        dataset_name=info.dataset_name,
                        geometry_kind=info.geometry_kind,
                        feature_count=info.feature_count,
                        crs_name=crs_txt,
                    )
                )
        finally:
            eng.close()
    return candidates


def _validate_db_identifier(name: str, kind_label: str) -> str | None:
    """严格校验地理数据库（GDB/MDB/GPKG）图层名或要素数据集名。

    参数：
        name (str): 待校验名称。
        kind_label (str): 错误提示中的对象类型中文标签（如 `"图层名"` 或 `"要素数据集名"`）。

    返回：
        str | None: 不合法时返回中文错误描述，合法时返回 None。
    """
    cleaned = (name or "").strip()
    if not cleaned:
        return f"{kind_label}不能为空。"
    if len(cleaned) > 64:
        return f"{kind_label} '{cleaned}' 长度 ({len(cleaned)}) 超过 64 字符上限。"
    if is_system_table(cleaned):
        return f"{kind_label} '{cleaned}' 与系统保留表名冲突，请先重命名。"
    if cleaned.upper() in _SQL_RESERVED_WORDS:
        return f"{kind_label} '{cleaned}' 为 SQL 保留字，请先重命名。"
    if not _LAYER_NAME_RE.match(cleaned):
        return f"{kind_label} '{cleaned}' 非法：必须以字母、下划线或中文开头，且仅包含字母、数字、下划线或中文。"
    return None


def _is_single_shp_file_target(target_path: Path, layer_count: int) -> bool:
    """判断 Shapefile 输出目标是否为单个 `.shp` 文件而非输出目录。

    参数：
        target_path (Path): 用户指定的目标路径。
        layer_count (int): 待转换图层数量。

    返回：
        bool: 仅转换单个图层且目标后缀为 `.shp` 时返回 True。
    """
    return layer_count == 1 and target_path.suffix.lower() == ".shp"


def preflight_validate_conversion(
    planned_layers: list[tuple[str, str | None, LayerInfo]],
    target_path: Path,
    options: ConversionOptions,
) -> list[str]:
    """在写入磁盘前执行严格预检校验，一次性汇总所有阻断性冲突。

    用途：
        严格遵循零静默篡改原则：拦截 SHP 超 10 字节字段名、纯属性表转 SHP、非法图层名、
        重名冲突、未勾选覆盖及同要素集 CRS 不一致等问题。

    参数：
        planned_layers (list[tuple[str, str | None, LayerInfo]]): `(目标图层名, 目标要素集名, LayerInfo)` 列表。
        target_path (Path): 输出目标路径（文件、`.gdb` 目录或 SHP 输出目录）。
        options (ConversionOptions): 转换配置选项。

    返回：
        list[str]: 预检错误列表；为空表示校验全部通过。
    """
    errors: list[str] = []
    if not planned_layers:
        return ["未选择任何待转换的图层或属性表。"]

    fmt = options.target_format

    # 1. 目标路径冲突检查
    if fmt in ("gdb", "mdb", "gpkg"):
        if target_path.exists() and not options.overwrite:
            errors.append(f"目标路径已存在: {target_path}。如需替换请先勾选“覆盖”。")
    elif fmt == "shp":
        if _is_single_shp_file_target(target_path, len(planned_layers)):
            if target_path.exists() and not options.overwrite:
                errors.append(f"目标 Shapefile 已存在: {target_path}。如需替换请先勾选“覆盖”。")
        else:
            if target_path.exists() and target_path.is_file():
                errors.append(f"批量转出 Shapefile 需要输出目录，但目标路径已是文件: {target_path}")
            elif target_path.exists() and not options.overwrite:
                for out_name, _, _ in planned_layers:
                    cand = target_path / f"{out_name}.shp"
                    if cand.exists():
                        errors.append(f"目标文件已存在: {cand}。如需替换请先勾选“覆盖”。")

    # 2. 目标要素数据集名合法性检查
    if options.target_dataset:
        ds_err = _validate_db_identifier(options.target_dataset, "目标要素数据集名")
        if ds_err:
            errors.append(ds_err)

    # 3. 图层重名与命名合法性检查
    seen_names: set[str] = set()
    dataset_crs_map: dict[str, tuple[str, LayerInfo]] = {}

    for out_name, out_ds, info in planned_layers:
        low_name = out_name.lower()
        if low_name in seen_names:
            errors.append(f"存在重名图层 '{out_name}'（不区分大小写），请先重命名后再转换。")
        else:
            seen_names.add(low_name)

        if fmt in ("gdb", "mdb", "gpkg"):
            name_err = _validate_db_identifier(out_name, "图层名")
            if name_err:
                errors.append(name_err)
            if out_ds:
                ds_err = _validate_db_identifier(out_ds, "要素数据集名")
                if ds_err and ds_err not in errors:
                    errors.append(ds_err)
                if info.geometry_kind != GeometryKind.NONE:
                    if info.crs is None or not (info.crs.wkt or "").strip():
                        errors.append(f"图层 '{out_name}' 缺少坐标系，无法放入要素数据集 '{out_ds}'。")
                    elif out_ds in dataset_crs_map:
                        ref_name, ref_info = dataset_crs_map[out_ds]
                        assert ref_info.crs is not None
                        if not is_same_crs(info.crs, ref_info.crs):
                            errors.append(
                                f"要素数据集 '{out_ds}' 内图层坐标系不一致：'{ref_name}' ({ref_info.crs.name}) "
                                f"与 '{out_name}' ({info.crs.name})。"
                            )
                    else:
                        dataset_crs_map[out_ds] = (out_name, info)
        elif fmt == "shp":
            if info.geometry_kind == GeometryKind.NONE:
                errors.append(f"纯属性表 '{info.name}' 无法转换为 Shapefile，请取消勾选纯属性表或改用 GDB/MDB/GPKG。")
                continue
            enc = "gb18030" if options.shp_encoding.upper() == "GB18030" else "utf-8"
            for f in info.fields:
                if f.name.lower() == info.fid_column.lower() or f.name.lower() in _SYSTEM_SKIP_FIELDS or is_system_field(f.name):
                    continue
                byte_len = len(f.name.encode(enc, errors="replace"))
                if byte_len > 10:
                    errors.append(
                        f"字段 '{info.name}.{f.name}' 在 {options.shp_encoding} 编码下占 {byte_len} 字节，"
                        "超过 Shapefile 10 字节上限，请先修改字段名后再转换。"
                    )
                if f.field_type == LogicalFieldType.TEXT and f.width > 254:
                    errors.append(
                        f"文本字段 '{info.name}.{f.name}' 宽度 ({f.width}) 超过 Shapefile 254 上限，请先调整字段宽度或改用 GDB/MDB。"
                    )

    return errors


def _remove_shp_companions(shp_path: Path) -> None:
    """删除指定 `.shp` 及其全部伴生文件（.dbf/.shx/.prj/.cpg 等）。

    参数：
        shp_path (Path): `.shp` 主文件路径。

    返回：
        None
    """
    for ext in _SHP_COMPANION_EXTS:
        cand = shp_path.with_suffix(ext)
        if cand.exists():
            cand.unlink()


def _replace_path_atomically(staged_path: Path, target_path: Path) -> None:
    """将已构建完成的临时文件或 `.gdb` 目录安全替换到目标路径，失败时自动回滚原目标。

    参数：
        staged_path (Path): 临时目录中构建完成的产物路径。
        target_path (Path): 最终目标路径。

    返回：
        None
    """
    if not target_path.exists():
        shutil.move(str(staged_path), str(target_path))
        return

    backup_path = target_path.with_name(f".{target_path.name}.arclite_bak_{uuid.uuid4().hex[:6]}")
    shutil.move(str(target_path), str(backup_path))
    try:
        shutil.move(str(staged_path), str(target_path))
    except Exception:
        if backup_path.exists() and not target_path.exists():
            shutil.move(str(backup_path), str(target_path))
        raise
    else:
        if backup_path.is_dir():
            shutil.rmtree(backup_path, ignore_errors=True)
        elif backup_path.exists():
            backup_path.unlink(missing_ok=True)


def _write_ogr_container(
    sources: list[MdbLayerSource],
    target_path: Path,
    target_format: Literal["gdb", "gpkg"],
    progress_cb: Callable[[int, int, str], None] | None,
    token: CancellationToken | None,
) -> ConversionReport:
    """将多图层数据源流式写入临时 `.gdb` 或 `.gpkg` 后原子替换到目标路径。

    参数：
        sources (list[MdbLayerSource]): 统一图层数据源列表。
        target_path (Path): 输出 `.gdb` 或 `.gpkg` 路径。
        target_format (Literal["gdb", "gpkg"]): 目标容器格式。
        progress_cb (Callable[[int, int, str], None] | None): 进度回调。
        token (CancellationToken | None): 取消令牌。

    返回：
        ConversionReport: 转换结果报告。
    """
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"arclite_{target_format}_", dir=str(target_path.parent)))
    staged = tmp_dir / target_path.name
    drv_name = "OpenFileGDB" if target_format == "gdb" else "GPKG"
    drv = ogr.GetDriverByName(drv_name)
    out_ds = drv.CreateDataSource(str(staged))
    if out_ds is None:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise EngineError(f"无法创建目标数据库: {staged}")

    report = ConversionReport(target_path=target_path, target_format=target_format, output_files=[target_path])
    migrated_domains: set[str] = set()

    try:
        total_layers = max(1, len(sources))
        for l_idx, src in enumerate(sources):
            if token is not None:
                token.check()
            info = src.layer_info
            out_name = src.target_name or info.name
            out_ds_name = src.target_dataset if src.target_dataset is not None else info.dataset_name
            if progress_cb:
                progress_cb(l_idx, total_layers, f"正在转换图层 ({l_idx + 1}/{total_layers}): {out_name}")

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
            if target_format == "gdb" and out_ds_name:
                opts.append(f"FEATURE_DATASET={out_ds_name}")

            gtype = _ogr_geom_type(info.geometry_kind, info.has_z, info.has_m)
            out_lyr = out_ds.CreateLayer(out_name, srs, gtype, options=opts)
            if out_lyr is None:
                raise EngineError(f"创建目标图层失败: {out_name}")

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
                if target_format == "gdb" and f.domain_name and f.domain_name in migrated_domains and hasattr(fd, "SetDomainName"):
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
                report.total_features += 1

            if curve_cnt > 0:
                report.linearized_curve_counts[out_name] = curve_cnt
            report.layers_converted += 1

        out_ds.FlushCache()
        out_ds = None
        _replace_path_atomically(staged, target_path)
        _LOG.info("已完成 %s 格式转换: %s（%d 个图层，%d 条要素）", target_format.upper(), target_path, report.layers_converted, report.total_features)
        return report
    finally:
        out_ds = None
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _write_shapefiles(
    sources: list[MdbLayerSource],
    target_path: Path,
    options: ConversionOptions,
    progress_cb: Callable[[int, int, str], None] | None,
    token: CancellationToken | None,
) -> ConversionReport:
    """将一个或多个空间图层写入临时 Shapefile 后原子移入目标文件或目标目录。

    参数：
        sources (list[MdbLayerSource]): 空间图层数据源列表。
        target_path (Path): 单层 `.shp` 文件路径或批量输出目录路径。
        options (ConversionOptions): 转换配置选项（含 `shp_encoding` 与 `overwrite`）。
        progress_cb (Callable[[int, int, str], None] | None): 进度回调。
        token (CancellationToken | None): 取消令牌。

    返回：
        ConversionReport: 转换结果报告。
    """
    single_file_mode = _is_single_shp_file_target(target_path, len(sources))
    parent_dir = target_path.parent if single_file_mode else target_path
    parent_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="arclite_shp_", dir=str(parent_dir)))
    drv = ogr.GetDriverByName("ESRI Shapefile")
    enc_label = "GB18030" if options.shp_encoding.upper() == "GB18030" else "UTF-8"

    report = ConversionReport(target_path=target_path, target_format="shp")
    staged_pairs: list[tuple[Path, Path]] = []

    try:
        total_layers = max(1, len(sources))
        for l_idx, src in enumerate(sources):
            if token is not None:
                token.check()
            info = src.layer_info
            out_name = src.target_name or info.name
            if progress_cb:
                progress_cb(l_idx, total_layers, f"正在导出 Shapefile ({l_idx + 1}/{total_layers}): {out_name}")

            final_shp = target_path if single_file_mode else (target_path / f"{out_name}.shp")
            staged_shp = tmp_dir / final_shp.name

            out_ds = drv.CreateDataSource(str(staged_shp))
            if out_ds is None:
                raise EngineError(f"无法创建 Shapefile: {staged_shp}")

            try:
                srs = None
                if info.crs and info.crs.wkt:
                    srs = osr.SpatialReference()
                    srs.ImportFromWkt(info.crs.wkt)
                    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

                gtype = _ogr_geom_type(info.geometry_kind, info.has_z, info.has_m)
                out_lyr = out_ds.CreateLayer(
                    staged_shp.stem,
                    srs,
                    gtype,
                    options=[f"ENCODING={enc_label}"],
                )
                if out_lyr is None:
                    raise EngineError(f"创建 Shapefile 图层失败: {out_name}")

                export_fields = [
                    (fi, f)
                    for fi, f in enumerate(info.fields)
                    if f.name.lower() != info.fid_column.lower()
                    and f.name.lower() not in _SYSTEM_SKIP_FIELDS
                    and not is_system_field(f.name)
                ]
                for _, f in export_fields:
                    ot, ost = map_logical_to_ogr(f.field_type)
                    if ot == ogr.OFTBinary:
                        report.warnings.append(f"图层 '{out_name}' 的 BLOB 字段 '{f.name}' 已在 Shapefile 中跳过。")
                        continue
                    fd = ogr.FieldDefn(f.name, ot)
                    if ost != ogr.OFSTNone:
                        fd.SetSubType(ost)
                    if f.field_type == LogicalFieldType.TEXT:
                        fd.SetWidth(min(254, f.width or 50))
                    elif f.width > 0:
                        fd.SetWidth(f.width)
                    out_lyr.CreateField(fd)

                odefn = out_lyr.GetLayerDefn()
                valid_field_names = {odefn.GetFieldDefn(i).GetName() for i in range(odefn.GetFieldCount())}
                curve_cnt = 0
                for _, attrs, wkb, had_curves in src.features:
                    if token is not None:
                        token.check()
                    if had_curves:
                        curve_cnt += 1
                    feat = ogr.Feature(odefn)
                    for src_i, fspec in export_fields:
                        if fspec.name not in valid_field_names:
                            continue
                        val = attrs[src_i]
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
                    report.linearized_curve_counts[out_name] = curve_cnt
                out_ds.FlushCache()
            finally:
                out_ds = None

            # 显式写入 .cpg 确保 ArcMap / QGIS / ArcLite 无乱码识别编码
            staged_shp.with_suffix(".cpg").write_text(enc_label, encoding="ascii")
            staged_pairs.append((staged_shp, final_shp))
            report.layers_converted += 1

        # 全部成功后再逐个替换目标 Shapefile 伴生文件组
        for staged_shp, final_shp in staged_pairs:
            if options.overwrite:
                _remove_shp_companions(final_shp)
            for ext in _SHP_COMPANION_EXTS:
                src_f = staged_shp.with_suffix(ext)
                if src_f.exists():
                    os.replace(str(src_f), str(final_shp.with_suffix(ext)))
            report.output_files.append(final_shp)

        _LOG.info("已完成 Shapefile 转换: %s（%d 个图层，%d 条要素，编码=%s）", target_path, report.layers_converted, report.total_features, enc_label)
        return report
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _execute_conversion(
    sources: list[MdbLayerSource],
    planned_layers: list[tuple[str, str | None, LayerInfo]],
    target_path: Path,
    options: ConversionOptions,
    progress_cb: Callable[[int, int, str], None] | None,
    token: CancellationToken | None,
) -> ConversionReport:
    """执行预检校验并按目标格式分发至对应写入引擎。

    参数：
        sources (list[MdbLayerSource]): 统一图层数据源列表。
        planned_layers (list[tuple[str, str | None, LayerInfo]]): 预检计划元数据列表。
        target_path (Path): 输出目标路径。
        options (ConversionOptions): 转换配置选项。
        progress_cb (Callable[[int, int, str], None] | None): 进度回调。
        token (CancellationToken | None): 取消令牌。

    返回：
        ConversionReport: 转换结果报告。
    """
    errs = preflight_validate_conversion(planned_layers, target_path, options)
    if errs:
        raise ValidationError("转换前预检未通过：\n" + "\n".join(f"- {e}" for e in errs))

    if options.target_format == "shp":
        return _write_shapefiles(sources, target_path, options, progress_cb, token)

    if options.target_format == "mdb":
        mdb_res = write_layers_to_mdb(
            sources,
            target_path,
            mode=options.mdb_engine_mode,
            arcgis_python=options.arcgis_python_path,
            overwrite=options.overwrite,
            progress_cb=progress_cb,
            token=token,
        )
        return ConversionReport(
            target_path=mdb_res.target_path,
            target_format="mdb",
            layers_converted=mdb_res.layers_written,
            total_features=mdb_res.total_features,
            domains_migrated=mdb_res.domains_written,
            output_files=[mdb_res.target_path],
            mdb_engine_used=mdb_res.engine_used,
            linearized_curve_counts=mdb_res.linearized_curve_counts,
            warnings=mdb_res.warnings,
        )

    return _write_ogr_container(sources, target_path, options.target_format, progress_cb, token)


def _iter_engine_layer_flat(
    eng: BaseGeoEngine,
    layer_name: str,
    *,
    where_sql: str | None = None,
    selected_fids: list[int] | None = None,
    include_geom: bool = True,
    token: CancellationToken | None = None,
):
    """将引擎的批次要素迭代器展平为逐要素流式生成器。

    参数：
        eng (BaseGeoEngine): 已打开的源数据引擎。
        layer_name (str): 源图层名称。
        where_sql (str | None): 可选 SQL 筛选条件。
        selected_fids (list[int] | None): 可选限定 FID 列表。
        include_geom (bool): 是否读取几何。
        token (CancellationToken | None): 可选取消令牌。

    返回：
        Iterator[tuple[int, list[Any], bytes | None, bool]]: 逐要素迭代器。
    """
    for batch in eng.iter_features(
        layer_name,
        where_sql=where_sql,
        fids=selected_fids,
        include_geom=include_geom,
        token=token,
    ):
        for item in batch:
            yield item


def convert_engine_layers(
    source_engine: BaseGeoEngine,
    layer_names: list[str],
    target_path: Path,
    options: ConversionOptions,
    *,
    where_sql: str | None = None,
    selected_fids: list[int] | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    token: CancellationToken | None = None,
) -> ConversionReport:
    """将已挂载数据源引擎中的选定图层/表转换为目标格式（GDB / MDB / SHP / GPKG）。

    用途：
        供目录树右键、MDB 表结构一键转 GDB 及图层导出工具在现有 `DataSourceWorker` 线程内调用。
    用法：
        传入已打开的 `source_engine`、待转换 `layer_names`、目标路径与 `ConversionOptions`。

    参数：
        source_engine (BaseGeoEngine): 已打开的源数据引擎。
        layer_names (list[str]): 待转换的图层或纯属性表名称列表。
        target_path (Path): 输出目标路径。
        options (ConversionOptions): 转换配置选项。
        where_sql (str | None): 可选 SQL 筛选条件（单图层导出时使用）。
        selected_fids (list[int] | None): 可选指定 FID 列表（单图层选中导出时使用）。
        progress_cb (Callable[[int, int, str], None] | None): 可选进度回调。
        token (CancellationToken | None): 可选取消令牌。

    返回：
        ConversionReport: 转换汇总报告。
    """
    planned: list[tuple[str, str | None, LayerInfo]] = []
    sources: list[MdbLayerSource] = []

    for lname in layer_names:
        info = source_engine.get_layer_info(lname)
        out_ds = options.target_dataset if options.target_dataset else info.dataset_name
        planned.append((info.name, out_ds, info))
        sources.append(
            MdbLayerSource(
                layer_info=info,
                features=_iter_engine_layer_flat(
                    source_engine,
                    lname,
                    where_sql=where_sql,
                    selected_fids=selected_fids,
                    include_geom=(info.geometry_kind != GeometryKind.NONE),
                    token=token,
                ),
                target_name=info.name,
                target_dataset=out_ds,
            )
        )

    return _execute_conversion(sources, planned, target_path, options, progress_cb, token)


def convert_sources(
    items: list[ConversionInputItem],
    target_path: Path,
    options: ConversionOptions,
    *,
    progress_cb: Callable[[int, int, str], None] | None = None,
    token: CancellationToken | None = None,
) -> ConversionReport:
    """免挂载直接转换磁盘上的一个或多个源图层（支持多 SHP 合并、整库互转与批量拆分）。

    用途：
        供顶部“工具 -> 格式转换...”离线模式直接从磁盘路径读取并完成任意格式互转，
        执行完毕后确保立即释放全部源文件句柄。
    用法：
        先用 `inspect_conversion_sources()` 扫描并让用户勾选图层，再构造 `ConversionInputItem` 列表传入。

    参数：
        items (list[ConversionInputItem]): 待转换的源图层任务项列表。
        target_path (Path): 输出目标路径。
        options (ConversionOptions): 转换配置选项。
        progress_cb (Callable[[int, int, str], None] | None): 可选进度回调。
        token (CancellationToken | None): 可选取消令牌。

    返回：
        ConversionReport: 转换汇总报告。
    """
    if not items:
        raise ValidationError("未选择任何待转换的源图层。")

    engines: dict[str, BaseGeoEngine] = {}
    try:
        planned: list[tuple[str, str | None, LayerInfo]] = []
        sources: list[MdbLayerSource] = []

        for item in items:
            key = str(item.source_path.resolve()).lower()
            if key not in engines:
                engines[key] = _open_engine_for_path(item.source_path)
            eng = engines[key]
            info = eng.get_layer_info(item.layer_name)
            out_name = item.target_name or info.name
            out_ds = (
                item.target_dataset
                if item.target_dataset is not None
                else (options.target_dataset if options.target_dataset else info.dataset_name)
            )
            planned.append((out_name, out_ds, info))
            sources.append(
                MdbLayerSource(
                    layer_info=info,
                    features=_iter_engine_layer_flat(
                        eng,
                        item.layer_name,
                        where_sql=item.where_sql,
                        selected_fids=item.selected_fids,
                        include_geom=(info.geometry_kind != GeometryKind.NONE),
                        token=token,
                    ),
                    target_name=out_name,
                    target_dataset=out_ds,
                )
            )

        return _execute_conversion(sources, planned, target_path, options, progress_cb, token)
    finally:
        for eng in engines.values():
            try:
                eng.close()
            except Exception:
                pass
