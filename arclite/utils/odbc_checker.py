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
    """Locate bundled accessdatabaseengine_X64.exe next to executable or project root."""
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
    candidate = base / "redist" / "accessdatabaseengine_X64.exe"
    return candidate if candidate.exists() else None


def install_access_driver_quiet(installer_path: Path) -> bool:
    """Run Access Database Engine X64 installer with /quiet via UAC elevation."""
    ps_cmd = (
        f'Start-Process -FilePath "{installer_path}" '
        f'-ArgumentList "/quiet" -Verb RunAs -Wait'
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=True)
    return is_access_driver_ready()
