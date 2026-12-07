"""ArcLite desktop application entry point."""

from __future__ import annotations

import os
import sys
import traceback

# Enforce offline PROJ & frozen GIS env before any GIS/Qt imports
if getattr(sys, "frozen", False):
    try:
        import rthook_gis  # noqa: F401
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


def main() -> int:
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
