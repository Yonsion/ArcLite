"""Tests for frozen GIS runtime hook isolating GDAL/PROJ from polluted host env."""

from __future__ import annotations

import os
from pathlib import Path

from rthook_gis import configure_frozen_gis_env


def test_rthook_overrides_polluted_host_proj_and_gdal_env(tmp_path: Path, monkeypatch):
    for sub in ("gdal_dlls", "proj_data", "gdal_data", "gdal_plugins"):
        (tmp_path / sub).mkdir()
    monkeypatch.setenv("PROJ_LIB", r"C:\FakeOldArcGIS\proj")
    monkeypatch.setenv("PROJ_DATA", r"C:\FakeOldPostGIS\proj")
    monkeypatch.setenv("PROJ_NETWORK", "ON")

    applied = configure_frozen_gis_env(str(tmp_path))
    assert os.environ["PROJ_DATA"] == str(tmp_path / "proj_data")
    assert os.environ["PROJ_LIB"] == str(tmp_path / "proj_data")
    assert os.environ["GDAL_DATA"] == str(tmp_path / "gdal_data")
    assert os.environ["GDAL_DRIVER_PATH"] == str(tmp_path / "gdal_plugins")
    assert os.environ["PROJ_NETWORK"] == "OFF"
    assert applied["PROJ_DATA"] == str(tmp_path / "proj_data")
