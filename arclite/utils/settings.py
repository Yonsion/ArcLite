"""Persistent JSON user preferences for ArcLite."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from arclite.utils.logger import get_app_data_dir


@dataclass
class AppSettings:
    """应用程序持久化配置模型。

    用途：
        保存与加载主题、分页大小、窗口尺寸、最近打开路径及最近使用的坐标系记录。
    用法：
        通过 `AppSettings.load()` 读取配置，修改字段后调用 `save()` 落盘。
    """

    theme: str = "light"
    page_size: int = 1000
    recent_paths: list[str] = field(default_factory=list)
    recent_crs: list[dict[str, Any]] = field(default_factory=list)
    arcgis_python_path: str = ""
    window_width: int = 1360
    window_height: int = 860

    @classmethod
    def settings_path(cls) -> Path:
        return get_app_data_dir() / "settings.json"

    @classmethod
    def load(cls, path: Path | None = None) -> AppSettings:
        """从指定路径或默认路径加载 JSON 配置。

        参数：
            path (Path | None): 可选配置文件路径，默认使用应用数据目录下的 `settings.json`。

        返回：
            AppSettings: 加载后的配置实例；文件不存在或解析失败时返回默认配置。
        """
        target = path or cls.settings_path()
        if not target.exists():
            return cls()
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            raw_recent_crs = data.get("recent_crs", [])
            cleaned_crs: list[dict[str, Any]] = []
            if isinstance(raw_recent_crs, list):
                for item in raw_recent_crs[:8]:
                    if isinstance(item, dict) and item.get("wkt"):
                        epsg_val = item.get("epsg")
                        cleaned_crs.append(
                            {
                                "name": str(item.get("name", "未命名坐标系")),
                                "epsg": int(epsg_val) if isinstance(epsg_val, int) else None,
                                "wkt": str(item.get("wkt", "")),
                            }
                        )
            return cls(
                theme=str(data.get("theme", "light")),
                page_size=max(100, int(data.get("page_size", 1000))),
                recent_paths=list(data.get("recent_paths", []))[:15],
                recent_crs=cleaned_crs,
                arcgis_python_path=str(data.get("arcgis_python_path", "") or ""),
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

    def add_recent_crs(self, name: str, epsg: int | None, wkt: str) -> None:
        """记录最近使用的坐标系并按去重规则保留最多 8 条。

        参数：
            name (str): 坐标系显示名称。
            epsg (int | None): 标准 EPSG 编号，无标准编号时为 None。
            wkt (str): 坐标系 WKT 定义文本。

        返回：
            None
        """
        cleaned_wkt = (wkt or "").strip()
        if not cleaned_wkt:
            return
        deduped: list[dict[str, Any]] = []
        for item in self.recent_crs:
            if epsg is not None and item.get("epsg") == epsg:
                continue
            if epsg is None and item.get("epsg") is None and item.get("wkt") == cleaned_wkt:
                continue
            deduped.append(item)
        deduped.insert(0, {"name": name or "未命名坐标系", "epsg": epsg, "wkt": cleaned_wkt})
        self.recent_crs = deduped[:8]
