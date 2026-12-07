"""Shapely 2.x STRtree spatial index for 100k-500k offline feature queries."""

from __future__ import annotations

import threading
from typing import Iterable

from shapely import STRtree, box, Point
from shapely.geometry.base import BaseGeometry

from arclite.core.esri_shape_decoder import wkb_to_shapely_2d


def _geom_priority(geom: BaseGeometry) -> int:
    gtype = geom.geom_type
    if "Point" in gtype:
        return 0
    if "Line" in gtype:
        return 1
    return 2


class SpatialIndex:
    """Thread-safe 2D STRtree spatial index supporting progressive batch loading & SQL filter masks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fids: list[int] = []
        self._geoms: list[BaseGeometry] = []
        self._fid_to_pos: dict[int, int] = {}
        self._tree: STRtree | None = None
        self._dirty_tree = False
        self._filtered_fids: set[int] | None = None
        self._extent: list[float] | None = None

    @property
    def feature_count(self) -> int:
        with self._lock:
            return len(self._fids)

    def clear(self) -> None:
        with self._lock:
            self._fids.clear()
            self._geoms.clear()
            self._fid_to_pos.clear()
            self._tree = None
            self._dirty_tree = False
            self._filtered_fids = None
            self._extent = None

    def add_batch(self, items: list[tuple[int, bytes | None]]) -> int:
        parsed: list[tuple[int, BaseGeometry]] = []
        for fid, wkb in items:
            if not wkb:
                continue
            try:
                geom = wkb_to_shapely_2d(wkb)
                if geom is not None and not geom.is_empty:
                    parsed.append((fid, geom))
            except Exception:
                continue
        if not parsed:
            return 0
        with self._lock:
            for fid, geom in parsed:
                pos = len(self._fids)
                self._fids.append(fid)
                self._geoms.append(geom)
                self._fid_to_pos[fid] = pos
                minx, miny, maxx, maxy = geom.bounds
                if self._extent is None:
                    self._extent = [minx, miny, maxx, maxy]
                else:
                    self._extent[0] = min(self._extent[0], minx)
                    self._extent[1] = min(self._extent[1], miny)
                    self._extent[2] = max(self._extent[2], maxx)
                    self._extent[3] = max(self._extent[3], maxy)
            self._dirty_tree = True
        return len(parsed)

    def _ensure_tree_locked(self) -> STRtree | None:
        if not self._geoms:
            return None
        if self._tree is None or self._dirty_tree:
            self._tree = STRtree(self._geoms)
            self._dirty_tree = False
        return self._tree

    def set_filtered_fids(self, fids: set[int] | None) -> None:
        with self._lock:
            self._filtered_fids = set(fids) if fids is not None else None

    def get_extent(self, fids: Iterable[int] | None = None) -> tuple[float, float, float, float] | None:
        with self._lock:
            if fids is None:
                return tuple(self._extent) if self._extent is not None else None  # type: ignore[return-value]
            ext: list[float] | None = None
            for fid in fids:
                pos = self._fid_to_pos.get(fid)
                if pos is None:
                    continue
                minx, miny, maxx, maxy = self._geoms[pos].bounds
                if ext is None:
                    ext = [minx, miny, maxx, maxy]
                else:
                    ext[0] = min(ext[0], minx)
                    ext[1] = min(ext[1], miny)
                    ext[2] = max(ext[2], maxx)
                    ext[3] = max(ext[3], maxy)
            return tuple(ext) if ext is not None else None  # type: ignore[return-value]

    def get_geometries_for_fids(self, fids: Iterable[int]) -> list[tuple[int, BaseGeometry]]:
        with self._lock:
            out: list[tuple[int, BaseGeometry]] = []
            for fid in fids:
                pos = self._fid_to_pos.get(fid)
                if pos is not None:
                    out.append((fid, self._geoms[pos]))
            return out

    def query_viewport(self, bbox: tuple[float, float, float, float]) -> list[tuple[int, BaseGeometry]]:
        query_geom = box(*bbox)
        with self._lock:
            tree = self._ensure_tree_locked()
            if tree is None:
                return []
            idxs = tree.query(query_geom)
            filt = self._filtered_fids
            if filt is None:
                return [(self._fids[i], self._geoms[i]) for i in idxs]
            return [(self._fids[i], self._geoms[i]) for i in idxs if self._fids[i] in filt]

    def hit_test(self, wx: float, wy: float, tolerance_world: float) -> int | None:
        tol = max(1e-9, tolerance_world)
        pt = Point(wx, wy)
        search_box = box(wx - tol, wy - tol, wx + tol, wy + tol)
        with self._lock:
            tree = self._ensure_tree_locked()
            if tree is None:
                return None
            idxs = tree.query(search_box)
            filt = self._filtered_fids
            candidates: list[tuple[int, float, int]] = []
            for i in idxs:
                fid = self._fids[i]
                if filt is not None and fid not in filt:
                    continue
                geom = self._geoms[i]
                dist = float(geom.distance(pt))
                if dist <= tol:
                    candidates.append((_geom_priority(geom), dist, fid))
            if not candidates:
                return None
            candidates.sort(key=lambda item: (item[0], item[1]))
            return candidates[0][2]

    def query_box(self, bbox: tuple[float, float, float, float]) -> list[int]:
        query_geom = box(*bbox)
        with self._lock:
            tree = self._ensure_tree_locked()
            if tree is None:
                return []
            idxs = tree.query(query_geom, predicate="intersects")
            filt = self._filtered_fids
            out: list[int] = []
            for i in idxs:
                fid = self._fids[i]
                if filt is None or fid in filt:
                    out.append(fid)
            return out
