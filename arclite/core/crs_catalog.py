"""离线坐标系目录、EPSG 检索、PRJ/WKT 解析、自定义高斯投影与分带推荐工具。"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from osgeo import gdal, osr

from arclite.core.engine_mdb import _extract_epsg_code
from arclite.core.errors import ValidationError
from arclite.core.models import CrsInfo

gdal.UseExceptions()

_DATUM_EPSG_MAP: dict[str, tuple[int, str]] = {
    "CGCS2000": (4490, "CGCS2000"),
    "XIAN80": (4610, "Xian 1980"),
    "BEIJING54": (4214, "Beijing 1954"),
}


@dataclass(frozen=True)
class CrsCatalogItem:
    """坐标系目录条目模型。

    用途：
        表示常用预设或最近使用的坐标系条目，供坐标系选择器分组展示与快速选取。
    用法：
        由 `get_common_presets()` 生成，或在 UI 中包装最近使用列表项。
    """

    name: str
    epsg: int | None
    wkt: str
    category: str
    is_projected: bool
    unit_name: str
    area_of_use: str = ""


@dataclass(frozen=True)
class CrsRecommendation:
    """智能分带推荐结果模型。

    用途：
        承载根据源图层空间范围计算得到的推荐坐标系、展示标签及推荐依据说明。
    用法：
        由 `recommend_cgcs2000_zones()` 返回并在弹窗中渲染为一键选用按钮。
    """

    crs: CrsInfo
    label: str
    reason: str


def srs_from_crs_info(crs: CrsInfo) -> osr.SpatialReference:
    """将领域模型 `CrsInfo` 转换为传统 GIS 轴序的 OSR 空间参考对象。

    用途：
        统一所有重投影、试算与分带推荐中的空间参考构建入口，强制采用 `(X/Lon, Y/Lat)` 轴序。
    用法：
        优先导入 `crs.wkt`（兼容标准 WKT 与 Esri WKT），失败时回退使用 `crs.epsg`。

    参数：
        crs (CrsInfo): 待转换的坐标系信息对象。

    返回：
        osr.SpatialReference: 已初始化并设置传统 GIS 轴序的空间参考对象。
    """
    srs = osr.SpatialReference()
    imported = False
    wkt = (crs.wkt or "").strip()
    if wkt:
        try:
            if srs.ImportFromWkt(wkt) == 0:
                imported = True
        except Exception:
            imported = False
        if not imported:
            try:
                if srs.ImportFromESRI([wkt]) == 0:
                    imported = True
            except Exception:
                imported = False
    if not imported and crs.epsg is not None and crs.epsg > 0:
        try:
            if srs.ImportFromEPSG(int(crs.epsg)) == 0:
                imported = True
        except Exception:
            imported = False
    if not imported:
        raise ValidationError(f"无法解析坐标系定义: {crs.name}")
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def crs_info_from_srs(srs: osr.SpatialReference, fallback_wkid: int | None = None) -> CrsInfo:
    """从 OSR 空间参考对象提取标准化 `CrsInfo`。

    用途：
        提取坐标系名称、自动识别 EPSG 编码、投影类型、单位名称与 WKT 文本。
    用法：
        对已解析的 `osr.SpatialReference` 调用本函数，返回不可变的 `CrsInfo` 对象。

    参数：
        srs (osr.SpatialReference): 已导入定义的空间参考对象。
        fallback_wkid (int | None): 可选兜底 WKID/EPSG 编码。

    返回：
        CrsInfo: 标准化坐标系信息模型。
    """
    srs_copy = srs.Clone()
    srs_copy.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    epsg = _extract_epsg_code(srs_copy, fallback_wkid=fallback_wkid)
    is_proj = bool(srs_copy.IsProjected())
    unit = srs_copy.GetLinearUnitsName() if is_proj else srs_copy.GetAngularUnitsName()
    return CrsInfo(
        name=srs_copy.GetName() or (f"EPSG:{epsg}" if epsg else "未命名坐标系"),
        epsg=epsg,
        wkt=srs_copy.ExportToWkt() or "",
        is_projected=is_proj,
        unit_name=unit or "",
    )


def build_crs_info_from_epsg(epsg: int) -> CrsInfo:
    """根据标准 EPSG 编码构建 `CrsInfo`。

    用途：
        通过内置离线 PROJ 数据库按 EPSG 编号加载坐标系定义。
    用法：
        传入正整数 EPSG 编码（如 `4490`、`4526`），无效编码将抛出 `ValidationError`。

    参数：
        epsg (int): 标准 EPSG 整数编号。

    返回：
        CrsInfo: 对应的标准化坐标系信息。
    """
    if epsg <= 0:
        raise ValidationError(f"无效的 EPSG 编码: {epsg}")
    srs = osr.SpatialReference()
    try:
        rc = srs.ImportFromEPSG(int(epsg))
    except Exception as exc:
        raise ValidationError(f"无法加载 EPSG:{epsg} 坐标系: {exc}") from exc
    if rc != 0:
        raise ValidationError(f"无法加载 EPSG:{epsg} 坐标系")
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return crs_info_from_srs(srs, fallback_wkid=int(epsg))


def parse_crs_from_wkt(wkt: str) -> CrsInfo:
    """解析标准 WKT 或 Esri WKT 文本并构建 `CrsInfo`。

    用途：
        校验并解析用户粘贴的 WKT 或从外部文件读取的空间参考定义。
    用法：
        先尝试 `ImportFromWkt`，失败后再尝试 `ImportFromESRI`，均失败则抛出 `ValidationError`。

    参数：
        wkt (str): 空间参考 WKT 字符串。

    返回：
        CrsInfo: 解析成功的坐标系信息对象。
    """
    cleaned = (wkt or "").strip()
    if not cleaned:
        raise ValidationError("WKT 文本不能为空。")
    srs = osr.SpatialReference()
    imported = False
    try:
        if srs.ImportFromWkt(cleaned) == 0:
            imported = True
    except Exception:
        imported = False
    if not imported:
        try:
            if srs.ImportFromESRI([cleaned]) == 0:
                imported = True
        except Exception:
            imported = False
    if not imported:
        raise ValidationError("无法识别的 WKT / PRJ 坐标系定义，请检查格式是否完整。")
    if not srs.IsGeographic() and not srs.IsProjected():
        raise ValidationError("仅支持地理坐标系或投影坐标系。")
    return crs_info_from_srs(srs)


def load_crs_from_prj(prj_path: Path) -> CrsInfo:
    """从 `.prj` 文件读取并解析坐标系定义。

    用途：
        支持用户在坐标系选择器中直接导入外部 Shapefile 配套的 `.prj` 文件。
    用法：
        依次尝试 UTF-8 与 GB18030 解码文件内容后调用 `parse_crs_from_wkt()`。

    参数：
        prj_path (Path): `.prj` 文件路径。

    返回：
        CrsInfo: 解析得到的坐标系信息对象。
    """
    if not prj_path.exists() or not prj_path.is_file():
        raise ValidationError(f"PRJ 文件不存在: {prj_path}")
    raw = prj_path.read_bytes()
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    return parse_crs_from_wkt(text)


def _preset_item(epsg: int, category: str, alias: str | None = None, area: str = "") -> CrsCatalogItem | None:
    """按 EPSG 构造常用预设目录条目，失败时返回 None。

    参数：
        epsg (int): EPSG 编码。
        category (str): 分组名称。
        alias (str | None): 可选中文说明名称。
        area (str): 可选适用区域描述。

    返回：
        CrsCatalogItem | None: 构建成功返回条目对象，失败返回 None。
    """
    try:
        info = build_crs_info_from_epsg(epsg)
    except ValidationError:
        return None
    return CrsCatalogItem(
        name=alias or info.name,
        epsg=info.epsg,
        wkt=info.wkt,
        category=category,
        is_projected=info.is_projected,
        unit_name=info.unit_name,
        area_of_use=area,
    )


@lru_cache(maxsize=1)
def get_common_presets() -> tuple[CrsCatalogItem, ...]:
    """获取国内测绘与通用 GIS 高频坐标系预设列表（带内存缓存）。

    用途：
        在坐标系选择器中直接置顶展示常用坐标系，免去逐一搜索。
    用法：
        无参数调用，返回包含地理/通用投影、CGCS2000 3度带（含带号/无带号）与 6度带的元组。

    参数：
        无

    返回：
        tuple[CrsCatalogItem, ...]: 常用坐标系预设条目元组。
    """
    items: list[CrsCatalogItem] = []

    base_specs = [
        (4490, "常用地理 / 通用投影", "CGCS2000 (地理坐标系, 度)", "中国 2000 国家大地坐标系"),
        (4326, "常用地理 / 通用投影", "WGS 84 (地理坐标系, 度)", "全球通用 / GeoJSON 标准"),
        (3857, "常用地理 / 通用投影", "WGS 84 / Web Mercator (米)", "互联网电子地图常用投影"),
        (4610, "常用地理 / 通用投影", "西安 80 / Xian 1980 (地理坐标系, 度)", "1980 西安坐标系"),
        (4214, "常用地理 / 通用投影", "北京 54 / Beijing 1954 (地理坐标系, 度)", "1954 北京坐标系"),
    ]
    for code, cat, alias, area in base_specs:
        it = _preset_item(code, cat, alias, area)
        if it is not None:
            items.append(it)

    # CGCS2000 3度带（含带号 EPSG:4513..4533 -> 25..45带，中央经线 75E..135E）
    for zone in range(25, 46):
        cm = zone * 3
        code = 4513 + (zone - 25)
        it = _preset_item(
            code,
            "CGCS2000 3度带 (含带号)",
            f"CGCS2000 / 3度带第 {zone} 带 (含带号, {cm}°E)",
            f"中央经线 {cm}°E，东伪偏移 {zone}500000m",
        )
        if it is not None:
            items.append(it)

    # CGCS2000 3度带（无带号 EPSG:4534..4554 -> 25..45带）
    for zone in range(25, 46):
        cm = zone * 3
        code = 4534 + (zone - 25)
        it = _preset_item(
            code,
            "CGCS2000 3度带 (无带号)",
            f"CGCS2000 / 3度带 {cm}°E (无带号)",
            f"中央经线 {cm}°E，东伪偏移 500000m",
        )
        if it is not None:
            items.append(it)

    # CGCS2000 6度带（含带号 4491..4501 -> 13..23带；无带号 4502..4512）
    for zone in range(13, 24):
        cm = zone * 6 - 3
        it_z = _preset_item(
            4491 + (zone - 13),
            "CGCS2000 6度带",
            f"CGCS2000 / 6度带第 {zone} 带 (含带号, {cm}°E)",
            f"中央经线 {cm}°E",
        )
        if it_z is not None:
            items.append(it_z)
        it_nz = _preset_item(
            4502 + (zone - 13),
            "CGCS2000 6度带",
            f"CGCS2000 / 6度带 {cm}°E (无带号)",
            f"中央经线 {cm}°E",
        )
        if it_nz is not None:
            items.append(it_nz)

    return tuple(items)


@lru_cache(maxsize=1)
def _load_all_epsg_entries() -> tuple[dict[str, Any], ...]:
    """懒加载并缓存离线 EPSG 地理与投影坐标系清单。

    返回：
        tuple[dict[str, Any], ...]: 轻量化的 EPSG 检索索引元组。
    """
    allowed_types = {
        osr.OSR_CRS_TYPE_GEOGRAPHIC_2D,
        osr.OSR_CRS_TYPE_GEOGRAPHIC_3D,
        osr.OSR_CRS_TYPE_PROJECTED,
    }
    raw_list = osr.GetCRSInfoListFromDatabase("EPSG") or []
    entries: list[dict[str, Any]] = []
    for info in raw_list:
        if getattr(info, "deprecated", False):
            continue
        crs_type = getattr(info, "type", None)
        if crs_type not in allowed_types:
            continue
        code_str = str(getattr(info, "code", "") or "")
        if not code_str.isdigit():
            continue
        name = str(getattr(info, "name", "") or "")
        area = str(getattr(info, "area_name", "") or "")
        is_proj = crs_type == osr.OSR_CRS_TYPE_PROJECTED
        entries.append(
            {
                "epsg": int(code_str),
                "code_str": code_str,
                "name": name,
                "name_lower": name.lower(),
                "area_of_use": area,
                "area_lower": area.lower(),
                "is_projected": is_proj,
            }
        )
    return tuple(entries)


def search_epsg_database(query: str, limit: int = 80) -> list[dict[str, Any]]:
    """在离线 EPSG 数据库中按编号或关键词模糊检索坐标系。

    用途：
        支撑坐标系选择器的实时搜索功能，无需联网即可检索全部标准地理与投影坐标系。
    用法：
        传入空格分隔的检索关键词（如 `"4526"`、`"CGCS2000 114"`、`"UTM 50N"`）。

    参数：
        query (str): 搜索关键词或 EPSG 编号。
        limit (int): 返回最大条数，默认 80。

    返回：
        list[dict[str, Any]]: 匹配的坐标系摘要字典列表（含 `epsg`、`name`、`is_projected`、`area_of_use`）。
    """
    q = (query or "").strip().lower()
    if not q:
        return []
    tokens = [t for t in q.split() if t]
    entries = _load_all_epsg_entries()

    exact: list[dict[str, Any]] = []
    prefix: list[dict[str, Any]] = []
    matched: list[dict[str, Any]] = []

    for entry in entries:
        if len(tokens) == 1 and tokens[0].isdigit():
            tok = tokens[0]
            if entry["code_str"] == tok:
                exact.append(entry)
                continue
            if entry["code_str"].startswith(tok):
                prefix.append(entry)
                continue
        haystack = f"{entry['code_str']} {entry['name_lower']} {entry['area_lower']}"
        if all(tok in haystack for tok in tokens):
            matched.append(entry)

    combined = exact + prefix + matched
    return [
        {
            "epsg": item["epsg"],
            "name": item["name"],
            "is_projected": item["is_projected"],
            "area_of_use": item["area_of_use"],
        }
        for item in combined[: max(1, limit)]
    ]


def build_custom_gauss_kruger_crs(
    datum: Literal["CGCS2000", "XIAN80", "BEIJING54"],
    central_meridian: float,
    false_easting: float = 500000.0,
    false_northing: float = 0.0,
    scale_factor: float = 1.0,
    custom_name: str | None = None,
) -> CrsInfo:
    """根据基准面与自定义中央子午线生成高斯-克吕格（横轴墨卡托）投影坐标系。

    用途：
        满足测绘工程中非标准分带（任意中央经线、自定义东伪偏移或比例因子）的高斯投影需求。
    用法：
        选择基准面（CGCS2000 / XIAN80 / BEIJING54）并指定中央子午线经度与偏移参数即可生成。

    参数：
        datum (Literal["CGCS2000", "XIAN80", "BEIJING54"]): 基准面标识。
        central_meridian (float): 中央子午线经度（范围 -180 到 180）。
        false_easting (float): 东伪偏移（米），默认 500000.0。
        false_northing (float): 北伪偏移（米），默认 0.0。
        scale_factor (float): 比例因子，默认 1.0。
        custom_name (str | None): 可选自定义投影名称。

    返回：
        CrsInfo: 生成的自定义投影坐标系信息对象。
    """
    if datum not in _DATUM_EPSG_MAP:
        raise ValidationError(f"不支持的基准面: {datum}")
    if not (-180.0 <= central_meridian <= 180.0):
        raise ValidationError("中央子午线必须在 -180° 至 180° 之间。")
    if scale_factor <= 0.0:
        raise ValidationError("比例因子必须大于 0。")

    geog_epsg, datum_label = _DATUM_EPSG_MAP[datum]
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(geog_epsg)
    proj_name = (custom_name or "").strip() or f"{datum_label} / Gauss-Kruger CM {central_meridian:g}E"
    srs.SetProjCS(proj_name)
    srs.SetTM(0.0, float(central_meridian), float(scale_factor), float(false_easting), float(false_northing))
    srs.SetLinearUnits("metre", 1.0)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return CrsInfo(
        name=proj_name,
        epsg=None,
        wkt=srs.ExportToWkt() or "",
        is_projected=True,
        unit_name="metre",
    )


def recommend_cgcs2000_zones(
    extent: tuple[float, float, float, float] | None,
    src_crs: CrsInfo | None,
) -> tuple[list[CrsRecommendation], str | None]:
    """根据图层空间范围与源坐标系智能推荐 CGCS2000 3度带投影。

    用途：
        计算图层中心点经度，自动推荐含带号与无带号两种 CGCS2000 3度带高斯投影；
        若源坐标系缺失但坐标落在国内经纬度区间，则给出指定地理坐标系的友好提示。
    用法：
        在打开坐标系转化弹窗或选择器时传入 `layer_info.extent` 与当前源 CRS 调用。

    参数：
        extent (tuple[float, float, float, float] | None): 图层范围 `(xmin, ymin, xmax, ymax)`。
        src_crs (CrsInfo | None): 当前源坐标系，可为 None。

    返回：
        tuple[list[CrsRecommendation], str | None]: (推荐坐标系列表, 可选启发式提示文案)。
    """
    if extent is None:
        return [], None
    xmin, ymin, xmax, ymax = extent
    cx = (xmin + xmax) * 0.5
    cy = (ymin + ymax) * 0.5

    lon: float | None = None
    hint: str | None = None

    if src_crs is not None:
        try:
            src_srs = srs_from_crs_info(src_crs)
            dst_srs = osr.SpatialReference()
            dst_srs.ImportFromEPSG(4490)
            dst_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            ct = osr.CoordinateTransformation(src_srs, dst_srs)
            tx, ty, _ = ct.TransformPoint(cx, cy)
            if -180.0 <= tx <= 180.0 and -90.0 <= ty <= 90.0:
                lon = float(tx)
        except Exception:
            lon = None
    elif 73.0 <= cx <= 136.0 and 3.0 <= cy <= 54.0:
        lon = float(cx)
        hint = "检测到坐标范围疑似中国境内经纬度，建议先指定源坐标系为 CGCS2000 (EPSG:4490) 或 WGS 84 (EPSG:4326)。"

    if lon is None or not (73.5 <= lon <= 136.5):
        return [], hint

    zone = max(25, min(45, int((lon + 1.5) // 3)))
    cm = zone * 3
    epsg_with_zone = 4513 + (zone - 25)
    epsg_no_zone = 4534 + (zone - 25)

    recs: list[CrsRecommendation] = []
    for epsg, suffix in ((epsg_with_zone, "含带号"), (epsg_no_zone, "无带号")):
        try:
            crs = build_crs_info_from_epsg(epsg)
            recs.append(
                CrsRecommendation(
                    crs=crs,
                    label=f"CGCS2000 3度带第 {zone} 带 ({suffix}, EPSG:{epsg})",
                    reason=f"图层中心经度约 {lon:.2f}°，最接近中央经线 {cm}°E",
                )
            )
        except ValidationError:
            continue

    return recs, hint
