"""Float64 relative-to-center viewport coordinate transform with Y-axis flip."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ViewportTransform:
    center_x: float = 0.0
    center_y: float = 0.0
    units_per_pixel: float = 1.0
    width: int = 800
    height: int = 600

    def copy(self) -> ViewportTransform:
        return ViewportTransform(
            self.center_x,
            self.center_y,
            self.units_per_pixel,
            self.width,
            self.height,
        )

    def world_to_screen(self, wx: float, wy: float) -> tuple[float, float]:
        upp = self.units_per_pixel if self.units_per_pixel > 1e-18 else 1e-18
        sx = (wx - self.center_x) / upp + self.width * 0.5
        sy = (self.center_y - wy) / upp + self.height * 0.5
        return sx, sy

    def screen_to_world(self, sx: float, sy: float) -> tuple[float, float]:
        upp = self.units_per_pixel if self.units_per_pixel > 1e-18 else 1e-18
        wx = self.center_x + (sx - self.width * 0.5) * upp
        wy = self.center_y - (sy - self.height * 0.5) * upp
        return wx, wy

    def visible_world_bounds(self) -> tuple[float, float, float, float]:
        half_w = self.width * 0.5 * self.units_per_pixel
        half_h = self.height * 0.5 * self.units_per_pixel
        return (
            self.center_x - half_w,
            self.center_y - half_h,
            self.center_x + half_w,
            self.center_y + half_h,
        )

    def zoom_to_extent(
        self,
        bbox: tuple[float, float, float, float] | None,
        margin_ratio: float = 0.15,
    ) -> None:
        if bbox is None or self.width <= 0 or self.height <= 0:
            return
        minx, miny, maxx, maxy = bbox
        self.center_x = (minx + maxx) * 0.5
        self.center_y = (miny + maxy) * 0.5
        dx = maxx - minx
        dy = maxy - miny
        if dx <= 1e-12 and dy <= 1e-12:
            # Point feature: use a sensible local span
            self.units_per_pixel = 1.0
            return
        pad = 1.0 + margin_ratio * 2.0
        upp_x = (dx * pad) / max(1, self.width)
        upp_y = (dy * pad) / max(1, self.height)
        self.units_per_pixel = max(upp_x, upp_y, 1e-12)

    def zoom_at_screen_point(self, sx: float, sy: float, factor: float) -> None:
        wx_before, wy_before = self.screen_to_world(sx, sy)
        self.units_per_pixel = max(1e-12, min(1e12, self.units_per_pixel * factor))
        wx_after, wy_after = self.screen_to_world(sx, sy)
        self.center_x += wx_before - wx_after
        self.center_y += wy_before - wy_after

    def pan_by_pixels(self, dx: float, dy: float) -> None:
        self.center_x -= dx * self.units_per_pixel
        self.center_y += dy * self.units_per_pixel

    def simplify_tolerance(self) -> float:
        return self.units_per_pixel * 0.75
