"""Unified logging setup with rotating file output and thread-safe UI subscribers."""

from __future__ import annotations

import logging
import os
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable

LogSubscriber = Callable[[str, str], None]

_LOCK = threading.Lock()
_SUBSCRIBERS: list[LogSubscriber] = []
_CONFIGURED = False


class _SubscriberHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            with _LOCK:
                subs = list(_SUBSCRIBERS)
            for cb in subs:
                try:
                    cb(record.levelname, msg)
                except Exception:
                    pass
        except Exception:
            pass


def get_app_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    path = Path(base) / "ArcLite"
    path.mkdir(parents=True, exist_ok=True)
    return path


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    global _CONFIGURED
    logger = logging.getLogger("arclite")
    if _CONFIGURED:
        return logger

    logger.setLevel(level)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S")

    log_dir = get_app_data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        log_dir / "arclite.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)

    sub_handler = _SubscriberHandler()
    sub_handler.setFormatter(fmt)

    logger.addHandler(file_handler)
    logger.addHandler(sub_handler)
    _CONFIGURED = True
    return logger


def subscribe_logs(callback: LogSubscriber) -> None:
    with _LOCK:
        if callback not in _SUBSCRIBERS:
            _SUBSCRIBERS.append(callback)


def unsubscribe_logs(callback: LogSubscriber) -> None:
    with _LOCK:
        if callback in _SUBSCRIBERS:
            _SUBSCRIBERS.remove(callback)


def get_logger(name: str = "arclite") -> logging.Logger:
    setup_logging()
    return logging.getLogger(name)
