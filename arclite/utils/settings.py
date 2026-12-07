"""Persistent JSON user preferences for ArcLite."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from arclite.utils.logger import get_app_data_dir


@dataclass
class AppSettings:
    theme: str = "light"
    page_size: int = 1000
    recent_paths: list[str] = field(default_factory=list)
    window_width: int = 1360
    window_height: int = 860

    @classmethod
    def settings_path(cls) -> Path:
        return get_app_data_dir() / "settings.json"

    @classmethod
    def load(cls, path: Path | None = None) -> AppSettings:
        target = path or cls.settings_path()
        if not target.exists():
            return cls()
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            return cls(
                theme=str(data.get("theme", "light")),
                page_size=max(100, int(data.get("page_size", 1000))),
                recent_paths=list(data.get("recent_paths", []))[:15],
                window_width=max(800, int(data.get("window_width", 1360))),
                window_height=max(600, int(data.get("window_height", 860))),
            )
        except Exception:
            return cls()

    def save(self, path: Path | None = None) -> None:
        target = path or self.settings_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")

    def add_recent_path(self, raw_path: str) -> None:
        norm = str(Path(raw_path))
        self.recent_paths = [p for p in self.recent_paths if p.lower() != norm.lower()]
        self.recent_paths.insert(0, norm)
        self.recent_paths = self.recent_paths[:15]
