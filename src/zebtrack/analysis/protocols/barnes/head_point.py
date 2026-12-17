"""The ``head_point`` nose-poke rule of a Barnes trial (TASK-089 S8, #651).

``bbox_cover`` asks how much of a hole the subject BBOX covers, so the rat's tail and
flank sweeping past a hole count as nose pokes (#651: the tail inflates the bbox).
``head_point`` asks where the HEAD is instead:

* **Heading** — the displacement of the subject centre over ``heading_window_s``
  (the bbox centre unless the trajectory recorded a centre). It is updated only when
  the subject moved at least :data:`HEADING_MIN_DISPLACEMENT_FRACTION` of its bbox's
  shorter side over the window; otherwise the last heading is HELD, so a rat that
  stops at a hole keeps pointing at it. A tracking gap longer than the window drops
  the held heading (the rat may have turned while unseen).
* **Head point** — where the ray from the bbox centre along the heading leaves the
  bbox: the bbox's front edge. The tail trails behind the motion, so it lies on the
  BACK edge and never becomes the head.
* **Poke frame** — the head point is inside the hole disk (border included) and the
  bbox area is at least ``poke_min_area_fraction`` × the trial's median area. A
  smaller subject is going down a hole (an entry), not poking it.

Without a heading yet (the first frames, or a rat that has not moved) the head point
falls back to the bbox centre, logged at debug level; nothing raises.

The enter/exit debounce, the slowdown filter (``visit_max_speed_cm_s``) and the
``HoleVisit`` output are ``visits.py``'s, shared with ``bbox_cover``: the metrics,
the strategy and the reports never know which rule ran.

OFFLINE ONLY. The live analysis window (``core/conditions``) never evaluates hole
visits: the Barnes preset stops on the burrow entry, a separate geometry
(``subject_geometry.py``). Nothing outside ``analysis/protocols/barnes`` imports
this module (guarded by ``test_head_point_is_offline_only``).

Pure: no Tk, no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import numpy as np
import shapely
import structlog

if TYPE_CHECKING:
    from zebtrack.analysis.protocols.barnes.contract import BarnesParams
    from zebtrack.analysis.protocols.barnes.layout import LayoutHole
    from zebtrack.analysis.protocols.barnes.visits import SubjectSamples

__all__ = [
    "HEADING_MIN_DISPLACEMENT_FRACTION",
    "HeadPointFrames",
    "head_point_frames",
    "headings",
]

logger = structlog.get_logger()

#: The centre must move at least this fraction of the bbox's SHORTER side over
#: ``heading_window_s`` for the heading to change; below it the rat is "still" and
#: the last heading is held. Keeps detector jitter (a few px) from spinning the head.
HEADING_MIN_DISPLACEMENT_FRACTION: Final = 0.25


def headings(samples: SubjectSamples, heading_window_s: float) -> tuple[np.ndarray, np.ndarray]:
    """Unit heading ``(ux, uy)`` per sample; ``NaN`` where there is none yet.

    The reference of sample ``i`` is the earliest sample within ``heading_window_s``
    before it; when there is none (sparse sampling) it is the previous sample, but only
    across consecutive processed frames (no detection missing in between).
    """
    n = len(samples)
    ux = np.full(n, np.nan)
    uy = np.full(n, np.nan)
    if n == 0:
        return ux, uy
    t = samples.t_s
    cx, cy = samples.cx, samples.cy
    short_side = np.minimum(np.abs(samples.x2 - samples.x1), np.abs(samples.y2 - samples.y1))
    first_in_window = np.searchsorted(t, t - heading_window_s, side="left")
    held_x = held_y = np.nan
    for i in range(n):
        if i > 0 and samples.missing_before[i] > 0 and t[i] - t[i - 1] > heading_window_s:
            held_x = held_y = np.nan  # unseen longer than the window: it may have turned
        j = int(first_in_window[i])
        if j >= i and i > 0 and samples.missing_before[i] == 0:
            j = i - 1
        if j < i:
            dx = float(cx[i] - cx[j])
            dy = float(cy[i] - cy[j])
            length = float(np.hypot(dx, dy))
            if length > 0.0 and length >= HEADING_MIN_DISPLACEMENT_FRACTION * short_side[i]:
                held_x, held_y = dx / length, dy / length
        ux[i], uy[i] = held_x, held_y
    return ux, uy


def _front_edge(
    samples: SubjectSamples, ux: np.ndarray, uy: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Where the ray from the bbox centre along ``(ux, uy)`` leaves the bbox."""
    bx = (samples.x1 + samples.x2) / 2.0
    by = (samples.y1 + samples.y2) / 2.0
    half_w = np.abs(samples.x2 - samples.x1) / 2.0
    half_h = np.abs(samples.y2 - samples.y1) / 2.0
    with np.errstate(divide="ignore", invalid="ignore"):
        reach_x = np.where(ux != 0.0, half_w / np.abs(ux), np.inf)
        reach_y = np.where(uy != 0.0, half_h / np.abs(uy), np.inf)
    reach = np.minimum(reach_x, reach_y)
    known = np.isfinite(ux) & np.isfinite(uy) & np.isfinite(reach)
    hx = np.where(known, bx + np.where(known, reach * ux, 0.0), bx)
    hy = np.where(known, by + np.where(known, reach * uy, 0.0), by)
    return hx, hy


@dataclass(frozen=True, slots=True)
class HeadPointFrames:
    """The per-sample geometry of the ``head_point`` rule.

    Attributes:
        hx, hy: The head point (the bbox centre where there is no heading).
        has_heading: Whether the sample had a heading (``False`` = centre fallback).
        area_ok: Whether the bbox is large enough to poke (not an entry).
    """

    hx: np.ndarray
    hy: np.ndarray
    has_heading: np.ndarray
    area_ok: np.ndarray

    def covers(self, hole: LayoutHole) -> np.ndarray:
        """Poke frames of ``hole``: the head inside the hole disk, the subject not shrunk."""
        inside = shapely.intersects_xy(hole.roi.geometry, self.hx, self.hy)
        return np.asarray(inside, dtype=bool) & self.area_ok


def _area_ok(
    samples: SubjectSamples, fraction: float, area_span: tuple[float, float] | None
) -> np.ndarray:
    area = np.abs(samples.x2 - samples.x1) * np.abs(samples.y2 - samples.y1)
    if len(area) == 0:
        return np.zeros(0, dtype=bool)
    reference = area
    if area_span is not None:
        in_span = (samples.t_s >= area_span[0]) & (samples.t_s <= area_span[1])
        if in_span.any():
            reference = area[in_span]
    median = float(np.median(reference))
    return np.asarray(area >= fraction * median, dtype=bool)


def head_point_frames(
    samples: SubjectSamples,
    params: BarnesParams,
    *,
    area_span: tuple[float, float] | None = None,
) -> HeadPointFrames:
    """The head point and the size gate of every sample.

    Args:
        samples: The subject's samples over the whole recording.
        params: ``heading_window_s`` and ``poke_min_area_fraction`` are read.
        area_span: ``(t0, trial_end)``: the median area is the trial's. ``None`` (or a
            span without samples) takes the median over every sample.
    """
    ux, uy = headings(samples, params.heading_window_s)
    hx, hy = _front_edge(samples, ux, uy)
    has_heading = np.isfinite(ux) & np.isfinite(uy)
    without = int(len(samples) - int(has_heading.sum()))
    if without:
        logger.debug("barnes.head_point.centre_fallback", samples=without, of=len(samples))
    return HeadPointFrames(
        hx=hx,
        hy=hy,
        has_heading=has_heading,
        area_ok=_area_ok(samples, params.poke_min_area_fraction, area_span),
    )
