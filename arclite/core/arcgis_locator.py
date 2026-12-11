"""ArcGIS Desktop 10.x（32 位 Python 2.7 + arcpy）运行环境探测工具。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ArcGis10Info:
    """探测到的本机 ArcGIS Desktop 10.x Python 环境信息。

    用途：
        封装可用于创建与写入 `.mdb` 个人地理数据库的 32 位 ArcGIS 10.x Python 解释器路径及版本号。
    用法：
        由 `detect_arcgis10_python()` 返回，供 `mdb_writer` 与 UI 状态栏展示。
    """

    python_exe: Path
    version: str
    source: str


def _parse_version_from_path(path: Path) -> str:
    """从目录或注册表路径中提取 ArcGIS 10.x 版本号文本。

    参数：
        path (Path): Python 解释器或其所在目录路径。

    返回：
        str: 版本号字符串（如 `"10.8"`），未匹配时返回 `"10.x"`。
    """
    m = re.search(r"10\.\d+", str(path))
    return m.group(0) if m else "10.x"


def _is_x64_arcgis_python(path: Path) -> bool:
    """判断路径是否为 64 位后台地理处理 Python（64 位无法写入 .mdb）。

    参数：
        path (Path): 待检查的 Python 路径。

    返回：
        bool: 属于 64 位 ArcGIS Python 目录时返回 True。
    """
    low = str(path).lower()
    return "arcgisx64" in low or "arcgispro" in low


def _validate_python_exe(path: Path) -> bool:
    """校验候选路径是否为实际存在的 32 位 ArcGIS 10.x python.exe。

    参数：
        path (Path): 候选解释器文件路径。

    返回：
        bool: 路径有效且非 64 位目录时返回 True。
    """
    if not path.is_file():
        return False
    if path.name.lower() != "python.exe":
        return False
    if _is_x64_arcgis_python(path):
        return False
    return True


def _scan_registry_candidates() -> list[tuple[str, Path]]:
    """从 Windows 注册表读取已安装的 ArcGIS Desktop 10.x 对应 Python 路径。

    返回：
        list[tuple[str, Path]]: 按版本降序排列的 `(版本号, python.exe 路径)` 列表。
    """
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []

    found: list[tuple[str, Path]] = []
    # 1. 检查 Python10.x 注册表项中的 PythonDir
    for root_path in (
        r"SOFTWARE\WOW6432Node\ESRI",
        r"SOFTWARE\ESRI",
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root_path) as esri_key:
                idx = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(esri_key, idx)
                    except OSError:
                        break
                    idx += 1
                    m = re.match(r"^Python(10\.\d+)$", sub_name, re.IGNORECASE)
                    if not m:
                        continue
                    ver = m.group(1)
                    try:
                        with winreg.OpenKey(esri_key, sub_name) as py_key:
                            py_dir, _ = winreg.QueryValueEx(py_key, "PythonDir")
                            if py_dir:
                                base = Path(str(py_dir))
                                for cand in (
                                    base / f"ArcGIS{ver}" / "python.exe",
                                    base / "python.exe",
                                ):
                                    if _validate_python_exe(cand):
                                        found.append((ver, cand))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def _scan_filesystem_candidates() -> list[tuple[str, Path]]:
    """扫描常见安装盘符下的 `Python27\\ArcGIS10.*\\python.exe`。

    返回：
        list[tuple[str, Path]]: `(版本号, python.exe 路径)` 列表。
    """
    found: list[tuple[str, Path]] = []
    for drive in ("C:", "D:", "E:", "F:"):
        py27 = Path(f"{drive}\\Python27")
        if not py27.is_dir():
            continue
        try:
            for child in py27.iterdir():
                if not child.is_dir():
                    continue
                m = re.match(r"^ArcGIS(10\.\d+)$", child.name, re.IGNORECASE)
                if not m:
                    continue
                exe = child / "python.exe"
                if _validate_python_exe(exe):
                    found.append((m.group(1), exe))
        except OSError:
            continue
    return found


def _version_sort_key(ver: str) -> tuple[int, ...]:
    """将版本号文本转换为可比较的整数元组。

    参数：
        ver (str): 版本号字符串（如 `"10.8"`）。

    返回：
        tuple[int, ...]: 版本号数字元组。
    """
    parts = [int(p) for p in re.findall(r"\d+", ver)]
    return tuple(parts) if parts else (0,)


def detect_arcgis10_python(custom_path: str | None = None) -> ArcGis10Info | None:
    """探测本机可用于写入 `.mdb` 的 ArcGIS Desktop 10.x 32 位 Python 解释器。

    用途：
        优先检查用户手动指定的路径，其次探测 Windows 注册表与常见安装目录，
        并自动忽略无法写入 `.mdb` 的 64 位后台地理处理或 ArcGIS Pro 解释器。
    用法：
        传入可选的 `custom_path`（来自界面或配置）；若找到有效解释器则返回 `ArcGis10Info`，否则返回 None。

    参数：
        custom_path (str | None): 可选用户自定义 `python.exe` 路径；为空时执行自动扫描。

    返回：
        ArcGis10Info | None: 探测到的 ArcGIS 10.x Python 环境信息；未找到时返回 None。
    """
    if custom_path is not None and custom_path.strip():
        cand = Path(custom_path.strip())
        if _validate_python_exe(cand):
            return ArcGis10Info(
                python_exe=cand,
                version=_parse_version_from_path(cand),
                source="自定义路径",
            )
        return None

    candidates: list[tuple[str, Path, str]] = []
    for ver, exe in _scan_registry_candidates():
        candidates.append((ver, exe, "注册表自动探测"))
    for ver, exe in _scan_filesystem_candidates():
        candidates.append((ver, exe, "标准目录探测"))

    if not candidates:
        return None

    # 去重并按版本号降序选择最新 10.x（如 10.8 > 10.6 > 10.2）
    dedup: dict[str, tuple[str, Path, str]] = {}
    for ver, exe, src in candidates:
        key = str(exe.resolve()).lower()
        if key not in dedup:
            dedup[key] = (ver, exe, src)

    best_ver, best_exe, best_src = max(dedup.values(), key=lambda item: _version_sort_key(item[0]))
    return ArcGis10Info(python_exe=best_exe, version=best_ver, source=best_src)
