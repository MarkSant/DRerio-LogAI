"""The analysis window of a pre-recorded video, evaluated for DISPLAY while it plays.

The worker shows a video whole, from its first frame; the analysis only starts
when the window's START condition is met (ADR-011). :class:`PreviewWindow` tells
the Video Analysis tab when that happens. It feeds the SAME engine the live
session uses (:class:`~zebtrack.core.recording.condition_runtime.ConditionRuntime`
over ``core/conditions/evaluator``) with the frames the worker analyses, on the
video's own clock (PTS).

Display only, on purpose:

* the metrics are governed by the ``offline`` section of ``7_AnalysisWindow_``,
  which the analysis computes later from the recorded files. Nothing here is
  written to disk;
* nothing here may reach the recording. Any failure is logged once, reported as
  the state :data:`STATE_UNAVAILABLE`, and the evaluation stops for that video.

Where the two can differ, as the live session's own window already can:

* a ROI visit: the analysis smooths entries and exits over the next frames
  (``AnalysisService``'s enter/exit/minimum-visit filter), which needs the
  future; here a one-frame touch counts at once;
* the analysis drops short tracks first, reads recorded masks for the
  ``seg_overlap`` rule (``bbox_intersects`` without them, as here), and scales
  the buffered-ROI rule by the calibration;
* a run that records no ``3c`` sidecar leaves the analysis without the frames
  that have no detection, so an absence before the first one is seen only here.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

import structlog

from zebtrack.core.conditions import WindowEvent, WindowSpec
from zebtrack.core.recording.condition_runtime import (
    ConditionRuntime,
    RoiShape,
    WindowPhase,
    classes_from_observations,
)
from zebtrack.core.services.arduino_roi_evaluator import ArduinoRoiEvaluator
from zebtrack.core.services.roi_rule_resolver import resolve_roi_rule
from zebtrack.io.object_sidecar import partition_object_observations

__all__ = [
    "REASON_EVALUATOR_FAILED",
    "REASON_INPUTS_MISSING",
    "REASON_INVALID_SPEC",
    "STATE_NO_WINDOW",
    "STATE_UNAVAILABLE",
    "PreviewWindow",
    "PreviewWindowRequest",
    "preview_window_requests",
    "unavailable_state",
]

log = structlog.get_logger()

#: State token beside the ``WindowPhase`` ones: the window cannot be shown.
STATE_UNAVAILABLE: Final = "unavailable"
#: This video has no window, in a batch where another one has.
STATE_NO_WINDOW: Final = "none"

REASON_INVALID_SPEC: Final = "invalid_spec"
REASON_INPUTS_MISSING: Final = "inputs_missing"
REASON_EVALUATOR_FAILED: Final = "evaluator_failed"


@dataclass(frozen=True, slots=True)
class PreviewWindowRequest:
    """One video's window, resolved in the main process (picklable).

    ``spec=None`` means the stored window does not validate: the worker then
    reports it as unavailable instead of playing the video as if it had none.
    ``subject_names`` are the classes the PROJECT maps to the subject: all the
    analysis knows about roles in a run that records no ``3c`` sidecar.
    """

    spec: WindowSpec | None
    subject_names: tuple[str, ...] = ()


def preview_window_requests(
    project_data: Mapping[str, Any] | None,
    videos: Iterable[Mapping[str, Any]],
    find_entry: Callable[[str], Any],
) -> list[PreviewWindowRequest | None]:
    """The window of each task, by the rule the analysis uses; ``None`` = no window.

    ``find_entry`` maps a path to the project's video entry: a task built from a
    bare selection does not carry the entry's own ``analysis_window``.
    """
    from zebtrack.analysis.analysis_window_service import (
        InvalidWindowSpecError,
        project_subject_names,
        resolve_window_spec,
    )

    subjects = tuple(project_subject_names(project_data))
    requests: list[PreviewWindowRequest | None] = []
    for video in videos:
        path = video.get("path")
        found = find_entry(str(path)) if path else None
        entry = found if isinstance(found, Mapping) else video
        try:
            spec = resolve_window_spec(project_data, entry)
        except InvalidWindowSpecError:
            requests.append(PreviewWindowRequest(spec=None))
            continue
        requests.append(None if spec is None else PreviewWindowRequest(spec, subjects))
    return requests


def unavailable_state(reason: str, *, aquarium_id: int | None = None) -> dict[str, Any]:
    """The state message of a window that cannot be evaluated."""
    return {"state": STATE_UNAVAILABLE, "reason": reason, "aquarium_id": aquarium_id}


class _Stream:
    """One aquarium's window (``aquarium_id=None``: the single-aquarium video)."""

    def __init__(
        self,
        spec: WindowSpec,
        *,
        aquarium_id: int | None,
        rois: Sequence[RoiShape],
        role_names: Mapping[str, Iterable[str]],
        settings: Any,
    ) -> None:
        self.aquarium_id = aquarium_id
        self.rois = list(rois)
        # The PTS clock starts at 0 with the video: the origin is the video's own.
        self.runtime = ConditionRuntime(spec, role_names=role_names, clock_origin=lambda: 0.0)
        # The settings snapshot already carries the project's rule. Without masks
        # the analysis falls back to ``bbox_intersects``; the evaluator alone
        # would fall back to ``centroid_in`` (the live rule).
        rule = resolve_roi_rule(None, settings)
        if rule.rule == "seg_overlap":
            rule = replace(rule, rule="bbox_intersects")
        self._occupancy = ArduinoRoiEvaluator(
            [name for name, _polygon in self.rois],
            [polygon for _name, polygon in self.rois],
            rule_config=rule,
        )

    def step(
        self, frame: int, t_s: float, detections: Sequence[Any], observations: Iterable[Any]
    ) -> bool:
        """Feed one analysed frame; whether the phase changed."""
        boxes = [tuple(float(v) for v in det[:4]) for det in detections]
        needs_geometry = self.runtime.needs_subject_geometry
        update = self.runtime.step(
            frame=frame,
            t_capture_perf=t_s,
            classes=classes_from_observations(observations),
            subject_rois=self._occupancy.occupied_rois(boxes),
            subject_boxes=detections if needs_geometry else (),
            rois=self.rois if needs_geometry else (),
        )
        return update.phase_changed

    def state(self) -> dict[str, Any]:
        """The message that describes the current phase."""
        result = self.runtime.result
        start, stop = result.start, result.stop
        event = stop if self.runtime.phase is WindowPhase.FINISHED else start
        return {
            "state": self.runtime.phase.value,
            "aquarium_id": self.aquarium_id,
            "t_s": None if event is None else event.t_s,
            "frame": None if event is None else event.frame,
            "reason": None if event is None else event.reason,
            "start_t_s": None if start is None else start.t_s,
            "start_frame": None if start is None else start.frame,
            "on_start_not_met": self.runtime.spec.on_start_not_met,
            "on_stop": self.runtime.spec.on_stop,
        }


class PreviewWindow:
    """Evaluates one video's window and reports every change through ``emit``.

    Args:
        request: The window resolved by :func:`preview_window_requests`.
        rois_by_aquarium: ``{aquarium id: [(roi name, polygon)]}`` in the frame's
            pixels; the key ``None`` is a single-aquarium video.
        role_names: Role token -> class names, from the detector's role map.
        settings: The worker's settings snapshot (ROI rule).
        aquarium_polygons: ``{aquarium id: polygon}`` of a multi-aquarium video, to
            share the context objects out exactly as the ``3c`` sidecars do.
        has_objects: Whether this run records the ``3c`` sidecar. Without it the
            analysis cannot see a context class, so neither may the display.
        emit: Receives the state messages. Called at once with the first state.
    """

    def __init__(
        self,
        request: PreviewWindowRequest,
        *,
        rois_by_aquarium: Mapping[int | None, Sequence[RoiShape]],
        role_names: Mapping[str, Iterable[str]],
        settings: Any,
        has_objects: bool,
        emit: Callable[[dict[str, Any]], None],
        aquarium_polygons: Mapping[int, Any] | None = None,
    ) -> None:
        self._emit = emit
        self._aquarium_polygons = aquarium_polygons
        self._streams: list[_Stream] = []
        # Every analysed frame and the running count of those with a detection:
        # a START is back-dated by its hold, so the counters must look back.
        self._frames: list[int] = []
        self._detected: list[int] = [0]
        if request.spec is None:
            self._emit(unavailable_state(REASON_INVALID_SPEC))
            return
        try:
            from zebtrack.analysis.window_observations import missing_inputs

            for aquarium_id, rois in rois_by_aquarium.items():
                missing = missing_inputs(
                    request.spec,
                    has_objects=has_objects,
                    subject_names=request.subject_names,
                    roi_names=[name for name, _polygon in rois],
                )
                if missing:
                    # As in the analysis, one aquarium's missing ROI is its own.
                    log.warning(
                        "preview_window.inputs_missing", aquarium_id=aquarium_id, missing=missing
                    )
                    self._emit(unavailable_state(REASON_INPUTS_MISSING, aquarium_id=aquarium_id))
                    continue
                stream = _Stream(
                    request.spec,
                    aquarium_id=aquarium_id,
                    rois=rois,
                    role_names=role_names,
                    settings=settings,
                )
                self._streams.append(stream)
                self._emit(stream.state())
        # except Exception justified: a display aid must never stop the recording
        except Exception:
            self._fail()

    @property
    def active(self) -> bool:
        """Whether the window is being evaluated (``False`` once unavailable)."""
        return bool(self._streams)

    def step(
        self,
        frame: int,
        t_s: float,
        detections_by_aquarium: Mapping[Any, Sequence[Any]],
        observations: Sequence[Mapping[str, Any]],
    ) -> None:
        """Feed one analysed frame, dated by its PTS. Never raises."""
        if not self._streams:
            return
        try:
            self._frames.append(frame)
            self._detected.append(self._detected[-1] + bool(any(detections_by_aquarium.values())))
            parts: Mapping[Any, Sequence[Mapping[str, Any]]] = {None: observations}
            if self._aquarium_polygons is not None:
                parts = partition_object_observations(observations, self._aquarium_polygons)
            for stream in self._streams:
                own = parts.get(stream.aquarium_id) or ()
                detections = detections_by_aquarium.get(stream.aquarium_id) or ()
                if stream.step(frame, t_s, detections, own):
                    self._emit(stream.state())
        # except Exception justified: a display aid must never stop the recording
        except Exception:
            self._fail()

    def finish(self) -> None:
        """The video ended: close the window(s). Never raises."""
        try:
            for stream in self._streams:
                if stream.runtime.finish().phase_changed:
                    self._emit(stream.state())
        # except Exception justified: a display aid must never stop the recording
        except Exception:
            self._fail()

    def counters(self) -> dict[str, int]:
        """Analysed and detected frames INSIDE the window; ``{}`` when unavailable.

        With several aquariums, from the first START to the last STOP.
        """
        if not self._streams:
            return {}
        results = [stream.runtime.result for stream in self._streams]
        starts = [r.start.frame for r in results if r.start is not None]
        if not starts:
            return {"window_processed_frames": 0, "window_detected_frames": 0}
        first = bisect_left(self._frames, min(starts))
        waiting = any(s.runtime.phase is WindowPhase.WAITING_START for s in self._streams)
        last = (
            len(self._frames) if waiting else self._last_index([r.stop for r in results if r.start])
        )
        return {
            "window_processed_frames": max(0, last - first),
            "window_detected_frames": max(0, self._detected[last] - self._detected[first]),
        }

    def _last_index(self, stops: Sequence[WindowEvent | None]) -> int:
        """Index just past the window's last frame; the stream's end while open."""
        closed = [stop.frame for stop in stops if stop is not None]
        if len(closed) < len(stops):
            return len(self._frames)
        return bisect_right(self._frames, max(closed))

    def _fail(self) -> None:
        log.error("preview_window.failed", exc_info=True)
        self._streams = []
        self._emit(unavailable_state(REASON_EVALUATOR_FAILED))
