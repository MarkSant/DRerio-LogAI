"""What counts as another drawing for a summary (``analysis.summary_zones``)."""

from __future__ import annotations

import pytest

from zebtrack.analysis.summary_zones import (
    SUMMARY_ZONES_KEY,
    summary_zones_outdated,
    zones_fingerprint,
)

ARENA = [(0, 0), (10, 0), (10, 10)]
ROI = [(1, 1), (2, 1), (2, 2)]


def test_the_same_drawing_hashes_the_same_whatever_its_number_types() -> None:
    drawn = zones_fingerprint(ARENA, [ROI], ["A"])
    stored = zones_fingerprint(
        [[float(x), float(y)] for x, y in ARENA], [[list(p) for p in ROI]], ("A",)
    )
    assert drawn == stored


@pytest.mark.parametrize(
    "other",
    [
        ([(0, 0), (11, 0), (10, 10)], [ROI], ["A"]),
        (ARENA, [[(1, 1), (3, 1), (2, 2)]], ["A"]),
        (ARENA, [ROI], ["B"]),
        (ARENA, [], []),
        (None, None, None),
    ],
)
def test_another_arena_roi_or_name_is_another_drawing(other: tuple) -> None:
    assert zones_fingerprint(ARENA, [ROI], ["A"]) != zones_fingerprint(*other)


def test_an_unreadable_point_never_stops_a_save() -> None:
    broken = zones_fingerprint([("x", None)], None, None)
    assert broken != zones_fingerprint(None, None, None)


def test_a_summary_without_the_key_is_current() -> None:
    assert not summary_zones_outdated({}, "now")
    assert not summary_zones_outdated({SUMMARY_ZONES_KEY: "now"}, "now")
    assert summary_zones_outdated({SUMMARY_ZONES_KEY: "before"}, "now")
