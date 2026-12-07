"""Collapsible bottom log console with level filtering and 2000-line ring buffer."""

from __future__ import annotations

from collections import deque

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class LogConsoleWidget(QWidget):
    """Thread-safe log console subscribing to ArcLite logger events."""

    _log_signal = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entries: deque[tuple[str, str]] = deque(maxlen=2000)
        self._filter_level = "ALL"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("操作日志"))
        self.level_combo = QComboBox()
        self.level_combo.addItems(["ALL", "INFO", "WARNING", "ERROR"])
        self.level_combo.currentTextChanged.connect(self._on_filter_changed)
        bar.addWidget(self.level_combo)
        bar.addStretch()

        btn_clear = QPushButton("清空")
        btn_clear.clicked.connect(self.clear_logs)
        bar.addWidget(btn_clear)
        layout.addLayout(bar)

        self.text_edit = QPlainTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setMaximumBlockCount(2000)
        layout.addWidget(self.text_edit)

        self._log_signal.connect(self._append_on_ui)

    def append_log(self, level: str, message: str) -> None:
        self._log_signal.emit(level.upper(), message)

    def _append_on_ui(self, level: str, message: str) -> None:
        self._entries.append((level, message))
        if self._filter_level == "ALL" or self._filter_level == level:
            self.text_edit.appendPlainText(message)

    def _on_filter_changed(self, level: str) -> None:
        self._filter_level = level
        self.text_edit.clear()
        for lvl, msg in self._entries:
            if level == "ALL" or lvl == level:
                self.text_edit.appendPlainText(msg)

    def clear_logs(self) -> None:
        self._entries.clear()
        self.text_edit.clear()
