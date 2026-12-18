"""``analysis.summary_space``: the one rule for the summary's pixel space (§7.6).

A homography needs four corners. Every arena that has them keeps the summary
geometry it always had; any other arena of three or more vertices is computed as
the individual report computes it.
"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from zebtrack.analysis.summary_space import (
    QUADRILATERAL_EPSILON,
    SUMMARY_SPACE_ARENA_LOCAL,
    SUMMARY_SPACE_KEY,
    arena_is_quadrilateral,
    distinct_vertices,
    record_summary_space,
    summary_in_arena_local_space,
    summary_space_outdated,
)

RECTANGLE = [(40, 40), (600, 40), (600, 440), (40, 440)]


def _disk(cx: float, cy: float, r: float, n: int = 64) -> list[tuple[float, float]]:
    return [
        (cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n))
        for i in range(n)
    ]


def _clipped_disk() -> list[tuple[float, float]]:
    """The lab's case: a 479 px table cut to 422 px by the top and bottom of the frame."""
    return [(x, min(max(y, 0.0), 421.0)) for x, y in _disk(320.0, 211.0, 239.5)]


def _segmentation_rectangle() -> list[tuple[int, int]]:
    """A rectangular tank's outline as a mask gives it: extra vertices along each side."""
    rng = np.random.default_rng(7)
    points: list[tuple[int, int]] = []
    corners = [*RECTANGLE, RECTANGLE[0]]
    for (x0, y0), (x1, y1) in itertools.pairwise(corners):
        for f in np.linspace(0.0, 1.0, 6, endpoint=False):
            jitter = rng.integers(-2, 3, size=2)
            points.append(
                (round(x0 + (x1 - x0) * f + jitter[0]), round(y0 + (y1 - y0) * f + jitter[1]))
            )
    return points


# --- distinct_vertices -------------------------------------------------------


def test_distinct_vertices_drops_repeats_and_the_closing_point():
    polygon = [(0, 0), (0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]
    assert distinct_vertices(polygon) == [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]


def test_distinct_vertices_keeps_a_point_that_returns_later():
    """Only a repeat RIGHT AFTER itself adds no corner."""
    polygon = [(0, 0), (10, 0), (0, 0), (0, 10)]
    assert len(distinct_vertices(polygon)) == 4


def test_distinct_vertices_reads_lists_and_arrays():
    assert distinct_vertices(np.array([[1, 2], [3, 4], [5, 6]])) == [
        (1.0, 2.0),
        (3.0, 4.0),
        (5.0, 6.0),
    ]
    assert distinct_vertices([[1, 2], [3, 4]]) == [(1.0, 2.0), (3.0, 4.0)]


@pytest.mark.parametrize("polygon", [None, [], [("a", "b")], [(1,)], [5, 6], [{"x": 1}]])
def test_an_unreadable_arena_has_no_vertices(polygon):
    assert distinct_vertices(polygon) == []


def test_a_single_repeated_point_is_one_vertex():
    assert distinct_vertices([(3, 3), (3, 3), (3, 3)]) == [(3.0, 3.0)]


# --- arena_is_quadrilateral ---------------------------------------------------


def test_four_vertices_are_a_quadrilateral_without_simplification():
    """A flat trapezoid that a 2 % simplification WOULD collapse to a triangle stays a
    quadrilateral: every four-point arena keeps its homography, byte for byte."""
    flat = [(0, 0), (1000, 0), (1000, 10), (0, 5)]
    assert arena_is_quadrilateral(flat)


def test_a_closed_rectangle_is_a_quadrilateral():
    assert arena_is_quadrilateral([*RECTANGLE, RECTANGLE[0]])


def test_a_perspective_trapezoid_is_a_quadrilateral():
    assert arena_is_quadrilateral([(120, 40), (520, 40), (600, 440), (40, 440)])


def test_a_segmentation_outline_of_a_rectangle_is_a_quadrilateral():
    outline = _segmentation_rectangle()
    assert len(outline) > 4
    assert arena_is_quadrilateral(outline)


def _chamfered(cut: float) -> list[tuple[float, float]]:
    """The 560 x 400 tank with each corner cut by ``cut`` px (8 vertices)."""
    x0, y0, x1, y1 = 40, 40, 600, 440
    return [
        (x0 + cut, y0),
        (x1 - cut, y0),
        (x1, y0 + cut),
        (x1, y1 - cut),
        (x1 - cut, y1),
        (x0 + cut, y1),
        (x0, y1 - cut),
        (x0, y0 + cut),
    ]


def _rounded(radius: float, steps: int = 6) -> list[tuple[float, float]]:
    """The 560 x 400 tank with rounded corners, as a simplified mask outline gives it."""
    points: list[tuple[float, float]] = []
    corners: list[tuple[float, float, float]] = [
        (600 - radius, 40 + radius, -90),
        (600 - radius, 440 - radius, 0),
        (40 + radius, 440 - radius, 90),
        (40 + radius, 40 + radius, 180),
    ]
    for cx, cy, start in corners:
        for k in range(steps + 1):
            angle = math.radians(start + 90 * k / steps)
            points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


@pytest.mark.parametrize(
    ("polygon", "expected"),
    [
        (_chamfered(15), True),
        (_chamfered(30), True),
        (_rounded(30), True),
        (_rounded(60), True),
        (_chamfered(90), False),  # an octagonal tank
        (_rounded(100), False),  # a stadium more than a rectangle
    ],
    ids=["chamfer15", "chamfer30", "rounded30", "rounded60", "chamfer90", "rounded100"],
)
def test_a_live_segmentation_outline_of_a_tank_keeps_its_corners(polygon, expected):
    """The live auto-detection simplifies a mask at 0.5 % of the perimeter, which leaves a
    rectangular tank with 8-12 vertices (``yolo_model.aquarium_polygon_epsilon``). Cut or
    rounded corners up to ~10 % of the short side still make a quadrilateral, so the
    zebrafish summary keeps its homography."""
    assert arena_is_quadrilateral(polygon) is expected


def test_collinear_clicks_along_the_sides_still_make_a_quadrilateral():
    polygon = [(40, 40), (320, 40), (600, 40), (600, 240), (600, 440), (40, 440), (40, 240)]
    assert arena_is_quadrilateral(polygon)


@pytest.mark.parametrize(
    "polygon",
    [
        _disk(320, 240, 200),
        _clipped_disk(),
        _disk(320, 240, 200, n=8),  # a regular octagon
        [(0, 0), (100, 0), (50, 80)],  # a triangle
        [(0, 0), (10, 0)],
        [],
    ],
    ids=["disk", "clipped_disk", "octagon", "triangle", "two_points", "empty"],
)
def test_shapes_without_four_corners_are_not_quadrilaterals(polygon):
    assert not arena_is_quadrilateral(polygon)


def test_a_triangle_drawn_with_extra_points_is_not_a_quadrilateral():
    """More than four vertices that simplify to THREE corners: no four corners."""
    polygon = [(0, 0), (150, 0), (300, 0), (225, 130), (150, 260), (75, 130)]
    assert not arena_is_quadrilateral(polygon)
    assert summary_in_arena_local_space(polygon)


def test_the_tolerance_is_two_percent_of_the_perimeter():
    """A pentagon whose fifth vertex sticks out 1.5 % of the perimeter is a
    quadrilateral; at 2.5 % it is not."""
    perimeter = 2 * (560 + 400)
    for bulge, expected in ((0.015, True), (0.025, False)):
        out = bulge * perimeter
        polygon = [(40, 40), (320, 40 - out), (600, 40), (600, 440), (40, 440)]
        assert arena_is_quadrilateral(polygon) is expected, bulge
    assert QUADRILATERAL_EPSILON == 0.02


# --- summary_in_arena_local_space --------------------------------------------


@pytest.mark.parametrize(
    ("polygon", "expected"),
    [
        (RECTANGLE, False),
        (_segmentation_rectangle(), False),
        (_disk(320, 240, 200), True),
        (_clipped_disk(), True),
        (_disk(320, 240, 200, n=8), True),
        ([(0, 0), (100, 0), (50, 80)], True),
        ([(0, 0), (10, 0), (10, 0)], False),
        ([], False),
        (None, False),
    ],
    ids=[
        "rectangle",
        "segmentation_rectangle",
        "disk",
        "clipped_disk",
        "octagon",
        "triangle",
        "two_points",
        "empty",
        "none",
    ],
)
def test_only_a_non_quadrilateral_of_three_or_more_vertices_is_arena_local(polygon, expected):
    assert summary_in_arena_local_space(polygon) is expected


# --- the mark on the entry -----------------------------------------------------


def test_an_arena_local_summary_is_marked_and_any_other_clears_the_mark():
    entry: dict = {"other": 1}
    record_summary_space(entry, arena_local=True)
    assert entry == {"other": 1, SUMMARY_SPACE_KEY: SUMMARY_SPACE_ARENA_LOCAL}

    record_summary_space(entry, arena_local=False)
    assert entry == {"other": 1}


def test_the_mark_is_a_persistence_contract():
    """Written into project_config.json: these strings never change or get translated."""
    assert (SUMMARY_SPACE_KEY, SUMMARY_SPACE_ARENA_LOCAL) == ("summary_space", "arena_local")


@pytest.mark.parametrize(
    ("mark", "polygon", "outdated"),
    [
        (None, _clipped_disk(), True),  # written before the rule: regenerate
        (SUMMARY_SPACE_ARENA_LOCAL, _clipped_disk(), False),
        (None, RECTANGLE, False),  # a quadrilateral project never regenerates
        (SUMMARY_SPACE_ARENA_LOCAL, RECTANGLE, True),  # the arena was redrawn
        ("something_else", _clipped_disk(), True),
        (None, [], False),
    ],
)
def test_a_summary_is_outdated_when_its_mark_disagrees_with_the_rule(mark, polygon, outdated):
    entry = {} if mark is None else {SUMMARY_SPACE_KEY: mark}
    assert summary_space_outdated(entry, polygon) is outdated


def test_a_target_that_is_not_a_dict_counts_as_unmarked():
    assert summary_space_outdated(None, _clipped_disk()) is True
    assert summary_space_outdated("entry", RECTANGLE) is False
