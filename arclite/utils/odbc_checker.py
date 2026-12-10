"""64-bit Microsoft Access ODBC driver detection and quiet UAC installation helper."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pyodbc

ACCESS_DRIVER_NAME = "Microsoft Access Driver (*.mdb, *.accdb)"


def is_access_driver_ready() -> bool:
    """Return True if the 64-bit Access ODBC driver is available to this process."""
    try:
        installed = {d.strip() for d in pyodbc.drivers()}
        return ACCESS_DRIVER_NAME in installed
    except Exception:
        return False


def find_redist_installer() -> Path | None:
    """查找随程序附带的 64 位 Access 驱动安装包（兼容目录版与单文件便携版）。

    用法：
        在冻结（PyInstaller）环境下，优先查找可执行文件同级目录的
        ``redist/accessdatabaseengine_X64.exe``，若不存在则回退查找单文件解压目录
        ``sys._MEIPASS/redist/accessdatabaseengine_X64.exe``；开发环境下查找当前工作目录。

    参数：
        无。

    返回：
        Path | None: 找到的安装包绝对路径；若未随包附带则返回 None。
    """
    if getattr(sys, "frozen", False):
        candidates = [Path(sys.executable).parent / "redist" / "accessdatabaseengine_X64.exe"]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "redist" / "accessdatabaseengine_X64.exe")
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return None
    candidate = Path.cwd() / "redist" / "accessdatabaseengine_X64.exe"
    return candidate if candidate.exists() else None


def install_access_driver_quiet(installer_path: Path) -> bool:
    """Run Access Database Engine X64 installer with /quiet via UAC elevation."""
    ps_cmd = (
        f'Start-Process -FilePath "{installer_path}" '
        f'-ArgumentList "/quiet" -Verb RunAs -Wait'
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=True)
    return is_access_driver_ready()
