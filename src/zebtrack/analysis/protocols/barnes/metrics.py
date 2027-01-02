"""The Barnes protocol's ``compute_metrics`` (ADR-014, CONTRACTS §6–§7).

One trial per video. Reads a :class:`ProtocolContext` and returns
``report["protocol_metrics"]``: with status ``ok`` the keys are exactly
``contract.METRICS_KEYS`` in that order; otherwise the contract's ``unavailable``
form, decided in this order: ``no_rois``, ``layout_unresolved``, ``multi_animal``,
``no_trajectory``. Every case that loses information adds a translated warning to
``context.warnings`` (the report's validation warnings).

Timing:

* ``t0`` (``t_start_s``) is the window's START; without one, the first detection
  (``start_source="recording"``, warned);
* the CEILING is ``max_trial_s``, or the window's own ceiling (the ``delay`` after
  START its STOP waits for) when that is shorter: a rat the window stopped watching
  is censored where the watching stopped (both values warned);
* the trial ends at ``min(window STOP or last detection, t0 + ceiling)``: the
  visits, errors and strategy are counted up to there;
* the entry is NEVER re-detected here: it is the window's STOP when its reason is
  ``burrow_entry`` (ADR-011, one evaluator). The one exception reads no entry rule:
  a recording that ENDED before the ceiling with the rat still at the escape hole
  (``entry_at_cut``, metrics v3) is the lab stopping the camera at the entry, dated
  at the rat's arrival at the hole (``entry_source="recording_cut"``, warned); the
  trial then ends there, as it ends at a window entry;
* the TRIAL SPAN (metrics v2) runs from ``t0`` to the entry, or, without a measured
  entry, to ``min(t0 + ceiling, last detection)`` — and never past the window STOP:
  the window defines what was analysed, and the report's ROI analyser was already cut
  there. A STOP before the lab's end of the span is warned. The trial path, the
  quadrant times and the undetected time are measured over it, so target + outside
  quadrant = the span: the lab sheet's "Distancia" and "Tempo Quadrante (Toca/Fora)";
* the encounter is never after the entry: without a detected visit to ``toca``
  before a measured entry, the entry is the encounter (``encounter_source="entry"``,
  warned). When that entry is the ONLY hole the trial has (no visit detected at
  all), the first-hole metrics and the strategy are not measured (warned);
* a visit already under way at ``t0`` names the first hole, but its latency (the
  first-error latency, or the encounter latency for the target) is not measured
  (``None``, warned): it is never reported as 0.

``visits_by_distance`` has ``int`` keys in memory; a JSON round-trip turns them
into ``str`` (CONTRACTS §7). Pure: no Tk, no I/O.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Final

import numpy as np
import structlog

from zebtrack.analysis.protocols.barnes.contract import (
    METRICS_VERSION,
    QUADRANT_ROI,
    STOP_REASON_BURROW_ENTRY,
    STOP_REASON_END_OF_STREAM,
    BarnesParams,
    EncounterSource,
    EntrySource,
    StartSource,
    TrialType,
    error_score,
    infer_n_holes,
    max_offset,
    parse_barnes_params,
    parse_barnes_video_inputs,
    window_ceiling_s,
)
from zebtrack.analysis.protocols.barnes.head_point import FALLBACK_WARN_FRACTION
from zebtrack.analysis.protocols.barnes.layout import ResolvedLayout, resolve_layout
from zebtrack.analysis.protocols.barnes.strategy import (
    classify_strategy,
    count_center_crossings,
    resolve_strategy,
    strategy_features,
)
from zebtrack.analysis.protocols.barnes.visits import (
    HoleVisit,
    SubjectSamples,
    detect_hole_visits,
    path_length_cm,
    subject_samples,
    visits_in_trial,
)
from zebtrack.analysis.protocols.base import (
    ProtocolContext,
    UnavailableReason,
    unavailable_metrics,
)
from zebtrack.analysis.track_significance import count_subjects
from zebtrack.core.services.experiment_profile import ProtocolId
from zebtrack.i18n import _

__all__ = ["compute_barnes_metrics"]

logger = structlog.get_logger()

#: Two instants closer than this are the same instant (float noise, never a frame).
_TIME_TOL_S: Final = 1e-6

#: ``kind`` of the conditions-engine node that can end a window with
#: ``burrow_entry`` (``BurrowEntry``, preset v2). A window whose spec has one can
#: detect an entry, so a STOP for another reason means the entry did not happen.
_BURROW_ENTRY_NODE_KIND: Final = "burrow_entry"


def _unavailable(reason: UnavailableReason) -> dict[str, Any]:
    return unavailable_metrics(ProtocolId.BARNES.value, reason, version=METRICS_VERSION)


def _spec_has_kind(node: Any, kind: str) -> bool:
    """Whether a window spec (JSON form) contains a node of ``kind`` anywhere."""
    if isinstance(node, Mapping):
        if node.get("kind") == kind:
            return True
        return any(_spec_has_kind(value, kind) for value in node.values())
    if isinstance(node, list | tuple):
        return any(_spec_has_kind(item, kind) for item in node)
    return False


def _effective_ceiling(context: ProtocolContext, params: BarnesParams) -> BarnesParams:
    """``params`` with ``max_trial_s`` = the EFFECTIVE ceiling of this trial.

    ``min(max_trial_s, the window's own ceiling)``. ``max_trial_s`` re-applies a
    Barnes window only where the window follows it (the wizard); an edited window, or
    a project made before the ceiling was editable, can disagree. A window that stops
    sooner stopped WATCHING the rat there, so censoring at ``max_trial_s`` would
    report a time nobody observed; a window that runs longer is cut at
    ``max_trial_s``. Either way the two values and the one used are warned.
    """
    window = context.window
    ceiling = window_ceiling_s(window.spec) if window is not None else None
    if ceiling is None or math.isclose(ceiling, params.max_trial_s, abs_tol=_TIME_TOL_S):
        return params
    used = min(ceiling, params.max_trial_s)
    logger.warning(
        "barnes.window_ceiling_mismatch",
        window_s=ceiling,
        max_trial_s=params.max_trial_s,
        used_s=used,
    )
    context.warnings.append(
        _(
            "The analysis window stops at most {window} s after the start, but the Barnes "
            "trial ceiling of this project is {ceiling} s; the Barnes metrics use the "
            "shorter, {used} s, for the censoring and the trial span."
        ).format(window=f"{ceiling:g}", ceiling=f"{params.max_trial_s:g}", used=f"{used:g}")
    )
    return params.model_copy(update={"max_trial_s": used})


def _cut_entry_t(
    context: ProtocolContext,
    samples: SubjectSamples,
    layout: ResolvedLayout,
    trial_type: TrialType,
    t0: float,
    params: BarnesParams,
    gap_threshold_s: float,
) -> float | None:
    """When the rat reached the escape hole of a recording cut at the entry, or ``None``.

    The lab stops the recording when the rat goes in, a median 1.8 s after the entry
    (VALIDATION.md §7.6), often before the window's ``BurrowEntry`` could confirm
    it: the rat is still seen, beside and half over the hole, on the last frame. Such
    a trial entered; it is not censored. All of these must hold:

    * ``params.entry_at_cut``, a training trial, and a window that can detect an
      entry (a ``burrow_entry`` node) and stopped because the recording ENDED
      (``end_of_stream``) before the ceiling ``t0 + max_trial_s``;
    * the rat was last seen less than ``entry_absent_s`` before that end: longer, and
      it vanished, which the window's own "vanished into it" run decides;
    * at that last detection its centre is within ``entry_cut_max_distance`` HOLE
      radii of the ``toca`` centre. A hole radius is the median equal-area radius of
      the table's hole ROIs: the holes are one size, so a ``toca`` drawn larger than
      the others (a hand-drawn rectangle) does not stretch the reach.

    Dated at the start of the rat's final stay there: the first of the consecutive
    last detections within that distance, a tracking gap longer than
    ``gap_threshold_s`` ending an earlier stay. A stay that began at the trial's first
    detection has no arrival to date (``None``, the trial stays censored). This reads
    where the recording left the rat; it never re-runs the window's entry rule.
    """
    window = context.window
    if (
        not params.entry_at_cut
        or trial_type is TrialType.PROBE
        or window is None
        or window.stop is None
        or window.stop.reason != STOP_REASON_END_OF_STREAM
        or not _spec_has_kind(window.spec, _BURROW_ENTRY_NODE_KIND)
    ):
        return None
    end_t = float(window.stop.t_s)
    if end_t >= t0 + params.max_trial_s - _TIME_TOL_S:
        return None
    # ``resolve_layout`` gives no layout without a usable ``toca`` or with a hole of no
    # area, so the target exists and the median area is positive.
    target = next(hole for hole in layout.holes if hole.offset == 0)
    hole_area = float(np.median([hole.area_px for hole in layout.holes]))
    seen = (samples.t_s >= t0) & (samples.t_s <= end_t + _TIME_TOL_S)
    t_s = samples.t_s[seen]
    if t_s.size == 0 or end_t - float(t_s[-1]) >= params.entry_absent_s:
        return None
    centre = target.roi.geometry.centroid
    reach = params.entry_cut_max_distance * math.sqrt(hole_area / math.pi)
    near = np.hypot(samples.cx[seen] - centre.x, samples.cy[seen] - centre.y) <= reach
    if not bool(near[-1]):
        return None
    # A stay is broken by a sample away from the hole or by a gap the rat may have
    # left in unseen: its first sample follows the last break.
    breaks = np.flatnonzero(~near[:-1] | (np.diff(t_s) > gap_threshold_s))
    first = int(breaks[-1]) + 1 if breaks.size else 0
    if first == 0:
        return None
    return float(t_s[first])


def _entry(
    context: ProtocolContext,
    trial_type: TrialType,
    t0: float,
    params: BarnesParams,
    cut_t: float | None,
) -> tuple[float | None, bool | None, EntrySource]:
    """``(entry_latency_s, entry_censored, entry_source)``.

    An entry the window found AFTER ``t0 + max_trial_s`` is past the protocol
    ceiling: censored at ``max_trial_s``, exactly like no entry at all. ``cut_t`` is
    :func:`_cut_entry_t`: a recording cut at the entry, warned.
    """
    if trial_type is TrialType.PROBE:
        return None, None, EntrySource.NOT_APPLICABLE
    window = context.window
    if (
        window is not None
        and window.stop is not None
        and window.stop.reason == STOP_REASON_BURROW_ENTRY
    ):
        latency = float(window.stop.t_s) - t0
        if latency > params.max_trial_s:
            return params.max_trial_s, True, EntrySource.CENSORED
        return latency, False, EntrySource.WINDOW
    if cut_t is not None and window is not None and window.stop is not None:
        latency = cut_t - t0
        logger.warning(
            "barnes.entry_from_recording_cut",
            entry_s=latency,
            recording_end_s=float(window.stop.t_s) - t0,
        )
        context.warnings.append(
            _(
                "The recording stopped {end:.1f} s after the start, before the trial "
                "ceiling ({ceiling:g} s), with the rat still at the escape hole: the burrow "
                "entry is taken from the rat's arrival at the hole, {entry:.2f} s after the "
                "start (the lab stops the recording when the rat goes in). Check this video."
            ).format(
                end=float(window.stop.t_s) - t0,
                ceiling=params.max_trial_s,
                entry=latency,
            )
        )
        return latency, False, EntrySource.RECORDING_CUT
    if window is not None and _spec_has_kind(window.spec, _BURROW_ENTRY_NODE_KIND):
        return params.max_trial_s, True, EntrySource.CENSORED
    context.warnings.append(
        _(
            "The analysis window of this Barnes trial cannot detect the burrow entry "
            "(it has no burrow_entry stop); the entry latency was not measured."
        )
    )
    return None, None, EntrySource.UNAVAILABLE


def _quadrant_time(
    context: ProtocolContext, layout: ResolvedLayout, t0: float, span_end: float
) -> tuple[float | None, float | None, float | None]:
    """``(target_quadrant_time_s, target_quadrant_time_pct, outside_quadrant_time_s)``.

    The report's ROI analyser (its rule and debounce) measured over the trial span
    ``[t0, span_end]`` — the same span as the percentage's denominator, so the
    percentage stays within 0-100 even when the window (or the recording, without
    one) outlasts ``max_trial_s``. Outside = span - target, so the two add up to the
    span as in the lab's sheet (time the rat was not detected counts as outside).
    """
    times: Mapping[str, Mapping[str, float]] = (
        context.roi_analyzer.get_time_spent_in_rois(t0, span_end)
        if context.roi_analyzer is not None
        else {}
    )
    entry = times.get(QUADRANT_ROI) if layout.quadrant is not None else None
    if entry is None:
        context.warnings.append(
            _(
                "The Barnes ROI {roi} is missing; the time in the target quadrant was not computed."
            ).format(roi=QUADRANT_ROI)
        )
        return None, None, None
    span = span_end - t0
    seconds = float(entry["seconds"])
    if seconds > span + _TIME_TOL_S:
        # The analyser counts a row's whole dt once it ends after t0, so a long
        # tracking gap right before START can push the sum past the span.
        logger.warning("barnes.quadrant_time_exceeds_span", seconds=seconds, span_s=span)
        context.warnings.append(
            _(
                "The time in the target quadrant ({seconds:.2f} s) came out longer than "
                "the trial span ({span:.2f} s); it was capped at the span."
            ).format(seconds=seconds, span=span)
        )
        seconds = span
    return seconds, seconds / span * 100.0, span - seconds


def _undetected_s(
    samples: SubjectSamples, t0: float, span_end: float, gap_threshold_s: float
) -> float:
    """Seconds of the span ``[t0, span_end]`` with no detection of the rat.

    The intervals between consecutive detections (and from ``t0`` to the first, and
    from the last to ``span_end``) longer than the gap threshold: the rule that
    keeps a step out of the path. They count as time OUTSIDE the target quadrant.
    """
    inside = samples.t_s[(samples.t_s > t0) & (samples.t_s < span_end)]
    gaps = np.diff(np.concatenate(([t0], inside, [span_end])))
    return float(gaps[gaps > gap_threshold_s].sum())


def _open_at_start(all_visits: list[HoleVisit], visits: list[HoleVisit], t0: float) -> bool:
    """Whether the trial's first visit was already under way at ``t0``.

    :func:`visits_in_trial` starts such a visit AT ``t0``; its real start is earlier,
    so no latency can be measured from it.
    """
    if not visits or visits[0].t_enter_s != t0:
        return False
    first = visits[0]
    return any(
        visit.roi == first.roi
        and visit.t_enter_s < t0
        and (visit.t_exit_s is None or visit.t_exit_s > t0)
        for visit in all_visits
    )


def _visit_rows(
    visits: list[HoleVisit],
    t0: float,
    encounter_t: float | None,
) -> tuple[list[dict[str, Any]], list[bool]]:
    rows: list[dict[str, Any]] = []
    perseverative: list[bool] = []
    seen: set[int] = set()
    for order, visit in enumerate(visits, start=1):
        is_target = visit.offset == 0
        repeat = not is_target and visit.offset in seen
        seen.add(visit.offset)
        perseverative.append(repeat)
        t_enter = visit.t_enter_s - t0
        t_exit = None if visit.t_exit_s is None else visit.t_exit_s - t0
        rows.append(
            {
                "order": order,
                "roi": visit.roi,
                "offset": visit.offset,
                "distance": abs(visit.offset),
                "t_enter_s": t_enter,
                "t_exit_s": t_exit,
                "dwell_s": None if t_exit is None else t_exit - t_enter,
                "is_target": is_target,
                "is_perseverative": repeat,
                "before_encounter": encounter_t is None or visit.t_enter_s < encounter_t,
            }
        )
    return rows, perseverative


def _search_holes(
    visits: list[HoleVisit], encounter_t: float | None, source: EncounterSource
) -> list[tuple[int, float]]:
    """``(offset, t_enter_s)`` of the holes of the trial, in order.

    The detected visits; with an encounter taken from the entry, the visits before it
    and then the target at the entry: the rat found the hole there, so the first-hole
    metrics and the strategy see it as a visit to the target.
    """
    holes = [(visit.offset, visit.t_enter_s) for visit in visits]
    if source is EncounterSource.ENTRY and encounter_t is not None:
        holes = [hole for hole in holes if hole[1] < encounter_t] + [(0, encounter_t)]
    return holes


def _first_hole(
    holes: list[tuple[int, float]], t0: float, params: BarnesParams, *, open_at_start: bool
) -> tuple[int | None, int | None, float | None, int | None]:
    """``(first offset, first score, first-error latency, attempts to target)``.

    Every trial (metrics v2). ``None`` everywhere when no hole was visited. A first
    visit already under way at ``t0`` keeps its hole and score, but its latency is
    not measured (``None``, never 0).
    """
    if not holes:
        return None, None, None, None
    offset, t_enter = holes[0]
    first_error = None if offset == 0 or open_at_start else t_enter - t0
    attempts = next((order for order, hole in enumerate(holes, start=1) if hole[0] == 0), None)
    return offset, error_score(offset, params.probe_score_cap), first_error, attempts


def _effective_params(context: ProtocolContext, params: BarnesParams) -> BarnesParams | None:
    """``params`` with ``n_holes`` set to the count the ROI names describe.

    The project's ``n_holes`` records ITS table (and fixes the tidy columns), but a
    video's layout is what was drawn on it: offsets, distances, strategy steps and
    the ``visits_by_distance`` keys follow the names (CONTRACTS §3.2). A mismatch is
    warned. ``None`` (warned) when the names describe no Barnes table at all.
    """
    effective = infer_n_holes(roi.name for roi in context.rois)
    if effective is None:
        context.warnings.append(
            _(
                "The Barnes metrics were not computed: no decoy hole ROI (buraco_+01, "
                "buraco_-01, ...) was found."
            )
        )
        return None
    if effective == params.n_holes:
        return params
    logger.warning(
        "barnes.metrics.hole_count_mismatch", declared=params.n_holes, effective=effective
    )
    context.warnings.append(
        _(
            "The Barnes ROIs of this video describe a table of {effective} holes, but the "
            "project declares {declared}; the Barnes metrics use {effective} holes."
        ).format(effective=effective, declared=params.n_holes)
    )
    return params.model_copy(update={"n_holes": effective})


def _encounter(
    context: ProtocolContext,
    visits: list[HoleVisit],
    entry_t: float | None,
) -> tuple[float | None, EncounterSource]:
    """``(encounter time, source)``; the encounter never follows the entry.

    The first detected visit to ``toca``. Without one, a measured entry is the
    encounter (B11: the window closed on the entry while the nose poke went
    undetected, and the encounter came out censored at the ceiling), warned.
    """
    target = next((visit for visit in visits if visit.offset == 0), None)
    if target is not None:
        return target.t_enter_s, EncounterSource.VISIT
    if entry_t is None:
        return None, EncounterSource.CENSORED
    logger.warning("barnes.encounter_from_entry", entry_t=entry_t)
    context.warnings.append(
        _(
            "No nose poke in the escape hole was detected before the burrow entry; the "
            "encounter is the entry (the rat cannot enter without finding the hole)."
        )
    )
    return entry_t, EncounterSource.ENTRY


def _span_end(
    context: ProtocolContext,
    samples: SubjectSamples,
    t0: float,
    entry_t: float | None,
    trial_end: float,
    params: BarnesParams,
) -> tuple[float, float | None]:
    """``(end of the trial span, the lab's end when the window cut it)``.

    The lab's end: the entry; else the ceiling, capped by the recording. The
    recording ends at its last detection, or later when the window saw more of it
    (``trial_end``, never past the ceiling): the span is never shorter than the trial
    the visits are counted in, so it is never empty.

    The window defines what was analysed (ADR-011): the report's ROI analyser was cut
    at its STOP, so the span never runs past it. ``trial_end`` never does either, so a
    cut span still covers the whole trial.
    """
    lab_end = (
        entry_t
        if entry_t is not None
        else max(min(t0 + params.max_trial_s, float(samples.t_s[-1])), trial_end)
    )
    window = context.window
    if window is not None and window.stop is not None:
        stop_t = float(window.stop.t_s)
        if stop_t < lab_end - _TIME_TOL_S:
            return stop_t, lab_end
    return lab_end, None


def _trial_bounds(
    context: ProtocolContext, samples: SubjectSamples, params: BarnesParams
) -> tuple[float, StartSource, float] | None:
    """``(t0, start_source, trial_end)``, or ``None`` when there is nothing to measure.

    Nothing to measure: no detection, an empty window, or no detection between
    ``t0`` and the trial end.
    """
    window = context.window
    if len(samples) == 0 or (window is not None and window.is_empty):
        return None
    if window is not None and window.start is not None:
        t0, source = float(window.start.t_s), StartSource.WINDOW
    else:
        t0, source = float(samples.t_s[0]), StartSource.RECORDING
    stop_t = (
        float(window.stop.t_s)
        if window is not None and window.stop is not None
        else float(samples.t_s[-1])
    )
    trial_end = min(stop_t, t0 + params.max_trial_s)
    in_trial = (samples.t_s >= t0) & (samples.t_s <= trial_end)
    if not trial_end > t0 or not bool(in_trial.any()):
        return None
    return t0, source, trial_end


def compute_barnes_metrics(context: ProtocolContext) -> dict[str, Any]:
    """``report["protocol_metrics"]`` of one Barnes trial (module docstring)."""
    params, param_warnings = parse_barnes_params(context.profile.protocol_params)
    inputs, input_warnings = parse_barnes_video_inputs(context.inputs)
    context.warnings.extend(param_warnings)
    context.warnings.extend(input_warnings)

    if not context.rois:
        context.warnings.append(_("This video has no ROIs; the Barnes metrics need the hole ROIs."))
        return _unavailable(UnavailableReason.NO_ROIS)

    effective_params = _effective_params(context, params)
    if effective_params is None:
        return _unavailable(UnavailableReason.LAYOUT_UNRESOLVED)
    params = effective_params
    resolution = resolve_layout(context.rois, context.arena_polygon_px, params.n_holes)
    if resolution.duplicates:
        context.warnings.append(
            _(
                "Several ROIs share the Barnes name(s) {names}; the Barnes metrics use the "
                "first ROI of each name."
            ).format(names=", ".join(resolution.duplicates))
        )
    layout = resolution.layout
    if layout is None:
        if resolution.missing:
            context.warnings.append(
                _(
                    "The Barnes metrics were not computed: hole ROIs missing or empty: {names}."
                ).format(names=", ".join(resolution.missing))
            )
        else:
            context.warnings.append(
                _("The Barnes metrics were not computed: the hole ROIs do not form a ring.")
            )
        return _unavailable(UnavailableReason.LAYOUT_UNRESOLVED)

    n_subjects = count_subjects(context.trajectory)
    if n_subjects > 1:
        context.warnings.append(
            _("The Barnes metrics need one animal per video; this trajectory has {count}.").format(
                count=n_subjects
            )
        )
        return _unavailable(UnavailableReason.MULTI_ANIMAL)

    gap_threshold_s = float(context.behavioral_analyzer.gap_threshold_s)
    samples = subject_samples(
        context.trajectory,
        pixelcm_x=context.pixelcm_x,
        pixelcm_y=context.pixelcm_y,
        gap_threshold_s=gap_threshold_s,
    )
    params = _effective_ceiling(context, params)
    bounds = _trial_bounds(context, samples, params)
    if bounds is None:
        context.warnings.append(
            _("The Barnes trial has no detection to measure; the Barnes metrics were not computed.")
        )
        return _unavailable(UnavailableReason.NO_TRAJECTORY)
    t0, start_source, trial_end = bounds
    if start_source is StartSource.RECORDING:
        context.warnings.append(
            _(
                "The analysis window has no START; the Barnes trial is timed from the "
                "first detection."
            )
        )

    trial_type = inputs.trial_type or params.default_trial_type
    cut_t = _cut_entry_t(context, samples, layout, trial_type, t0, params, gap_threshold_s)
    if cut_t is not None:
        # The trial ends at the entry, as it ends at a window entry (whose STOP is it).
        trial_end = min(trial_end, cut_t)
    detection = detect_hole_visits(samples, layout.holes, params, area_span=(t0, trial_end))
    visits = visits_in_trial(detection.visits, t0, trial_end)
    unmeasured = visits_in_trial(detection.unmeasured, t0, trial_end)
    if unmeasured:
        context.warnings.append(
            _(
                "{count} possible hole visit(s) were left out of the Barnes metrics: the "
                "slowdown filter (visit_max_speed_cm_s) could not measure the speed around "
                "them (tracking gaps)."
            ).format(count=len(unmeasured))
        )
    fallback = detection.head_point_fallback_fraction
    if fallback is not None and fallback > FALLBACK_WARN_FRACTION:
        context.warnings.append(
            _(
                "The head_point visit rule had no heading on {pct:.0f} % of this Barnes "
                "trial's frames (the rat had not moved yet, or reappeared after a tracking "
                "gap) and judged them by the body centre, which may miss or add nose pokes."
            ).format(pct=100.0 * fallback)
        )

    entry_latency, entry_censored, entry_source = _entry(context, trial_type, t0, params, cut_t)
    entry_t: float | None = None
    if (
        entry_source in (EntrySource.WINDOW, EntrySource.RECORDING_CUT)
        and entry_latency is not None
    ):
        entry_t = t0 + entry_latency
    encounter_t, encounter_source = _encounter(context, visits, entry_t)
    open_at_start = _open_at_start(detection.visits, visits, t0)
    if open_at_start:
        logger.warning("barnes.first_visit_open_at_start", roi=visits[0].roi)
        context.warnings.append(
            _(
                "The rat was already in {roi} at the trial start (the visit began before "
                "START), so the latency of that visit was not measured."
            ).format(roi=visits[0].roi)
        )
    # The target already under way at START: the encounter happened, unmeasured.
    encounter_unmeasured = open_at_start and visits[0].offset == 0
    span_end, lab_end = _span_end(context, samples, t0, entry_t, trial_end, params)
    if lab_end is not None:
        logger.warning("barnes.span_cut_by_window", stop_s=span_end - t0, lab_s=lab_end - t0)
        context.warnings.append(
            _(
                "The analysis window stopped {stop:.2f} s after the start, before the end of "
                "the Barnes trial ({end:.2f} s: the burrow entry or the ceiling). The trial "
                "span, the trial path and the quadrant times end at the window's stop, so "
                "target + outside quadrant time is not the lab's measure."
            ).format(stop=span_end - t0, end=lab_end - t0)
        )

    visit_rows, perseverative = _visit_rows(visits, t0, encounter_t)
    primary_cutoff = encounter_t if encounter_t is not None else np.inf
    total_cutoff = entry_t if entry_t is not None else trial_end
    primary_errors = sum(1 for v in visits if v.offset != 0 and v.t_enter_s < primary_cutoff)
    total_errors = sum(1 for v in visits if v.offset != 0 and v.t_enter_s < total_cutoff)
    perseverative_errors = sum(
        1
        for v, repeat in zip(visits, perseverative, strict=True)
        if repeat and v.t_enter_s < total_cutoff
    )

    def path_to(t_event: float | None) -> float | None:
        if t_event is None:
            return None
        return path_length_cm(
            samples,
            t0,
            t_event,
            pixelcm_x=context.pixelcm_x,
            pixelcm_y=context.pixelcm_y,
            gap_threshold_s=gap_threshold_s,
        )

    quadrant_s, quadrant_pct, outside_s = _quadrant_time(context, layout, t0, span_end)

    visits_by_distance = {d: 0 for d in range(max_offset(params.n_holes) + 1)}
    for visit in visits:
        visits_by_distance[abs(visit.offset)] += 1

    # The search: the holes up to and including the first target hole (all of them
    # when the target was never found).
    holes = _search_holes(visits, encounter_t, encounter_source)
    # Only the target at an encounter taken from the entry: no hole visit was
    # detected at all, so a "perfect run" here would be a detection failure.
    synthetic_only = encounter_source is EncounterSource.ENTRY and len(holes) == 1
    first_target = next((i for i, hole in enumerate(holes) if hole[0] == 0), None)
    search = holes if first_target is None else holes[: first_target + 1]
    search_end = trial_end if encounter_t is None else encounter_t
    search_span = (samples.t_s >= t0) & (samples.t_s <= search_end)
    crossings = count_center_crossings(
        layout.in_center_disk(
            samples.cx[search_span], samples.cy[search_span], params.center_radius_ratio
        )
    )
    features = strategy_features(
        [offset for offset, _t in search],
        errors_before_target=primary_errors,
        center_crossings=crossings,
        params=params,
    )
    strategy_auto = classify_strategy(
        features, found_target=encounter_t is not None, n_visits=len(holes), params=params
    )
    first_hole = _first_hole(holes, t0, params, open_at_start=open_at_start)
    if synthetic_only:
        logger.warning("barnes.no_hole_visit_detected", entry_t=entry_t)
        context.warnings.append(
            _(
                "No hole visit was detected in this Barnes trial, only the burrow entry: "
                "the first hole, its score, the first-error latency, the attempts to the "
                "target and the automatic search strategy were not measured. Check the "
                "hole ROIs of this video."
            )
        )
        strategy_auto = None
        first_hole = (None, None, None, None)
    strategy, strategy_source = resolve_strategy(strategy_auto, inputs.strategy_override)

    logger.info(
        "barnes.metrics.computed",
        trial_type=trial_type.value,
        visits=len(visits),
        encounter_source=encounter_source.value,
        entry_source=entry_source.value,
        strategy=None if strategy is None else strategy.value,
        visit_rule=params.visit_rule,
    )
    return {
        "status": "ok",
        "protocol": ProtocolId.BARNES.value,
        "version": METRICS_VERSION,
        "reason": None,
        "trial_type": trial_type.value,
        "n_holes": params.n_holes,
        "t_start_s": t0,
        "start_source": start_source.value,
        "encounter_latency_s": (
            params.max_trial_s
            if encounter_t is None
            else None
            if encounter_unmeasured
            else encounter_t - t0
        ),
        "encounter_censored": encounter_t is None,
        "encounter_source": encounter_source.value,
        "entry_latency_s": entry_latency,
        "entry_censored": entry_censored,
        "entry_source": entry_source.value,
        "trial_span_s": span_end - t0,
        "primary_errors": primary_errors,
        "total_errors": total_errors,
        "perseverative_errors": perseverative_errors,
        "primary_path_length_cm": None if encounter_unmeasured else path_to(encounter_t),
        "entry_path_length_cm": path_to(entry_t),
        "trial_path_length_cm": path_to(span_end),
        "target_quadrant_time_s": quadrant_s,
        "target_quadrant_time_pct": quadrant_pct,
        "outside_quadrant_time_s": outside_s,
        "trial_span_undetected_s": _undetected_s(samples, t0, span_end, gap_threshold_s),
        "visits_by_distance": visits_by_distance,
        "visit_sequence": visit_rows,
        "strategy": None if strategy is None else strategy.value,
        "strategy_source": None if strategy_source is None else strategy_source.value,
        "strategy_auto": None if strategy_auto is None else strategy_auto.value,
        "strategy_features": features.as_dict(),
        "first_hole_offset": first_hole[0],
        "first_hole_score": first_hole[1],
        "first_error_latency_s": first_hole[2],
        "attempts_to_target": first_hole[3],
        "visit_rule": params.visit_rule,
        "head_point_fallback_fraction": fallback,
    }
