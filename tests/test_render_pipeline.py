"""Tests for Float64 ViewportTransform, Shapely STRtree SpatialIndex, and offscreen MapRenderer."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from shapely.geometry import Point, Polygon

from arclite.render.renderer import LayerStyle, MapRenderer
from arclite.render.spatial_index import SpatialIndex
from arclite.render.viewport import ViewportTransform


def test_float64_large_coord_roundtrip_and_y_flip():
    vp = ViewportTransform(
        center_x=38512345.67,
        center_y=3421098.12,
        units_per_pixel=0.05,
        width=800,
        height=600,
    )
    sx, sy = vp.world_to_screen(38512345.67 + 5.0, 3421098.12 + 5.0)
    assert abs(sx - 500.0) < 1e-6 and abs(sy - 200.0) < 1e-6  # +Y goes UP (smaller screen Y)
    wx, wy = vp.screen_to_world(sx, sy)
    assert abs(wx - 38512350.67) < 1e-9 and abs(wy - 3421103.12) < 1e-9


def test_spatial_index_skips_nulls_respects_sql_filter_and_renders_hole_polygon(qapp):
    idx = SpatialIndex()
    poly = Polygon(
        [(38500000, 3400000), (38500100, 3400000), (38500100, 3400100), (38500000, 3400100)],
        holes=[[(38500025, 3400025), (38500075, 3400025), (38500075, 3400075), (38500025, 3400075)]],
    )
    idx.add_batch([(1, poly.wkb), (2, None), (3, Point(38500050, 3400050).wkb)])
    assert idx.feature_count == 2
    assert idx.hit_test(38500050, 3400050, 2.0) == 3  # Point beats Polygon hole
    assert idx.query_box((38500040, 3400040, 38500060, 3400060)) == [3]

    idx.set_filtered_fids({1})
    assert idx.hit_test(38500050, 3400050, 2.0) is None  # Point filtered out, center is inside hole!

    vp = ViewportTransform(0, 0, 1.0, 400, 400)
    vp.zoom_to_extent(idx.get_extent())
    img = MapRenderer().render_base_image(idx, vp, LayerStyle())
    assert img.width() == 400 and img.pixelColor(200, 200).alpha() == 0  # Hole center stays transparent!
