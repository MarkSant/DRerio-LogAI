"""The analysis window evaluated for display while a pre-recorded video plays."""

from __future__ import annotations

import pickle
from typing import Any

import pytest
from tests.helpers.prerecorded_pipeline import load_pristine_settings

from zebtrack.core.conditions import WindowSpec
from zebtrack.core.video.preview_window import (
    REASON_EVALUATOR_FAILED,
    REASON_INPUTS_MISSING,
    REASON_INVALID_SPEC,
    PreviewWindow,
    PreviewWindowRequest,
    preview_window_requests,
)

LEFT = [(0, 0), (50, 0), (50, 100), (0, 100)]
RIGHT = [(50, 0), (100, 0), (100, 100), (50, 100)]
ROLES = {"subject": ["rat"], "context": ["experimenter"]}


def _spec(start: dict | None, stop: dict | None = None, **kw) -> WindowSpec:
    return WindowSpec.model_validate({"start": start, "stop": stop, **kw})


def _gone(name: str = "experimenter", frames: int = 3) -> dict:
    """``name`` absent for ``frames`` frames: fires late, dated at the first one."""
    return {
        "kind": "persist",
        "level": {"kind": "class_presence", "target": {"class": name}, "present": False},
        "hold": {"frames": frames},
    }


def _enter(roi: str) -> dict:
    return {"kind": "roi_edge", "roi": roi, "edge": "enter"}


def _box(x: float, y: float = 50.0) -> tuple[Any, ...]:
    return (x - 5, y - 5, x + 5, y + 5, 0.9, 1, 0)


def _seen(name: str, x: float = 20.0, y: float = 20.0, aquarium_id: int | None = None) -> dict:
    return {
        "class_id": 0,
        "class_name": name,
        "role": "subject" if name == "rat" else "context",
        "bbox": (x - 5, y - 5, x + 5, y + 5),
        "confidence": 0.9,
        "aquarium_id": aquarium_id,
    }


class _Window:
    def __init__(self, spec: WindowSpec | None, *, rois: Any = None, settings: Any = None, **kw):
        self.states: list[dict[str, Any]] = []
        self.window = PreviewWindow(
            PreviewWindowRequest(spec, kw.pop("subject_names", ())),
            rois_by_aquarium={None: [("hole", RIGHT)]} if rois is None else rois,
            role_names=ROLES,
            settings=settings or load_pristine_settings(),
            has_objects=kw.pop("has_objects", True),
            emit=self.states.append,
            **kw,
        )

    def named(self) -> list[str]:
        return [state["state"] for state in self.states]


class TestStates:
    def test_start_is_reported_with_its_own_frame_and_video_time(self):
        run = _Window(_spec(_gone(), _enter("hole")))
        for frame in range(4):
            run.window.step(frame, frame * 0.1, {None: [_box(20)]}, [_seen("experimenter")])
        for frame in range(4, 8):
            run.window.step(frame, frame * 0.1, {None: [_box(20)]}, [])

        waiting, started = run.states
        assert (waiting["state"], waiting["frame"]) == ("waiting_start", None)
        assert started["state"] == "in_analysis"
        # Confirmed on frame 6; the condition began at frame 4.
        assert (started["frame"], started["start_frame"]) == (4, 4)
        assert started["t_s"] == pytest.approx(0.4)

        run.window.step(8, 0.8, {None: [_box(80)]}, [])
        finished = run.states[-1]
        assert (finished["state"], finished["frame"]) == ("finished", 8)
        assert finished["reason"] == "roi_edge"
        assert finished["start_frame"] == 4
        assert finished["start_t_s"] == pytest.approx(0.4)

    def test_the_end_of_the_video_closes_an_open_window(self):
        run = _Window(_spec(None, _enter("hole")))
        for frame in range(3):
            run.window.step(frame, frame * 0.1, {None: [_box(20)]}, [])
        run.window.finish()

        assert run.named()[-1] == "finished"
        assert run.states[-1]["reason"] == "end_of_stream"

    def test_a_start_never_met_is_said_at_the_end(self):
        run = _Window(_spec(_gone(), on_start_not_met="empty"))
        run.window.step(0, 0.0, {None: []}, [_seen("experimenter")])
        run.window.finish()

        assert run.named() == ["waiting_start", "start_not_met"]
        assert run.states[-1]["on_start_not_met"] == "empty"


class TestUnavailable:
    def test_an_invalid_stored_window_is_reported_not_ignored(self):
        run = _Window(None)
        run.window.step(0, 0.0, {None: [_box(20)]}, [])
        run.window.finish()

        assert [(s["state"], s["reason"]) for s in run.states] == [
            ("unavailable", REASON_INVALID_SPEC)
        ]
        assert run.window.counters() == {}

    def test_a_roi_the_video_does_not_have_makes_it_unavailable(self):
        run = _Window(_spec(None, _enter("burrow")))
        assert [(s["state"], s["reason"]) for s in run.states] == [
            ("unavailable", REASON_INPUTS_MISSING)
        ]

    @pytest.mark.parametrize(
        ("subject_names", "state"), [((), "unavailable"), (("experimenter",), "waiting_start")]
    )
    def test_without_the_sidecar_only_the_projects_subjects_can_be_read(self, subject_names, state):
        run = _Window(_spec(_gone()), has_objects=False, subject_names=subject_names)
        assert run.named() == [state]

    def test_a_failure_is_reported_once_and_ends_the_evaluation(self):
        run = _Window(_spec(_gone()))
        run.window.step(0, 0.0, {None: [("not", "a", "box")]}, [])
        run.window.step(1, 0.1, {None: [_box(20)]}, [])
        run.window.finish()

        assert [(s["state"], s.get("reason")) for s in run.states] == [
            ("waiting_start", None),
            ("unavailable", REASON_EVALUATOR_FAILED),
        ]
        assert run.window.active is False


class TestCounters:
    def test_they_start_at_the_backdated_start_and_stop_at_the_stop(self):
        run = _Window(_spec(_gone(), _enter("hole")))
        # The rat is missed on frame 5; the window is 4..8.
        for frame in range(12):
            there = [_seen("experimenter")] if frame < 4 else []
            detections = [] if frame == 5 else [_box(80 if frame >= 8 else 20)]
            run.window.step(frame, frame * 0.1, {None: detections}, there)
            if frame == 5:
                assert run.window.counters() == {
                    "window_processed_frames": 0,
                    "window_detected_frames": 0,
                }
            if frame == 6:
                assert run.window.counters() == {
                    "window_processed_frames": 3,
                    "window_detected_frames": 2,
                }
        assert run.window.counters() == {
            "window_processed_frames": 5,
            "window_detected_frames": 4,
        }


class TestMultiAquarium:
    ROIS = {0: [("hole", LEFT)], 1: [("hole", RIGHT)]}  # noqa: RUF012
    TANKS = {0: LEFT, 1: RIGHT}  # noqa: RUF012

    def test_each_aquarium_has_its_own_window(self):
        run = _Window(
            _spec(_enter("hole")),
            rois=self.ROIS,
            aquarium_polygons=self.TANKS,
        )
        outside = _box(25, 200)
        run.window.step(0, 0.0, {0: [outside], 1: [outside]}, [])
        run.window.step(1, 0.1, {0: [outside], 1: [_box(75)]}, [])

        assert [(s["aquarium_id"], s["state"]) for s in run.states] == [
            (0, "waiting_start"),
            (1, "waiting_start"),
            (1, "in_analysis"),
        ]

    def test_a_missing_roi_disables_only_its_aquarium(self):
        run = _Window(
            _spec(_enter("hole")),
            rois={0: [("other", LEFT)], 1: [("hole", RIGHT)]},
            aquarium_polygons=self.TANKS,
        )
        assert [(s["aquarium_id"], s["state"]) for s in run.states] == [
            (0, "unavailable"),
            (1, "waiting_start"),
        ]
        assert run.window.active is True

    def test_context_objects_are_shared_out_like_the_sidecars(self):
        """Seen by aquarium 0's crop but standing in aquarium 1: it is 1's."""
        run = _Window(_spec(_gone(frames=1)), rois=self.ROIS, aquarium_polygons=self.TANKS)
        run.window.step(0, 0.0, {0: [], 1: []}, [_seen("experimenter", x=75, aquarium_id=0)])

        assert [(s["aquarium_id"], s["state"]) for s in run.states[2:]] == [(0, "in_analysis")]

    def test_the_counters_stay_open_while_an_aquarium_still_waits(self):
        run = _Window(
            _spec(_enter("hole"), {"kind": "roi_edge", "roi": "hole", "edge": "exit"}),
            rois=self.ROIS,
            aquarium_polygons=self.TANKS,
        )
        away = _box(25, 200)
        for frame, left in enumerate([away, _box(25), away, away, away]):
            run.window.step(frame, frame * 0.1, {0: [left], 1: [away]}, [])

        assert run.named()[-1] == "finished"  # aquarium 0, at frame 2
        assert run.window.counters()["window_processed_frames"] == 4  # frames 1..4


def test_seg_overlap_falls_back_to_the_rule_the_analysis_uses():
    """Without masks the analysis reads ``bbox_intersects``, not ``centroid_in``."""
    settings = load_pristine_settings()
    settings.roi_inclusion_rule = "seg_overlap"
    run = _Window(_spec(_enter("hole")), settings=settings)
    run.window.step(0, 0.0, {None: [_box(20)]}, [])
    # Centroid at 47, outside; 2 of the box's 10 px overlap the ROI.
    run.window.step(1, 0.1, {None: [_box(47)]}, [])

    assert run.named() == ["waiting_start", "in_analysis"]


class TestRequests:
    RAW = _spec(_gone()).model_dump(mode="json", by_alias=True)

    def test_the_entry_of_the_project_decides_not_the_task(self):
        entries = {
            "own.mp4": {"path": "own.mp4", "analysis_window": self.RAW},
            "off.mp4": {"path": "off.mp4", "analysis_window": None},
            "bad.mp4": {"path": "bad.mp4", "analysis_window": {"start": 7}},
        }
        project = {
            "analysis_window": _spec(None, _enter("hole")).model_dump(mode="json", by_alias=True),
            "model_overrides": {"class_roles": {"rat": "subject", "arena": "arena"}},
        }
        videos = [{"path": p} for p in ("own.mp4", "off.mp4", "bad.mp4", "new.mp4")]

        own, off, bad, new = preview_window_requests(project, videos, entries.get)

        assert own == PreviewWindowRequest(_spec(_gone()), ("rat",))
        assert off is None
        assert bad == PreviewWindowRequest(None)
        assert new is not None and new.spec == _spec(None, _enter("hole"))

    def test_a_request_crosses_the_process_boundary(self):
        request = PreviewWindowRequest(_spec(_gone()), ("rat",))
        assert pickle.loads(pickle.dumps(request)) == request  # nosec B301

    def test_no_window_anywhere_is_none_for_every_video(self):
        assert preview_window_requests({}, [{"path": "a.mp4"}, {}], lambda _p: None) == [None, None]
