"""V1.1 extension tool registry hook (QC, field calculator, schema diff, etc.)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class LayerToolContext:
    datasource_id: str
    layer_name: str
    parent_widget: Any = None


@dataclass(frozen=True)
class ToolSpec:
    tool_id: str
    title: str
    icon_name: str
    callback: Callable[[LayerToolContext], None]
    requires_geometry: bool = False


class ToolRegistry:
    """Registry allowing V1.1+ productivity plugins to mount into LayerTab toolbars."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.tool_id] = spec

    def list_tools(self) -> list[ToolSpec]:
        return list(self._tools.values())
