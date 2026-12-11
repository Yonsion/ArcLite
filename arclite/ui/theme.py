"""Light/Dark modern QSS theme manager and inline SVG icon factory."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication


def _asset_url(filename: str) -> str:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(sys._MEIPASS) / "assets"
    else:
        base = Path(__file__).resolve().parents[2] / "assets"
    return (base / filename).as_posix()

_SVG_PATHS: dict[str, str] = {
    "gdb": '<rect x="3" y="4" width="18" height="16" rx="3" fill="none" stroke="{c}" stroke-width="2"/><path d="M3 10h18M9 10v10" stroke="{c}" stroke-width="1.8"/>',
    "mdb": '<ellipse cx="12" cy="6" rx="8" ry="3" fill="none" stroke="{c}" stroke-width="2"/><path d="M4 6v12c0 1.66 3.58 3 8 3s8-1.34 8-3V6M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3" fill="none" stroke="{c}" stroke-width="2"/>',
    "dataset": '<path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" fill="none" stroke="{c}" stroke-width="2"/>',
    "point": '<circle cx="12" cy="12" r="4.5" fill="{c}"/>',
    "line": '<polyline points="4,18 10,8 15,14 20,6" fill="none" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
    "polygon": '<polygon points="5,6 19,5 17,18 6,17" fill="{c}" fill-opacity="0.25" stroke="{c}" stroke-width="2"/>',
    "table": '<rect x="3" y="4" width="18" height="16" rx="2" fill="none" stroke="{c}" stroke-width="2"/><path d="M3 9h18M3 14h18M9 9v11" stroke="{c}" stroke-width="1.6"/>',
    "edit": '<path d="M4 20h4l10-10-4-4L4 16v4z" fill="none" stroke="{c}" stroke-width="2" stroke-linejoin="round"/>',
    "save": '<path d="M5 4h11l3 3v13H5V4z" fill="none" stroke="{c}" stroke-width="2"/><rect x="8" y="4" width="6" height="5" fill="none" stroke="{c}" stroke-width="1.6"/>',
    "undo": '<path d="M9 14L4 9l5-5M4 9h10a6 6 0 1 1 0 12h-2" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "filter": '<polygon points="3,5 21,5 14,13 14,19 10,21 10,13" fill="none" stroke="{c}" stroke-width="2" stroke-linejoin="round"/>',
    "map": '<polygon points="3,6 9,4 15,6 21,4 21,18 15,20 9,18 3,20" fill="none" stroke="{c}" stroke-width="2" stroke-linejoin="round"/><path d="M9 4v14M15 6v14" stroke="{c}" stroke-width="1.6"/>',
    "export": '<path d="M12 3v12M8 7l4-4 4 4M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "upgrade": '<path d="M12 19V5M6 11l6-6 6 6" fill="none" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
    "reproject": '<circle cx="12" cy="12" r="8.5" fill="none" stroke="{c}" stroke-width="1.8"/><ellipse cx="12" cy="12" rx="4" ry="8.5" fill="none" stroke="{c}" stroke-width="1.5"/><path d="M3.8 12h16.4" stroke="{c}" stroke-width="1.5"/><path d="M16 4l3 2-2.5 2.5" fill="none" stroke="{c}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
    "convert": '<path d="M4 8h13M13 4l4 4-4 4M20 16H7M11 12l-4 4 4 4" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "open": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" fill="none" stroke="{c}" stroke-width="2"/>',
}

_LIGHT_QSS = """
QMainWindow, QDialog, QWidget {
    background-color: #F8FAFC;
    color: #0F172A;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 9.5pt;
}
QMenuBar, QToolBar {
    background-color: #FFFFFF;
    border-bottom: 1px solid #E2E8F0;
    spacing: 4px;
    padding: 2px 6px;
}
QToolButton, QPushButton {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 5px;
    padding: 4px 10px;
    color: #0F172A;
}
QToolButton:hover, QPushButton:hover {
    background-color: #EFF6FF;
    border-color: #3B82F6;
}
QToolButton:checked, QPushButton:checked {
    background-color: #DBEAFE;
    border-color: #2563EB;
    color: #1D4ED8;
    font-weight: 600;
}
QToolButton:disabled, QPushButton:disabled {
    color: #94A3B8;
    background-color: #F1F5F9;
    border-color: #E2E8F0;
}
QTreeWidget, QTableView, QPlainTextEdit, QLineEdit, QComboBox {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 4px;
    selection-background-color: #DBEAFE;
    selection-color: #0F172A;
}
QHeaderView::section {
    background-color: #F1F5F9;
    color: #334155;
    border: none;
    border-right: 1px solid #E2E8F0;
    border-bottom: 1px solid #CBD5E1;
    padding: 4px 8px;
    font-weight: 600;
}
QTabWidget::pane {
    border: 1px solid #CBD5E1;
    background-color: #FFFFFF;
}
QTabBar::tab {
    background-color: #F1F5F9;
    border: 1px solid #CBD5E1;
    border-bottom: none;
    padding: 6px 14px;
    margin-right: 2px;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
}
QTabBar::tab:selected {
    background-color: #FFFFFF;
    color: #1D4ED8;
    font-weight: 600;
}
QStatusBar {
    background-color: #FFFFFF;
    border-top: 1px solid #E2E8F0;
    color: #475569;
}
QCheckBox {
    spacing: 6px;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border: 1.5px solid #94A3B8;
    border-radius: 3px;
    background-color: #FFFFFF;
}
QCheckBox::indicator:hover {
    border-color: #3B82F6;
}
QCheckBox::indicator:checked {
    background-color: #EFF6FF;
    border-color: #2563EB;
    image: url("__CHECK_LIGHT__");
}
QAbstractItemView::indicator {
    width: 15px;
    height: 15px;
    border: 1.5px solid #64748B;
    border-radius: 3px;
    background-color: #FFFFFF;
}
QAbstractItemView::indicator:hover {
    border-color: #2563EB;
}
QAbstractItemView::indicator:checked {
    background-color: #EFF6FF;
    border-color: #2563EB;
    image: url("__CHECK_LIGHT__");
}
QScrollBar:vertical {
    background: #F1F5F9;
    width: 10px;
    margin: 0px;
}
QScrollBar::handle:vertical {
    background: #CBD5E1;
    min-height: 24px;
    border-radius: 5px;
}
QScrollBar::handle:vertical:hover {
    background: #94A3B8;
}
QScrollBar:horizontal {
    background: #F1F5F9;
    height: 10px;
    margin: 0px;
}
QScrollBar::handle:horizontal {
    background: #CBD5E1;
    min-width: 24px;
    border-radius: 5px;
}
QScrollBar::handle:horizontal:hover {
    background: #94A3B8;
}
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0px;
    height: 0px;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
}
"""

_DARK_QSS = """
QMainWindow, QDialog, QWidget {
    background-color: #0F172A;
    color: #E2E8F0;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 9.5pt;
}
QMenuBar, QToolBar {
    background-color: #1E293B;
    border-bottom: 1px solid #334155;
    spacing: 4px;
    padding: 2px 6px;
}
QToolButton, QPushButton {
    background-color: #1E293B;
    border: 1px solid #475569;
    border-radius: 5px;
    padding: 4px 10px;
    color: #E2E8F0;
}
QToolButton:hover, QPushButton:hover {
    background-color: #334155;
    border-color: #38BDF8;
}
QToolButton:checked, QPushButton:checked {
    background-color: #0C4A6E;
    border-color: #38BDF8;
    color: #E0F2FE;
    font-weight: 600;
}
QToolButton:disabled, QPushButton:disabled {
    color: #64748B;
    background-color: #0F172A;
    border-color: #1E293B;
}
QTreeWidget, QTableView, QPlainTextEdit, QLineEdit, QComboBox {
    background-color: #1E293B;
    color: #E2E8F0;
    border: 1px solid #334155;
    border-radius: 4px;
    selection-background-color: #0369A1;
    selection-color: #FFFFFF;
}
QHeaderView::section {
    background-color: #0F172A;
    color: #CBD5E1;
    border: none;
    border-right: 1px solid #334155;
    border-bottom: 1px solid #334155;
    padding: 4px 8px;
    font-weight: 600;
}
QTabWidget::pane {
    border: 1px solid #334155;
    background-color: #0F172A;
}
QTabBar::tab {
    background-color: #1E293B;
    border: 1px solid #334155;
    border-bottom: none;
    padding: 6px 14px;
    margin-right: 2px;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
}
QTabBar::tab:selected {
    background-color: #0F172A;
    color: #38BDF8;
    font-weight: 600;
}
QStatusBar {
    background-color: #1E293B;
    border-top: 1px solid #334155;
    color: #94A3B8;
}
QCheckBox {
    spacing: 6px;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border: 1.5px solid #64748B;
    border-radius: 3px;
    background-color: #1E293B;
}
QCheckBox::indicator:hover {
    border-color: #38BDF8;
}
QCheckBox::indicator:checked {
    background-color: #0F172A;
    border-color: #38BDF8;
    image: url("__CHECK_DARK__");
}
QAbstractItemView::indicator {
    width: 15px;
    height: 15px;
    border: 1.5px solid #94A3B8;
    border-radius: 3px;
    background-color: #1E293B;
}
QAbstractItemView::indicator:hover {
    border-color: #38BDF8;
}
QAbstractItemView::indicator:checked {
    background-color: #0F172A;
    border-color: #38BDF8;
    image: url("__CHECK_DARK__");
}
QScrollBar:vertical {
    background: #0F172A;
    width: 10px;
    margin: 0px;
}
QScrollBar::handle:vertical {
    background: #334155;
    min-height: 24px;
    border-radius: 5px;
}
QScrollBar::handle:vertical:hover {
    background: #475569;
}
QScrollBar:horizontal {
    background: #0F172A;
    height: 10px;
    margin: 0px;
}
QScrollBar::handle:horizontal {
    background: #334155;
    min-width: 24px;
    border-radius: 5px;
}
QScrollBar::handle:horizontal:hover {
    background: #475569;
}
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0px;
    height: 0px;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
}
"""

_CURRENT_THEME = "light"


def current_theme() -> str:
    return _CURRENT_THEME


def apply_theme(app: QApplication, mode: Literal["light", "dark"] = "light") -> None:
    global _CURRENT_THEME
    _CURRENT_THEME = mode
    if mode == "dark":
        qss = _DARK_QSS.replace("__CHECK_DARK__", _asset_url("check_dark.svg"))
    else:
        qss = _LIGHT_QSS.replace("__CHECK_LIGHT__", _asset_url("check_light.svg"))
    app.setStyleSheet(qss)


def svg_icon(name: str, color: str | None = None, size: int = 18) -> QIcon:
    body = _SVG_PATHS.get(name, _SVG_PATHS["table"])
    stroke = color or ("#38BDF8" if _CURRENT_THEME == "dark" else "#2563EB")
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body.format(c=stroke)}</svg>'
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pm = QPixmap(size, size)
    pm.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pm)
    renderer.render(painter)
    painter.end()
    return QIcon(pm)
