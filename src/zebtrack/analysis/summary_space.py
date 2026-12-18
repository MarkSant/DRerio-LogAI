"""The pixel space a per-video summary is computed in: one rule (VALIDATION.md §7.6).

The individual report (``4_Relatorio_*``) always computes in the arena's LOCAL raw
pixels, with px/cm = arena bounding box / tank size
(``ReportGenerationCoordinator._normalize_df_to_local_space`` and
``_resolve_pixel_cm``). The summary that feeds the unified and partial reports
rectified the arena with ``Calibration``'s four-corner homography instead,
whenever a tank size resolved.

A homography needs four corners, and only a quadrilateral arena has them.
``Calibration`` takes them from ``cv2.minAreaRect``, which for any other shape is
a guess. On the lab's round Barnes table, cut by the top and bottom of the frame,
the rectangle came out rotated by -7 deg and stretched to the square tank. The
hole disks turned and stretched with the table, but the rat's box was re-boxed
after the rotation (``Calibration.transform_bbox``), so it also grew. The unified
report then saw visits the individual report did not (one encounter 161 s apart),
so one trial had two answers.

The rule:

- quadrilateral arena: the summary keeps the homography when a tank size
  resolves, and raw pixels otherwise, unchanged byte for byte. Rectangular
  aquaria, perspective-trapezoid arenas and segmentation outlines with a few
  extra vertices along their sides all count as quadrilaterals;
- any other arena of three or more vertices (a round table, a clipped disk, an
  octagon): the summary is computed exactly as the individual report;
- no usable polygon: unchanged (raw pixels).

``summary_in_arena_local_space`` is the only place that decides this; the summary
call sites and the unified report's staleness check both ask it.
"""

from __future__ import annotations

from collections.abc import Iterable, MutableMapping
from typing import Any

#: Key on a video entry (or an aquarium output) that marks a summary computed in
#: the arena-local space. It is persisted in the project file: never translated.
SUMMARY_SPACE_KEY = "summary_space"
#: Its only value. A summary computed with the homography or in raw pixels
#: carries no key at all, so a quadrilateral project's entries never change.
SUMMARY_SPACE_ARENA_LOCAL = "arena_local"

#: Douglas-Peucker tolerance, as a fraction of the perimeter, under which extra
#: vertices along the sides of an outline still make it a quadrilateral. It is
#: the usual OpenCV value, and ``AquariumDetector``'s own.
QUADRILATERAL_EPSILON = 0.02


def distinct_vertices(polygon: Iterable[Any] | None) -> list[tuple[float, float]]:
    """The polygon's vertices as float pairs, without consecutive repeats.

    A point repeated right after itself, or a closing point equal to the first,
    adds no corner. Anything that cannot be read as ``(x, y)`` numbers gives
    ``[]``: an unreadable arena is "no usable polygon", never an exception.
    """
    if polygon is None:
        return []
    try:
        points = [(float(p[0]), float(p[1])) for p in polygon]
    except (TypeError, ValueError, IndexError, KeyError):
        return []
    distinct: list[tuple[float, float]] = []
    for point in points:
        if not distinct or point != distinct[-1]:
            distinct.append(point)
    if len(distinct) > 1 and distinct[0] == distinct[-1]:
        distinct.pop()
    return distinct


def arena_is_quadrilateral(polygon: Iterable[Any] | None) -> bool:
    """``True`` when the arena's outline has four corners.

    Four distinct vertices are a quadrilateral as they stand, with no
    simplification, so every four-point arena keeps the homography it always had.
    With more, the outline is simplified at ``QUADRILATERAL_EPSILON`` of its
    perimeter: a segmentation outline of a rectangular tank, or clicks along its
    sides, simplifies to four, and a disk or a clipped disk does not.
    """
    points = distinct_vertices(polygon)
    if len(points) == 4:
        return True
    if len(points) < 4:
        return False

    import cv2  # lazy: the summary geometry is the only caller
    import numpy as np

    contour = np.asarray(points, dtype=np.float32).reshape(-1, 1, 2)
    epsilon = QUADRILATERAL_EPSILON * float(cv2.arcLength(contour, True))
    return len(cv2.approxPolyDP(contour, epsilon, True)) == 4


def summary_in_arena_local_space(polygon: Iterable[Any] | None) -> bool:
    """``True`` when the summary must be computed as the individual report is.

    That is any arena of three or more distinct vertices that is not a
    quadrilateral. Every other arena keeps the summary geometry it had before
    (``ReportGenerationCoordinator._prepare_summary_geometry``).
    """
    points = distinct_vertices(polygon)
    return len(points) >= 3 and not arena_is_quadrilateral(points)


def record_summary_space(target: MutableMapping[str, Any], *, arena_local: bool) -> None:
    """Mark ``target`` (a video entry or an aquarium output) with its summary's space.

    The mark tells the unified report that a summary on disk was computed in the
    space the rule picks now (``summary_space_outdated``). A summary written
    before this rule existed has no mark, so it is regenerated once instead of
    the report silently reusing its homography numbers.
    """
    if arena_local:
        target[SUMMARY_SPACE_KEY] = SUMMARY_SPACE_ARENA_LOCAL
    else:
        target.pop(SUMMARY_SPACE_KEY, None)


def summary_space_outdated(target: object, polygon: Iterable[Any] | None) -> bool:
    """``True`` when ``target``'s summary was computed in another space than the rule's.

    ``polygon`` is the arena the summary would be computed on now. A summary
    marked arena-local whose arena became a quadrilateral is outdated too.
    """
    recorded = (
        isinstance(target, dict) and target.get(SUMMARY_SPACE_KEY) == SUMMARY_SPACE_ARENA_LOCAL
    )
    return recorded != summary_in_arena_local_space(polygon)
