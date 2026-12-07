"""PyInstaller runtime hook isolating GDAL/PROJ DLLs and data dirs from host env."""

from __future__ import annotations

import os
import sys


def configure_frozen_gis_env(base_dir: str) -> dict[str, str]:
    """Register bundled GDAL DLLs and override host PROJ/GDAL env variables."""
    applied: dict[str, str] = {}

    gdal_dll_dir = os.path.join(base_dir, "gdal_dlls")
    if os.path.isdir(gdal_dll_dir):
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(gdal_dll_dir)
        os.environ["PATH"] = gdal_dll_dir + os.pathsep + os.environ.get("PATH", "")
        applied["GDAL_DLL_DIR"] = gdal_dll_dir

    proj_dir = os.path.join(base_dir, "proj_data")
    gdal_data_dir = os.path.join(base_dir, "gdal_data")
    gdal_plugins_dir = os.path.join(base_dir, "gdal_plugins")

    os.environ["PROJ_DATA"] = proj_dir
    os.environ["PROJ_LIB"] = proj_dir
    os.environ["GDAL_DATA"] = gdal_data_dir
    os.environ["PROJ_NETWORK"] = "OFF"

    applied["PROJ_DATA"] = proj_dir
    applied["PROJ_LIB"] = proj_dir
    applied["GDAL_DATA"] = gdal_data_dir
    applied["PROJ_NETWORK"] = "OFF"

    if os.path.isdir(gdal_plugins_dir):
        os.environ["GDAL_DRIVER_PATH"] = gdal_plugins_dir
        applied["GDAL_DRIVER_PATH"] = gdal_plugins_dir

    return applied


if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    configure_frozen_gis_env(sys._MEIPASS)
