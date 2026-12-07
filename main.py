"""ArcLite desktop application entry point."""

from __future__ import annotations

import os
import sys
import traceback

# Enforce offline PROJ & frozen GIS env before any GIS/Qt imports
if getattr(sys, "frozen", False):
    try:
        import rthook_gis

        if hasattr(sys, "_MEIPASS"):
            rthook_gis.configure_frozen_gis_env(sys._MEIPASS)
    except Exception:
        pass
else:
    os.environ.setdefault("PROJ_NETWORK", "OFF")

# CRITICAL: Always import PySide6 before osgeo/GDAL on Windows
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from arclite.ui.main_window import MainWindow
from arclite.utils.logger import get_logger, setup_logging
from arclite.utils.settings import AppSettings


def _run_self_check(out_path: str) -> int:
    try:
        from pathlib import Path
        from osgeo import gdal, ogr, osr
        import openpyxl
        import pyodbc
        import shapely

        srs = osr.SpatialReference()
        epsg_rc = srs.ImportFromEPSG(4526)
        has_fgdb = ogr.GetDriverByName("OpenFileGDB") is not None
        lines = [
            "OK",
            f"GDAL={gdal.__version__}",
            f"OpenFileGDB={has_fgdb}",
            f"EPSG4526={epsg_rc}",
            f"PROJ_DATA={os.environ.get('PROJ_DATA', '')}",
            f"PROJ_LIB={os.environ.get('PROJ_LIB', '')}",
            f"PROJ_NETWORK={os.environ.get('PROJ_NETWORK', '')}",
            f"SHAPELY={shapely.__version__}",
            f"OPENPYXL={openpyxl.__version__}",
            f"PYODBC={pyodbc.version}",
        ]
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 0 if (has_fgdb and epsg_rc == 0) else 2
    except Exception:
        from pathlib import Path

        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(traceback.format_exc(), encoding="utf-8")
        return 1


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--self-check":
        return _run_self_check(sys.argv[2])

    setup_logging()
    log = get_logger("arclite.main")
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("ArcLite")
    app.setApplicationVersion("1.0.0")

    def _excepthook(exc_type, exc_val, exc_tb) -> None:
        err_txt = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
        log.error("未捕获异常:\n%s", err_txt)
        QMessageBox.critical(None, "ArcLite 异常", f"{exc_val}")

    sys.excepthook = _excepthook

    settings = AppSettings.load()
    win = MainWindow(settings=settings)
    win.show()

    # Optional CLI argument to open a GDB/MDB/GPKG/SHP directly
    if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):
        win.open_path(sys.argv[1])

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
