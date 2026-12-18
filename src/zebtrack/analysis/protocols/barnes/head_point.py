"""The ``head_point`` nose-poke rule of a Barnes trial (TASK-089 S8, #651).

``bbox_cover`` asks how much of a hole the subject BBOX covers, so the rat's tail and
flank sweeping past a hole count as nose pokes (#651: the tail inflates the bbox).
``head_point`` asks where the HEAD is instead:

* **Heading** — the direction the subject centre travelled from an ANCHOR: the centre
  where the heading was last set (the bbox centre unless the trajectory recorded a
  centre). Once the centre is ``heading_min_displacement_fraction`` × the bbox's
  shorter side away from the anchor, the heading becomes ``centre - anchor`` and the
  anchor moves there. Below that distance the heading is HELD: a rat that stops at a
  hole keeps pointing at it, and detector jitter (a few px around a still centre)
  never spins the head. Measuring from the anchor rather than over a sliding window
  means a slow creep still turns the heading once it has covered the distance, however
  long it takes. A tracking gap longer than ``heading_window_s`` drops both the heading
  and the anchor (the rat may have turned while unseen); the reappearance point is the
  new anchor.
* **Head point** — the point of the bbox's border in the heading's direction, with the
  bbox normalised to a square: ``bx + half_w·ux/m, by + half_h·uy/m`` with
  ``m = max(|ux|, |uy|)``. A heading near the long axis of an elongated box lands on
  its far short side (the front), never slides back along a long side as a ray exit
  would. The tail trails behind the motion, so it lies on the BACK edge and never
  becomes the head.
* **Poke frame** — the head point is inside the hole disk (border included) and the
  bbox area is at least ``poke_min_area_fraction`` × the trial's median area. A
  smaller subject is going down a hole (an entry), not poking it.

A bbox that changes shape while the rat is still moves its centre: a tail swing or a
head stretch shifts the bbox centre by half the change. Below the displacement
threshold the heading holds. Above it the rule reads the shift as motion and the
heading turns towards the side that grew, so a stretch towards a hole points the head
at it and a large sideways tail swing points it at the tail. That is the rule's known
blind spot; ``heading_min_displacement_fraction`` is what the calibration tunes
against it.

Without a heading (the first frames, a rat that has not moved yet, or the frames after
a long tracking gap) the head point falls back to the bbox CENTRE, which may miss or
add pokes: it misses the poke of a head that reaches a hole while the centre stays off
it, and adds one when a still rat's body centre sits over a rim hole its head is not in
(from the trial start, or after a gap longer than the window). The share of the trial's
samples judged that way is reported (:attr:`HeadPointFrames.fallback_fraction`
→ ``protocol_metrics["head_point_fallback_fraction"]``) and warned above
:data:`FALLBACK_WARN_FRACTION`.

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
    "FALLBACK_WARN_FRACTION",
    "HeadPointFrames",
    "head_point_frames",
    "headings",
]

logger = structlog.get_logger()

#: Above this share of the trial's samples judged by the bbox centre (no heading), the
#: Barnes metrics warn: those frames may miss or add pokes.
FALLBACK_WARN_FRACTION: Final = 0.2


def headings(
    samples: SubjectSamples, heading_window_s: float, min_displacement_fraction: float
) -> tuple[np.ndarray, np.ndarray]:
    """Unit heading ``(ux, uy)`` per sample; ``NaN`` where there is none yet.

    Args:
        samples: The subject's samples, in time order.
        heading_window_s: A tracking gap (missed processed frames) longer than this
            drops the heading and the anchor.
        min_displacement_fraction: Distance from the anchor, as a fraction of the
            bbox's shorter side, that sets a new heading.
    """
    n = len(samples)
    ux = np.full(n, np.nan)
    uy = np.full(n, np.nan)
    if n == 0:
        return ux, uy
    t = samples.t_s
    cx, cy = samples.cx, samples.cy
    short_side = np.minimum(np.abs(samples.x2 - samples.x1), np.abs(samples.y2 - samples.y1))
    held_x = held_y = np.nan
    anchor_x, anchor_y = float(cx[0]), float(cy[0])
    for i in range(1, n):
        if samples.missing_before[i] > 0 and t[i] - t[i - 1] > heading_window_s:
            # Unseen longer than the window: it may have turned. Start over from here.
            held_x = held_y = np.nan
            anchor_x, anchor_y = float(cx[i]), float(cy[i])
            continue
        dx = float(cx[i]) - anchor_x
        dy = float(cy[i]) - anchor_y
        length = float(np.hypot(dx, dy))
        if length > 0.0 and length >= min_displacement_fraction * short_side[i]:
            held_x, held_y = dx / length, dy / length
            anchor_x, anchor_y = float(cx[i]), float(cy[i])
        ux[i], uy[i] = held_x, held_y
    return ux, uy


def _front_edge(
    samples: SubjectSamples, ux: np.ndarray, uy: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """The bbox border point along ``(ux, uy)``, the bbox normalised to a square.

    The bbox centre where the heading is unknown.
    """
    bx = (samples.x1 + samples.x2) / 2.0
    by = (samples.y1 + samples.y2) / 2.0
    half_w = np.abs(samples.x2 - samples.x1) / 2.0
    half_h = np.abs(samples.y2 - samples.y1) / 2.0
    m = np.maximum(np.abs(ux), np.abs(uy))
    known = np.isfinite(ux) & np.isfinite(uy) & (m > 0.0)
    scale = np.where(known, m, 1.0)
    hx = np.where(known, bx + half_w * np.where(known, ux, 0.0) / scale, bx)
    hy = np.where(known, by + half_h * np.where(known, uy, 0.0) / scale, by)
    return hx, hy


@dataclass(frozen=True, slots=True)
class HeadPointFrames:
    """The per-sample geometry of the ``head_point`` rule.

    Attributes:
        hx, hy: The head point (the bbox centre where there is no heading).
        has_heading: Whether the sample had a heading (``False`` = centre fallback).
        area_ok: Whether the bbox is large enough to poke (not an entry).
        fallback_fraction: Share of the span's samples without a heading (judged by
            the bbox centre); ``None`` when the span has no sample.
    """

    hx: np.ndarray
    hy: np.ndarray
    has_heading: np.ndarray
    area_ok: np.ndarray
    fallback_fraction: float | None

    def covers(self, hole: LayoutHole) -> np.ndarray:
        """Poke frames of ``hole``: the head inside the hole disk, the subject not shrunk."""
        inside = shapely.intersects_xy(hole.roi.geometry, self.hx, self.hy)
        return np.asarray(inside, dtype=bool) & self.area_ok


def _in_span(samples: SubjectSamples, span: tuple[float, float] | None) -> np.ndarray:
    """Samples inside ``span`` (inclusive); every sample when ``span`` is ``None``."""
    if span is None:
        return np.ones(len(samples), dtype=bool)
    return np.asarray((samples.t_s >= span[0]) & (samples.t_s <= span[1]), dtype=bool)


def _area_ok(samples: SubjectSamples, fraction: float, in_span: np.ndarray) -> np.ndarray:
    area = np.abs(samples.x2 - samples.x1) * np.abs(samples.y2 - samples.y1)
    if len(area) == 0:
        return np.zeros(0, dtype=bool)
    reference = area[in_span] if in_span.any() else area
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
        params: ``heading_window_s``, ``heading_min_displacement_fraction`` and
            ``poke_min_area_fraction`` are read.
        area_span: ``(t0, trial_end)``: the median area and the fallback fraction are
            the trial's. ``None`` takes every sample; a span without samples takes the
            median over every sample and has no fallback fraction.
    """
    ux, uy = headings(samples, params.heading_window_s, params.heading_min_displacement_fraction)
    hx, hy = _front_edge(samples, ux, uy)
    has_heading = np.isfinite(ux) & np.isfinite(uy)
    in_span = _in_span(samples, area_span)
    counted = int(in_span.sum())
    fallback = None if counted == 0 else int((in_span & ~has_heading).sum()) / counted
    if fallback:
        logger.debug(
            "barnes.head_point.centre_fallback", fraction=round(fallback, 4), samples=counted
        )
    return HeadPointFrames(
        hx=hx,
        hy=hy,
        has_heading=has_heading,
        area_ok=_area_ok(samples, params.poke_min_area_fraction, in_span),
        fallback_fraction=fallback,
    )
