"""核心矢量重投影引擎（支持单图层与整库批量转换、七参数 Helmert 管线及弹性容错）。"""

from __future__ import annotations

import math
import shutil
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterator, Literal

from osgeo import gdal, ogr, osr

from arclite.core.crs_catalog import srs_from_crs_info
from arclite.core.data_exporter import ExportScope
from arclite.core.engine_base import BaseGeoEngine, CancellationToken
from arclite.core.engine_ogr import _set_ogr_field, map_logical_to_ogr
from arclite.core.errors import EngineError, ValidationError
from arclite.core.mdb_upgrader import _add_domain_to_gdb, _ogr_geom_type
from arclite.core.mdb_writer import MdbLayerSource, write_layers_to_mdb
from arclite.core.models import CrsInfo, GeometryKind, LayerInfo, LogicalFieldType
from arclite.utils.logger import get_logger

gdal.UseExceptions()

_LOG = get_logger("arclite.core.reprojector")

_SYSTEM_SKIP_FIELDS = frozenset({"shape", "geom", "geometry", "shape_length", "shape_area"})
_SHP_COMPANION_EXTS = (".shp", ".dbf", ".shx", ".prj", ".cpg", ".sbn", ".sbx", ".qix", ".fix")


@dataclass(frozen=True)
class DatumTransformParams:
    """三参数 / 七参数 Helmert 基准面转换参数模型。

    用途：
        在跨基准面（如北京54 / 西安80 ↔ CGCS2000）精确转换时，指定地心平移、旋转与尺度因子。
    用法：
        设置 `enabled=True` 及对应参数，传入 `build_coordinate_transform`、`reproject_layer` 或
        `reproject_datasource`。平移单位为米，旋转单位为角秒，尺度单位为 ppm。
    """

    enabled: bool = False
    dx: float = 0.0
    dy: float = 0.0
    dz: float = 0.0
    rx: float = 0.0
    ry: float = 0.0
    rz: float = 0.0
    ds: float = 0.0
    convention: Literal["position_vector", "coordinate_frame"] = "position_vector"

    def is_active(self) -> bool:
        """判断当前是否启用了非零基准转换参数。

        返回：
            bool: 当 `enabled` 为 True 且任意参数非零时返回 True。
        """
        if not self.enabled:
            return False
        return any(
            abs(v) > 1e-15
            for v in (self.dx, self.dy, self.dz, self.rx, self.ry, self.rz, self.ds)
        )


class MissingSourceCrsMode(str, Enum):
    """整库批量转换遇到缺失源坐标系图层时的处理策略。

    用途：
        控制无空间参考空间图层的跳过或兜底指定行为。
    """

    USE_DEFAULT = "USE_DEFAULT"
    SKIP = "SKIP"


@dataclass
class ReprojectReport:
    """坐标系转化执行结果汇总报告。

    用途：
        记录输出路径、图层处理计数、要素转换与跳过计数、值域迁移及告警明细。
    用法：
        由 `reproject_layer()` 或 `reproject_datasource()` 返回供 UI 弹窗展示。
    """

    target_path: Path
    layers_processed: int = 0
    layers_reprojected: int = 0
    layers_copied_as_is: int = 0
    layers_skipped: int = 0
    total_features: int = 0
    skipped_features: int = 0
    domains_migrated: int = 0
    mdb_engine_used: str | None = None
    linearized_curve_counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def is_same_crs(
    src_crs: CrsInfo,
    dst_crs: CrsInfo,
    datum_params: DatumTransformParams | None = None,
) -> bool:
    """判断源坐标系与目标坐标系是否等价。

    用途：
        在整库转换时识别无需重投影的图层，直接执行无损原样拷贝。
    用法：
        若启用了七参数/三参数则始终返回 False；否则调用 OSR `IsSame()` 判定。

    参数：
        src_crs (CrsInfo): 源坐标系信息。
        dst_crs (CrsInfo): 目标坐标系信息。
        datum_params (DatumTransformParams | None): 可选基准转换参数。

    返回：
        bool: 等价且未启用七参数时返回 True。
    """
    if datum_params is not None and datum_params.is_active():
        return False
    if src_crs.epsg is not None and dst_crs.epsg is not None and src_crs.epsg == dst_crs.epsg:
        return True
    try:
        src_srs = srs_from_crs_info(src_crs)
        dst_srs = srs_from_crs_info(dst_crs)
        return bool(src_srs.IsSame(dst_srs))
    except Exception:
        return False


def _clean_proj4_for_pipeline(srs: osr.SpatialReference) -> str:
    """清理 PROJ4 字符串用于构建确定性 Helmert Pipeline。

    参数：
        srs (osr.SpatialReference): 空间参考对象。

    返回：
        str: 去除隐式 datum/towgs84/nadgrids 并显式补齐椭球参数的 PROJ4 字符串。
    """
    raw = (srs.ExportToProj4() or "").strip()
    if not raw:
        raise ValidationError(f"无法导出坐标系 PROJ 定义: {srs.GetName()}")
    drop_prefixes = ("+no_defs", "+wktext", "+towgs84=", "+nadgrids=", "+datum=")
    kept = [tok for tok in raw.split() if not tok.startswith(drop_prefixes)]
    has_ellps = any(tok.startswith(("+a=", "+ellps=", "+R=")) for tok in kept)
    if not has_ellps:
        a = srs.GetSemiMajor()
        b = srs.GetSemiMinor()
        kept.append(f"+a={a:.12g}")
        kept.append(f"+b={b:.12g}")
    return " ".join(kept)


def build_coordinate_transform(
    src_crs: CrsInfo,
    dst_crs: CrsInfo,
    datum_params: DatumTransformParams | None = None,
) -> osr.CoordinateTransformation:
    """构建源坐标系到目标坐标系的 OSR 坐标转换器。

    用途：
        统一标准 PROJ 转换与带三参数/七参数 Helmert PROJ Pipeline 转换的创建逻辑。
    用法：
        自动保证传统 GIS `(X/Lon, Y/Lat)` 轴序，并在启用七参数时保留 Z 高程维度。

    参数：
        src_crs (CrsInfo): 源坐标系信息。
        dst_crs (CrsInfo): 目标坐标系信息。
        datum_params (DatumTransformParams | None): 可选七参数/三参数配置。

    返回：
        osr.CoordinateTransformation: 可直接用于 `TransformPoint` 与 `geom.Transform` 的转换对象。
    """
    src_srs = srs_from_crs_info(src_crs)
    dst_srs = srs_from_crs_info(dst_crs)

    if datum_params is None or not datum_params.is_active():
        try:
            return osr.CoordinateTransformation(src_srs, dst_srs)
        except Exception as exc:
            raise ValidationError(f"无法构建坐标转换关系: {exc}") from exc

    # 启用七参数/三参数时，显式构造离线 PROJ Pipeline，并使用 (None, None, opts) 避免 GDAL 二次翻转轴序
    src_a = src_srs.GetSemiMajor()
    src_b = src_srs.GetSemiMinor()
    dst_a = dst_srs.GetSemiMajor()
    dst_b = dst_srs.GetSemiMinor()

    steps: list[str] = ["+proj=pipeline"]
    if src_srs.IsProjected():
        src_p4 = _clean_proj4_for_pipeline(src_srs)
        steps.append(f"+step +inv {src_p4}")
    else:
        steps.append("+step +proj=unitconvert +xy_in=deg +xy_out=rad")

    steps.append("+step +proj=push +v_3")
    steps.append(f"+step +proj=cart +a={src_a:.12g} +b={src_b:.12g}")
    steps.append(
        "+step +proj=helmert "
        f"+x={datum_params.dx:.10g} +y={datum_params.dy:.10g} +z={datum_params.dz:.10g} "
        f"+rx={datum_params.rx:.10g} +ry={datum_params.ry:.10g} +rz={datum_params.rz:.10g} "
        f"+s={datum_params.ds:.10g} +convention={datum_params.convention}"
    )
    steps.append(f"+step +inv +proj=cart +a={dst_a:.12g} +b={dst_b:.12g}")
    steps.append("+step +proj=pop +v_3")

    if dst_srs.IsProjected():
        dst_p4 = _clean_proj4_for_pipeline(dst_srs)
        steps.append(f"+step {dst_p4}")
    else:
        steps.append("+step +proj=unitconvert +xy_in=rad +xy_out=deg")

    pipeline = " ".join(steps)
    try:
        opts = osr.CoordinateTransformationOptions()
        opts.SetOperation(pipeline)
        return osr.CoordinateTransformation(None, None, opts)
    except Exception as exc:
        raise ValidationError(f"构造七参数转换管线失败: {exc}") from exc


def preview_transform_point(
    x: float,
    y: float,
    src_crs: CrsInfo,
    dst_crs: CrsInfo,
    datum_params: DatumTransformParams | None = None,
) -> tuple[float, float]:
    """执行单点坐标试算预览。

    用途：
        在弹窗中实时向用户展示样本点重投影前后的坐标对比，便于快速核对参数与源 CRS。
    用法：
        传入样本点 `(x, y)`、源/目标 CRS 及可选七参数，返回转换后 `(nx, ny)`。

    参数：
        x (float): 源 X 坐标或经度。
        y (float): 源 Y 坐标或纬度。
        src_crs (CrsInfo): 源坐标系信息。
        dst_crs (CrsInfo): 目标坐标系信息。
        datum_params (DatumTransformParams | None): 可选七参数。

    返回：
        tuple[float, float]: 转换后的 `(nx, ny)` 坐标。
    """
    ct = build_coordinate_transform(src_crs, dst_crs, datum_params=datum_params)
    nx, ny, _ = ct.TransformPoint(float(x), float(y), 0.0)
    if not (math.isfinite(nx) and math.isfinite(ny)):
        raise ValidationError("试算结果出现无效数值 (NaN/Inf)，请检查源坐标系与参数。")
    return float(nx), float(ny)


def _transform_geometry_safe(
    wkb: bytes,
    ct: osr.CoordinateTransformation | None,
) -> tuple[ogr.Geometry | None, str | None]:
    """安全解码并重投影单条 WKB 几何。

    参数：
        wkb (bytes): 源几何 WKB 字节流。
        ct (osr.CoordinateTransformation | None): 坐标转换对象，None 表示仅解码不变换。

    返回：
        tuple[ogr.Geometry | None, str | None]: (转换后的 OGR 几何对象, 错误描述或 None)。
    """
    try:
        geom = ogr.CreateGeometryFromWkb(wkb)
    except Exception as exc:
        return None, f"WKB 解码失败: {exc}"
    if geom is None:
        return None, "无法解析 WKB 几何"
    if ct is not None:
        try:
            rc = geom.Transform(ct)
            if rc != 0:
                return None, f"GDAL 几何转换返回错误码 {rc}"
        except Exception as exc:
            return None, str(exc)
    try:
        if geom.IsEmpty():
            return None, "转换后几何为空"
        env = geom.GetEnvelope()
        if not all(math.isfinite(v) for v in env):
            return None, "转换后几何坐标包含 NaN 或 Inf"
    except Exception as exc:
        return None, f"几何校验失败: {exc}"
    return geom, None


def _cleanup_output_path(path: Path, fmt: str) -> None:
    """安全清理指定输出路径（含 `.gdb` 目录与 `.shp` 伴生文件）。

    参数：
        path (Path): 目标输出路径。
        fmt (str): 格式标识（`gdb`/`gpkg`/`shp`/`geojson`）。

    返回：
        None
    """
    try:
        if fmt == "gdb":
            if path.exists():
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
            return
        if fmt == "shp":
            for ext in _SHP_COMPANION_EXTS:
                comp = path.with_suffix(ext)
                if comp.exists():
                    comp.unlink(missing_ok=True)
            return
        if path.exists():
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
    except Exception as exc:
        _LOG.warning("清理输出路径失败 (%s): %s", path, exc)


def _prepare_output_path(path: Path, fmt: str, overwrite: bool) -> None:
    """校验并准备输出路径，若已存在且允许覆盖则先清理。

    参数：
        path (Path): 输出路径。
        fmt (str): 目标格式。
        overwrite (bool): 是否允许覆盖已存在目标。

    返回：
        None
    """
    if path.exists():
        if not overwrite:
            raise EngineError(f"目标路径已存在: {path}")
        _cleanup_output_path(path, fmt)
    path.parent.mkdir(parents=True, exist_ok=True)


def _create_layer_fields(
    out_lyr: ogr.Layer,
    info: LayerInfo,
    target_format: str,
    migrated_domains: set[str],
    warnings: list[str],
) -> list[tuple[int, object]]:
    """在目标 OGR 图层中创建非系统字段并记录格式兼容性告警。

    参数：
        out_lyr (ogr.Layer): 目标 OGR 图层。
        info (LayerInfo): 源图层元数据。
        target_format (str): 目标格式。
        migrated_domains (set[str]): 已写入目标库的值域名称集合。
        warnings (list[str]): 告警收集列表。

    返回：
        list[tuple[int, FieldSpec]]: `(源字段索引, 字段规格)` 列表。
    """
    export_fields = [
        (idx, f)
        for idx, f in enumerate(info.fields)
        if f.name.lower() != info.fid_column.lower() and f.name.lower() not in _SYSTEM_SKIP_FIELDS
    ]
    truncated_names: list[str] = []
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
        if target_format == "gdb":
            if f.alias and hasattr(fd, "SetAlternativeName"):
                fd.SetAlternativeName(f.alias)
            if f.domain_name and f.domain_name in migrated_domains and hasattr(fd, "SetDomainName"):
                fd.SetDomainName(f.domain_name)
        if target_format == "shp" and len(f.name.encode("utf-8")) > 10:
            truncated_names.append(f.name)
        out_lyr.CreateField(fd)

    if truncated_names:
        warnings.append(
            f"图层 '{info.name}' 输出为 Shapefile，以下超长字段名将被 DBF 截断（最多 10 字节）: {', '.join(truncated_names[:6])}"
        )
    return export_fields


def _iter_reprojected_layer_rows(
    source_engine: BaseGeoEngine,
    layer_name: str,
    *,
    is_spatial: bool,
    ct: osr.CoordinateTransformation | None,
    report: ReprojectReport,
    where_sql: str | None = None,
    fids: list[int] | None = None,
    token: CancellationToken | None = None,
    max_warn: int = 20,
) -> Iterator[tuple[int, list[Any], bytes | None, bool]]:
    """流式读取并重投影单个图层要素，产出可供 `MdbLayerSource` 消费的 WKB 要素流。

    参数：
        source_engine (BaseGeoEngine): 已打开的源数据引擎。
        layer_name (str): 源图层或纯属性表名称。
        is_spatial (bool): 是否为空间图层。
        ct (osr.CoordinateTransformation | None): 坐标转换器；同坐标系或纯属性表时为 None。
        report (ReprojectReport): 用于累加跳过计数、曲线离散化统计与告警的报告对象。
        where_sql (str | None): 可选 SQL 筛选条件。
        fids (list[int] | None): 可选限定 FID 列表。
        token (CancellationToken | None): 可选取消令牌。
        max_warn (int): 单层明细告警条数上限。

    返回：
        Iterator[tuple[int, list[Any], bytes | None, bool]]: 转换后的逐要素生成器。
    """
    curve_cnt = 0
    skipped_here = 0
    warn_cnt = 0
    for batch in source_engine.iter_features(
        layer_name,
        where_sql=where_sql,
        fids=fids,
        include_geom=is_spatial,
        token=token,
    ):
        for fid, attrs, wkb, had_curves in batch:
            if token is not None:
                token.check()
            if had_curves:
                curve_cnt += 1

            out_wkb: bytes | None = None
            if is_spatial:
                if not wkb:
                    skipped_here += 1
                    report.skipped_features += 1
                    if warn_cnt < max_warn and len(report.warnings) < 40:
                        report.warnings.append(f"图层 '{layer_name}' FID={fid} 几何为空，已跳过。")
                        warn_cnt += 1
                    continue
                geom, geom_err = _transform_geometry_safe(wkb, ct)
                if geom is None:
                    skipped_here += 1
                    report.skipped_features += 1
                    if warn_cnt < max_warn and len(report.warnings) < 40:
                        report.warnings.append(f"图层 '{layer_name}' FID={fid} 转换失败已跳过: {geom_err}")
                        warn_cnt += 1
                    continue
                out_wkb = bytes(geom.ExportToIsoWkb(ogr.wkbNDR))

            yield (fid, attrs, out_wkb, had_curves)

    if skipped_here > max_warn:
        report.warnings.append(f"图层 '{layer_name}' 共跳过 {skipped_here} 条异常几何要素。")
    if curve_cnt > 0:
        report.linearized_curve_counts[layer_name] = curve_cnt


def reproject_layer(
    source_engine: BaseGeoEngine,
    layer_name: str,
    target_crs: CrsInfo,
    output_path: Path,
    target_format: Literal["gdb", "gpkg", "mdb", "shp", "geojson"],
    scope: ExportScope = ExportScope.ALL,
    where_sql: str | None = None,
    selected_fids: list[int] | None = None,
    source_crs_override: CrsInfo | None = None,
    datum_params: DatumTransformParams | None = None,
    overwrite: bool = False,
    progress_cb: Callable[[int, int, str], None] | None = None,
    token: CancellationToken | None = None,
    *,
    mdb_engine_mode: Literal["auto", "arcpy", "pyodbc"] = "auto",
    arcgis_python_path: str | None = None,
) -> ReprojectReport:
    """执行单图层矢量重投影并输出为新的 GIS 文件或数据库。

    用途：
        将单个空间图层从源坐标系（或用户手动覆盖的源坐标系）转换至目标坐标系，
        支持全部记录、SQL 筛选结果或选中记录，并输出为 `.gdb` / `.gpkg` / `.mdb` / `.shp` / `.geojson`。
    用法：
        通常在 `DataSourceWorker` 后台线程中调用，传入 `progress_cb` 与 `token` 支撑进度与取消。

    参数：
        source_engine (BaseGeoEngine): 已打开的源数据引擎。
        layer_name (str): 源图层名称。
        target_crs (CrsInfo): 目标坐标系信息。
        output_path (Path): 输出文件路径（或 `.gdb` 文件夹路径）。
        target_format (Literal["gdb", "gpkg", "mdb", "shp", "geojson"]): 输出格式。
        scope (ExportScope): 转换记录范围（全部 / 筛选 / 选中）。
        where_sql (str | None): 当 `scope=FILTERED` 时的 SQL 条件。
        selected_fids (list[int] | None): 当 `scope=SELECTED` 时的 FID 列表。
        source_crs_override (CrsInfo | None): 手动指定或覆盖的源坐标系。
        datum_params (DatumTransformParams | None): 可选七参数/三参数配置。
        overwrite (bool): 目标已存在时是否覆盖。
        progress_cb (Callable[[int, int, str], None] | None): 进度回调 `(done, total, msg)`。
        token (CancellationToken | None): 取消令牌。
        mdb_engine_mode (Literal["auto", "arcpy", "pyodbc"]): 输出 `.mdb` 时的写入引擎模式。
        arcgis_python_path (str | None): 可选自定义 ArcGIS 10.x Python 路径。

    返回：
        ReprojectReport: 转换结果汇总报告。
    """
    info = source_engine.get_layer_info(layer_name)
    if info.geometry_kind == GeometryKind.NONE:
        raise ValidationError(f"图层 '{layer_name}' 为纯属性表，无几何图形可转换。")

    effective_src = source_crs_override or info.crs
    if effective_src is None:
        raise ValidationError(f"图层 '{layer_name}' 缺少源坐标系定义，请先手动指定源坐标系。")

    fids: list[int] | None = None
    eff_where: str | None = None
    if scope == ExportScope.SELECTED:
        fids = list(selected_fids or [])
    elif scope == ExportScope.FILTERED:
        eff_where = where_sql

    ct = None if is_same_crs(effective_src, target_crs, datum_params) else build_coordinate_transform(
        effective_src, target_crs, datum_params=datum_params
    )

    if target_format == "mdb":
        if output_path.exists() and not overwrite:
            raise EngineError(f"目标路径已存在: {output_path}")
        report = ReprojectReport(target_path=output_path)
        new_info = replace(info, crs=target_crs, extent=None)
        src = MdbLayerSource(
            layer_info=new_info,
            features=_iter_reprojected_layer_rows(
                source_engine,
                layer_name,
                is_spatial=True,
                ct=ct,
                report=report,
                where_sql=eff_where,
                fids=fids,
                token=token,
            ),
        )
        mdb_res = write_layers_to_mdb(
            [src],
            output_path,
            mode=mdb_engine_mode,
            arcgis_python=arcgis_python_path,
            overwrite=overwrite,
            progress_cb=progress_cb,
            token=token,
        )
        report.layers_processed = 1
        if ct is None:
            report.layers_copied_as_is = 1
        else:
            report.layers_reprojected = 1
        report.total_features = mdb_res.total_features
        report.domains_migrated = mdb_res.domains_written
        report.mdb_engine_used = mdb_res.engine_used
        report.warnings.extend(mdb_res.warnings)
        _LOG.info(
            "单图层重投影至 MDB 完成: %s -> %s (引擎=%s, 成功 %d 条, 跳过 %d 条)",
            layer_name,
            output_path,
            mdb_res.engine_used,
            report.total_features,
            report.skipped_features,
        )
        return report

    dst_srs = srs_from_crs_info(target_crs)

    _prepare_output_path(output_path, target_format, overwrite)
    drv_map = {
        "gdb": "OpenFileGDB",
        "gpkg": "GPKG",
        "shp": "ESRI Shapefile",
        "geojson": "GeoJSON",
    }
    drv = ogr.GetDriverByName(drv_map[target_format])
    out_ds = drv.CreateDataSource(str(output_path))
    if out_ds is None:
        raise EngineError(f"无法创建目标输出文件: {output_path}")

    report = ReprojectReport(target_path=output_path)
    migrated_domains: set[str] = set()
    completed_ok = False

    try:
        if target_format == "gdb":
            for dname, dom in info.domains.items():
                try:
                    if _add_domain_to_gdb(out_ds, dom):
                        migrated_domains.add(dname)
                        report.domains_migrated += 1
                except Exception as exc:
                    report.warnings.append(f"值域 '{dname}' 迁移失败: {exc}")

        opts: list[str] = []
        if target_format == "gdb" and info.dataset_name:
            opts.append(f"FEATURE_DATASET={info.dataset_name}")
        elif target_format == "shp":
            opts.append("ENCODING=UTF-8")
        elif target_format == "geojson" and target_crs.epsg != 4326:
            opts.append("RFC7946=NO")
            report.warnings.append(
                f"当前 GeoJSON 目标坐标系为 {target_crs.name}（非 EPSG:4326），部分轻量工具可能默认按 WGS84 解析。"
            )

        gtype = _ogr_geom_type(info.geometry_kind, info.has_z, info.has_m)
        out_lyr = out_ds.CreateLayer(info.name, dst_srs, gtype, options=opts)
        if out_lyr is None:
            raise EngineError(f"创建目标图层失败: {info.name}")

        export_fields = _create_layer_fields(out_lyr, info, target_format, migrated_domains, report.warnings)
        odefn = out_lyr.GetLayerDefn()

        total_est = len(fids) if fids is not None else max(1, info.feature_count)
        curve_cnt = 0
        warn_fid_cnt = 0

        for batch in source_engine.iter_features(
            layer_name,
            where_sql=eff_where,
            fids=fids,
            include_geom=True,
            token=token,
        ):
            for fid, attrs, wkb, had_curves in batch:
                if token is not None:
                    token.check()
                if had_curves:
                    curve_cnt += 1

                if not wkb:
                    report.skipped_features += 1
                    if warn_fid_cnt < 20:
                        report.warnings.append(f"图层 '{layer_name}' FID={fid} 几何为空，已跳过。")
                        warn_fid_cnt += 1
                    continue

                geom, geom_err = _transform_geometry_safe(wkb, ct)
                if geom is None:
                    report.skipped_features += 1
                    if warn_fid_cnt < 20:
                        report.warnings.append(f"图层 '{layer_name}' FID={fid} 转换失败已跳过: {geom_err}")
                        warn_fid_cnt += 1
                    continue

                feat = ogr.Feature(odefn)
                for src_idx, fspec in export_fields:
                    val = attrs[src_idx]
                    if val is None or val == "<BLOB>":
                        feat.SetFieldNull(fspec.name)
                    else:
                        _set_ogr_field(feat, fspec.name, val, fspec)
                feat.SetGeometry(geom)
                out_lyr.CreateFeature(feat)
                report.total_features += 1
                if progress_cb and report.total_features % 200 == 0:
                    progress_cb(report.total_features, total_est, f"正在转换 {layer_name}: {report.total_features} 条要素")

        if report.skipped_features > 20:
            report.warnings.append(f"图层 '{layer_name}' 共跳过 {report.skipped_features} 条异常几何要素（仅展示前 20 条明细）。")
        if curve_cnt > 0:
            report.linearized_curve_counts[layer_name] = curve_cnt
        report.layers_processed = 1
        if ct is None:
            report.layers_copied_as_is = 1
        else:
            report.layers_reprojected = 1
        out_ds.FlushCache()
        completed_ok = True
        if progress_cb:
            progress_cb(total_est, total_est, f"图层 '{layer_name}' 转换完成")
    finally:
        out_ds = None
        if not completed_ok:
            _cleanup_output_path(output_path, target_format)

    _LOG.info(
        "单图层重投影完成: %s -> %s (成功 %d 条, 跳过 %d 条)",
        layer_name,
        output_path,
        report.total_features,
        report.skipped_features,
    )
    return report


def reproject_datasource(
    source_engine: BaseGeoEngine,
    layer_names: list[str],
    target_crs: CrsInfo,
    target_path: Path,
    target_format: Literal["gdb", "gpkg", "mdb"] = "gdb",
    overwrite: bool = False,
    missing_crs_mode: MissingSourceCrsMode = MissingSourceCrsMode.SKIP,
    default_source_crs: CrsInfo | None = None,
    override_all_source_crs: CrsInfo | None = None,
    datum_params: DatumTransformParams | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    token: CancellationToken | None = None,
    *,
    mdb_engine_mode: Literal["auto", "arcpy", "pyodbc"] = "auto",
    arcgis_python_path: str | None = None,
) -> ReprojectReport:
    """执行整库/多图层批量坐标系转化并输出为新的 `.gdb` / `.gpkg` / `.mdb` 数据库。

    用途：
        批量重投影数据源内勾选的空间图层，同时完整保留纯属性表、要素集结构、字段别名、
        值域定义与 Z/M 维度，并自动处理同坐标系原样复制与缺失坐标系策略。
    用法：
        通常在 `DataSourceWorker` 后台线程中调用；若任务被取消或异常中断会自动清理半成品输出。

    参数：
        source_engine (BaseGeoEngine): 已打开的源数据引擎。
        layer_names (list[str]): 待处理的图层与表名称列表。
        target_crs (CrsInfo): 目标坐标系信息。
        target_path (Path): 输出数据库路径（`.gdb` / `.gpkg` / `.mdb`）。
        target_format (Literal["gdb", "gpkg", "mdb"]): 输出数据库格式。
        overwrite (bool): 目标已存在时是否覆盖。
        missing_crs_mode (MissingSourceCrsMode): 缺失源 CRS 图层的处理模式（跳过或统一兜底）。
        default_source_crs (CrsInfo | None): 当 `missing_crs_mode=USE_DEFAULT` 时使用的源坐标系。
        override_all_source_crs (CrsInfo | None): 强制覆盖所有空间图层的源坐标系（可选）。
        datum_params (DatumTransformParams | None): 可选七参数/三参数配置。
        progress_cb (Callable[[int, int, str], None] | None): 进度回调 `(done, total, msg)`。
        token (CancellationToken | None): 取消令牌。
        mdb_engine_mode (Literal["auto", "arcpy", "pyodbc"]): 输出 `.mdb` 时的写入引擎模式。
        arcgis_python_path (str | None): 可选自定义 ArcGIS 10.x Python 路径。

    返回：
        ReprojectReport: 整库转换结果汇总报告。
    """
    if not layer_names:
        raise ValidationError("请至少选择一个图层或表。")
    if missing_crs_mode == MissingSourceCrsMode.USE_DEFAULT and default_source_crs is None and override_all_source_crs is None:
        raise ValidationError("选择“使用统一源坐标系”时，必须指定默认源坐标系。")

    if target_format == "mdb":
        if target_path.exists() and not overwrite:
            raise EngineError(f"目标路径已存在: {target_path}")
        report = ReprojectReport(target_path=target_path)
        ct_cache: dict[str, osr.CoordinateTransformation] = {}
        mdb_sources: list[MdbLayerSource] = []

        for lname in layer_names:
            if token is not None:
                token.check()
            info: LayerInfo = source_engine.get_layer_info(lname)
            is_spatial = info.geometry_kind != GeometryKind.NONE
            ct: osr.CoordinateTransformation | None = None

            if is_spatial:
                effective_src = override_all_source_crs or info.crs
                if effective_src is None:
                    if missing_crs_mode == MissingSourceCrsMode.USE_DEFAULT:
                        effective_src = default_source_crs
                    else:
                        report.layers_skipped += 1
                        report.warnings.append(f"图层 '{lname}' 缺少源坐标系，已按策略跳过。")
                        continue
                if not is_same_crs(effective_src, target_crs, datum_params):
                    cache_key = f"{effective_src.epsg or ''}|{effective_src.wkt}"
                    ct = ct_cache.get(cache_key)
                    if ct is None:
                        ct = build_coordinate_transform(effective_src, target_crs, datum_params=datum_params)
                        ct_cache[cache_key] = ct
                new_info = replace(info, crs=target_crs, extent=None)
            else:
                new_info = info

            report.layers_processed += 1
            if not is_spatial or ct is None:
                report.layers_copied_as_is += 1
            else:
                report.layers_reprojected += 1

            mdb_sources.append(
                MdbLayerSource(
                    layer_info=new_info,
                    features=_iter_reprojected_layer_rows(
                        source_engine,
                        lname,
                        is_spatial=is_spatial,
                        ct=ct,
                        report=report,
                        token=token,
                    ),
                )
            )

        if not mdb_sources:
            raise ValidationError("所选图层均因缺少源坐标系被跳过，未生成目标 MDB。")

        mdb_res = write_layers_to_mdb(
            mdb_sources,
            target_path,
            mode=mdb_engine_mode,
            arcgis_python=arcgis_python_path,
            overwrite=overwrite,
            progress_cb=progress_cb,
            token=token,
        )
        report.total_features = mdb_res.total_features
        report.domains_migrated = mdb_res.domains_written
        report.mdb_engine_used = mdb_res.engine_used
        report.warnings.extend(mdb_res.warnings)
        _LOG.info(
            "整库批量重投影至 MDB 完成: %s (引擎=%s, 重投影 %d 层, 原样复制 %d 层, 跳过 %d 层, 要素 %d 条)",
            target_path,
            mdb_res.engine_used,
            report.layers_reprojected,
            report.layers_copied_as_is,
            report.layers_skipped,
            report.total_features,
        )
        return report

    _prepare_output_path(target_path, target_format, overwrite)
    drv_name = "OpenFileGDB" if target_format == "gdb" else "GPKG"
    drv = ogr.GetDriverByName(drv_name)
    out_ds = drv.CreateDataSource(str(target_path))
    if out_ds is None:
        raise EngineError(f"无法创建目标数据库: {target_path}")

    dst_srs = srs_from_crs_info(target_crs)
    report = ReprojectReport(target_path=target_path)
    migrated_domains: set[str] = set()
    ct_cache: dict[str, osr.CoordinateTransformation] = {}
    completed_ok = False

    try:
        total_layers = max(1, len(layer_names))
        for l_idx, lname in enumerate(layer_names):
            if token is not None:
                token.check()
            if progress_cb:
                progress_cb(l_idx, total_layers, f"正在处理 ({l_idx + 1}/{total_layers}): {lname}")

            info: LayerInfo = source_engine.get_layer_info(lname)
            is_spatial = info.geometry_kind != GeometryKind.NONE

            effective_src: CrsInfo | None = None
            ct: osr.CoordinateTransformation | None = None
            layer_srs: osr.SpatialReference | None = None

            if is_spatial:
                effective_src = override_all_source_crs or info.crs
                if effective_src is None:
                    if missing_crs_mode == MissingSourceCrsMode.USE_DEFAULT:
                        effective_src = default_source_crs
                    else:
                        report.layers_skipped += 1
                        report.warnings.append(f"图层 '{lname}' 缺少源坐标系，已按策略跳过。")
                        continue

                if is_same_crs(effective_src, target_crs, datum_params):
                    ct = None
                    layer_srs = dst_srs
                else:
                    cache_key = f"{effective_src.epsg or ''}|{effective_src.wkt}"
                    ct = ct_cache.get(cache_key)
                    if ct is None:
                        ct = build_coordinate_transform(effective_src, target_crs, datum_params=datum_params)
                        ct_cache[cache_key] = ct
                    layer_srs = dst_srs

            if target_format == "gdb":
                for dname, dom in info.domains.items():
                    if dname not in migrated_domains:
                        try:
                            if _add_domain_to_gdb(out_ds, dom):
                                migrated_domains.add(dname)
                                report.domains_migrated += 1
                            else:
                                report.warnings.append(f"值域 '{dname}' 未能写入目标 GDB。")
                        except Exception as exc:
                            report.warnings.append(f"值域 '{dname}' 迁移失败: {exc}")

            opts: list[str] = []
            if target_format == "gdb" and info.dataset_name:
                opts.append(f"FEATURE_DATASET={info.dataset_name}")

            geom_type = _ogr_geom_type(info.geometry_kind, info.has_z, info.has_m)
            out_lyr = out_ds.CreateLayer(info.name, layer_srs, geom_type, options=opts)
            if out_lyr is None:
                raise EngineError(f"创建目标图层失败: {info.name}")

            export_fields = _create_layer_fields(out_lyr, info, target_format, migrated_domains, report.warnings)
            odefn = out_lyr.GetLayerDefn()

            curve_cnt = 0
            layer_skipped_feats = 0
            for batch in source_engine.iter_features(lname, include_geom=is_spatial, token=token):
                for fid, attrs, wkb, had_curves in batch:
                    if token is not None:
                        token.check()
                    if had_curves:
                        curve_cnt += 1

                    geom: ogr.Geometry | None = None
                    if is_spatial:
                        if not wkb:
                            layer_skipped_feats += 1
                            report.skipped_features += 1
                            if len(report.warnings) < 40:
                                report.warnings.append(f"图层 '{lname}' FID={fid} 几何为空，已跳过。")
                            continue
                        geom, geom_err = _transform_geometry_safe(wkb, ct)
                        if geom is None:
                            layer_skipped_feats += 1
                            report.skipped_features += 1
                            if len(report.warnings) < 40:
                                report.warnings.append(f"图层 '{lname}' FID={fid} 转换失败已跳过: {geom_err}")
                            continue

                    feat = ogr.Feature(odefn)
                    for src_idx, fspec in export_fields:
                        val = attrs[src_idx]
                        if val is None or val == "<BLOB>":
                            feat.SetFieldNull(fspec.name)
                        else:
                            _set_ogr_field(feat, fspec.name, val, fspec)
                    if geom is not None:
                        feat.SetGeometry(geom)
                    out_lyr.CreateFeature(feat)
                    report.total_features += 1

            if layer_skipped_feats > 0:
                report.warnings.append(f"图层 '{lname}' 共跳过 {layer_skipped_feats} 条异常几何要素。")
            if curve_cnt > 0:
                report.linearized_curve_counts[lname] = curve_cnt

            report.layers_processed += 1
            if not is_spatial or ct is None:
                report.layers_copied_as_is += 1
            else:
                report.layers_reprojected += 1

        out_ds.FlushCache()
        completed_ok = True
        if progress_cb:
            progress_cb(total_layers, total_layers, "整库坐标系转化完成")
    finally:
        out_ds = None
        if not completed_ok:
            _cleanup_output_path(target_path, target_format)

    _LOG.info(
        "整库批量重投影完成: %s (重投影 %d 层, 原样复制 %d 层, 跳过 %d 层, 要素 %d 条)",
        target_path,
        report.layers_reprojected,
        report.layers_copied_as_is,
        report.layers_skipped,
        report.total_features,
    )
    return report
