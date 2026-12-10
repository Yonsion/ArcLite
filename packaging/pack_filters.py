"""PyInstaller 单文件/目录打包瘦身过滤与 MKL 残留检测工具。"""

from __future__ import annotations

import os
from typing import Iterable

# 明确不需要打入 ArcLite 的冗余 Qt/OpenGL 软件渲染动态库前缀或文件名（全小写匹配）
_EXCLUDED_BINARY_EXACT = {
    "opengl32sw.dll",
    "qpdf.dll",
}

_EXCLUDED_BINARY_PREFIXES = (
    "qt6webengine",
    "qt6quick",
    "qt6qml",
    "qt6pdf",
    "qt6multimedia",
    "qt63d",
    "qt6designer",
    "qt6charts",
    "qt6graphs",
    "qt6shadertools",
    "qt6virtualkeyboard",
    "qt6bluetooth",
    "qt6sensors",
    "qt6websockets",
    "qt6sql",
    "qt6help",
    "qt6test",
    "qt6remoteobjects",
    "qt6scxml",
    "qt6statemachine",
    "qt6spatialaudio",
    "qt6texttospeech",
)

# 仅保留简体中文与英文 Qt 翻译文件，剔除其余几十种语言包
_KEPT_TRANSLATION_SUFFIXES = (
    "_zh_cn.qm",
    "_zh.qm",
    "_en.qm",
    "_en_us.qm",
)


def _should_drop_binary(dest_rel: str) -> bool:
    """判断某个二进制目标路径是否属于可安全剔除的冗余组件。

    用法：
        由 filter_binaries 内部调用，基于目标文件名做大小写不敏感匹配。

    参数：
        dest_rel (str): PyInstaller 条目的目标相对路径（entry[0]）。

    返回：
        bool: 若属于冗余 Qt/软件渲染动态库则返回 True，否则返回 False。
    """
    norm = dest_rel.replace("\\", "/")
    fname = os.path.basename(norm).lower()
    if fname in _EXCLUDED_BINARY_EXACT:
        return True
    if any(fname.startswith(prefix) for prefix in _EXCLUDED_BINARY_PREFIXES):
        return True
    return False


def filter_binaries(entries: Iterable[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """对 PyInstaller 收集的 binaries 执行重复 DLL 去重与冗余 Qt 组件剔除。

    用法：
        在 ArcLite.spec 中于 Analysis 完成后调用：``a.binaries = filter_binaries(a.binaries)``。
        一方面去除已在根目录存在的 ``gdal_dlls/`` 同名副本，另一方面剔除未使用的 Qt 模块
        与 ``opengl32sw.dll``，大幅缩小单文件便携版体积并加快解压启动速度。

    参数：
        entries (Iterable[tuple[str, str, str]]): PyInstaller TOC 二进制条目集合 ``(dest, src, kind)``。

    返回：
        list[tuple[str, str, str]]: 过滤并去重后的二进制条目列表。
    """
    items = list(entries)
    root_dlls = {
        os.path.basename(dest).lower()
        for dest, _src, _kind in items
        if os.path.dirname(dest.replace("\\", "/")) == ""
    }

    result: list[tuple[str, str, str]] = []
    for entry in items:
        dest_norm = entry[0].replace("\\", "/")
        parent = os.path.dirname(dest_norm)
        fname_lower = os.path.basename(dest_norm).lower()

        # 去掉已在根目录自动收集过的 gdal_dlls 同名重复 DLL
        if parent == "gdal_dlls" and fname_lower in root_dlls:
            continue
        if _should_drop_binary(dest_norm):
            continue
        result.append(entry)
    return result


def filter_datas(entries: Iterable[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """对 PyInstaller 收集的 datas 执行瘦身过滤，仅保留必要中英文 Qt 翻译。

    用法：
        在 ArcLite.spec 中于 Analysis 完成后调用：``a.datas = filter_datas(a.datas)``。

    参数：
        entries (Iterable[tuple[str, str, str]]): PyInstaller TOC 数据条目集合 ``(dest, src, kind)``。

    返回：
        list[tuple[str, str, str]]: 过滤后的数据条目列表。
    """
    result: list[tuple[str, str, str]] = []
    for entry in entries:
        dest_norm = entry[0].replace("\\", "/").lower()
        if "/translations/" in f"/{dest_norm}" and dest_norm.endswith(".qm"):
            if not dest_norm.endswith(_KEPT_TRANSLATION_SUFFIXES):
                continue
        result.append(entry)
    return result


def detect_mkl_binaries(entries: Iterable[tuple[str, str, str]]) -> list[str]:
    """检测 binaries 中是否混入庞大的 Intel MKL 动态库（用于构建期风险提醒）。

    用法：
        若 conda 构建环境未指定 ``libblas=*=*openblas``，numpy 可能拉入 500MB+ 的 MKL DLL；
        本函数不直接强制删除正在被链接的 MKL（避免运行时崩溃），而是返回命中的文件名列表，
        由 spec/构建脚本在构建阶段给出醒目的瘦身建议。

    参数：
        entries (Iterable[tuple[str, str, str]]): PyInstaller TOC 二进制条目集合。

    返回：
        list[str]: 按名称排序的 MKL 动态库文件名列表。
    """
    found = sorted(
        {
            os.path.basename(dest.replace("\\", "/"))
            for dest, _src, _kind in entries
            if os.path.basename(dest.replace("\\", "/")).lower().startswith("mkl_")
        }
    )
    return found
