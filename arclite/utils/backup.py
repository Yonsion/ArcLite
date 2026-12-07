"""First-write automatic backup manager for .mdb files."""

from __future__ import annotations

import datetime
import shutil
from pathlib import Path

from arclite.core.errors import EngineError


class BackupManager:
    """Creates a non-destructive .bak copy before the first write per mounted session."""

    def __init__(self) -> None:
        self._backed_up: dict[Path, Path] = {}

    def ensure_first_write_backup(self, file_path: Path) -> Path:
        resolved = file_path.resolve()
        if resolved in self._backed_up:
            return self._backed_up[resolved]
        if not resolved.exists():
            raise EngineError(f"无法备份不存在的数据库文件: {resolved}")

        candidate = resolved.with_name(f"{resolved.name}.bak")
        if candidate.exists():
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            candidate = resolved.with_name(f"{resolved.stem}_{ts}{resolved.suffix}.bak")
            counter = 1
            while candidate.exists():
                candidate = resolved.with_name(f"{resolved.stem}_{ts}_{counter}{resolved.suffix}.bak")
                counter += 1

        try:
            shutil.copy2(resolved, candidate)
        except OSError as exc:
            raise EngineError(f"创建自动备份失败，已中止写入操作: {exc}") from exc

        self._backed_up[resolved] = candidate
        return candidate
