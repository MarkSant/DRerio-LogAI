"""``analysis/protocols/barnes/metrics.py`` — scripted Barnes trials end to end (#633).

Every trial starts with the rat in the start box at the table centre for 1 s; the
window START is at t = 1 s, so ``t_start_s == 1.0`` and every visit time below is
relative to it. Travel between points takes 1 s at 10 fps, so the rat reaches its
n-th hole at roughly ``1.6 * n - 0.6`` s after START.
"""

from __future__ import annotations

import json
import math
from typing import Any

import pandas as pd
import pytest
from shapely.geometry import Point
from tests.analysis.protocols.barnes.barnes_builders import (
    V1_SPEC,
    V2_SPEC,
    BarnesTable,
    FakeRoiAnalyzer,
    RatScript,
    make_context,
    window,
)

from zebtrack.analysis.analysis_window_service import WindowResolution
from zebtrack.analysis.protocols.barnes.contract import METRICS_KEYS, METRICS_VERSION, VISIT_FIELDS
from zebtrack.analysis.protocols.barnes.metrics import compute_barnes_metrics
from zebtrack.analysis.protocols.registry import compute_protocol_metrics
from zebtrack.analysis.roi import ROI

TABLE = BarnesTable(n_holes=20)


def rat(*offsets: int, dwell_s: float = 0.6) -> RatScript:
    script = RatScript(TABLE.center).stay(1.0)
    for offset in offsets:
        script.poke(TABLE.hole_xy(offset), travel_s=1.0, dwell_s=dwell_s)
    return script


def entry_at(script: RatScript, t: float | None = None) -> WindowResolution:
    return window(1.0, script.t if t is None else t, reason="burrow_entry", spec=V2_SPEC)


def run(script: RatScript | pd.DataFrame, rois=None, **kwargs) -> tuple[dict[str, Any], list]:
    warnings: list[str] = []
    trajectory = script if isinstance(script, pd.DataFrame) else script.frame()
    kwargs.setdefault("table", TABLE)
    context = make_context(
        trajectory, TABLE.rois() if rois is None else rois, warnings=warnings, **kwargs
    )
    return compute_barnes_metrics(context), warnings


def span_cut_warning(stop_s: float, end_s: float) -> str:
    return (
        f"The analysis window stopped {stop_s:.2f} s after the start, before the end of the "
        f"Barnes trial ({end_s:.2f} s: the burrow entry or the ceiling). The trial span, the "
        "trial path and the quadrant times end at the window's stop, so target + outside "
        "quadrant time is not the lab's measure."
    )


def offsets(result: dict[str, Any]) -> list[int]:
    return [visit["offset"] for visit in result["visit_sequence"]]


def zeros(**counts: int) -> dict[int, int]:
    histogram = dict.fromkeys(range(11), 0)
    histogram.update({int(k[1:]): v for k, v in counts.items()})
    return histogram


# --- full trials, one per strategy ------------------------------------------


def test_direct_trial_with_an_entry_reads_like_the_protocol():
    script = rat(0, dwell_s=2.0)

    result, warnings = run(script, window=entry_at(script, 3.5), quadrant_s=1.25)

    assert tuple(result) == METRICS_KEYS
    assert result == {
        "status": "ok",
        "protocol": "barnes",
        "version": METRICS_VERSION,
        "reason": None,
        "trial_type": "training",
        "n_holes": 20,
        "t_start_s": 1.0,
        "start_source": "window",
        "encounter_latency_s": pytest.approx(1.0),
        "encounter_censored": False,
        "encounter_source": "visit",
        "entry_latency_s": pytest.approx(2.5),
        "entry_censored": False,
        "entry_source": "window",
        "trial_span_s": pytest.approx(2.5),
        "primary_errors": 0,
        "total_errors": 0,
        "perseverative_errors": 0,
        "primary_path_length_cm": pytest.approx(150.0),
        "entry_path_length_cm": pytest.approx(150.0),
        "trial_path_length_cm": pytest.approx(150.0),
        "target_quadrant_time_s": 1.25,
        "target_quadrant_time_pct": pytest.approx(50.0),
        "outside_quadrant_time_s": pytest.approx(1.25),
        "trial_span_undetected_s": 0.0,
        "visits_by_distance": zeros(d0=1),
        "visit_sequence": [
            {
                "order": 1,
                "roi": "toca",
                "offset": 0,
                "distance": 0,
                "t_enter_s": pytest.approx(1.0),
                "t_exit_s": None,
                "dwell_s": None,
                "is_target": True,
                "is_perseverative": False,
                "before_encounter": False,
            }
        ],
        "strategy": "direct",
        "strategy_source": "auto",
        "strategy_auto": "direct",
        "strategy_features": {
            "errors_before_target": 0,
            "center_crossings": 0,
            "adjacent_transition_fraction": None,
            "n_transitions": 0,
        },
        # Scored in training too since metrics v2: straight to the target.
        "first_hole_offset": 0,
        "first_hole_score": 1,
        "first_error_latency_s": None,
        "attempts_to_target": 1,
        "visit_rule": "bbox_cover",
        "head_point_fallback_fraction": None,
    }
    assert tuple(result["visit_sequence"][0]) == VISIT_FIELDS
    assert warnings == []


def test_two_errors_without_crossing_the_centre_is_direct():
    """The boundary of "direct" (TASK-089): at most 3 holes counting the target."""
    script = rat(2, 1, 0)

    result, _warnings = run(script, window=entry_at(script))

    assert offsets(result) == [2, 1, 0]
    assert result["primary_errors"] == 2
    assert result["strategy_features"]["center_crossings"] == 0
    assert result["strategy"] == result["strategy_auto"] == "direct"


def test_three_errors_without_crossing_the_centre_is_no_longer_direct():
    """4 holes counting the target: serial since metrics v2 (direct in 8.1)."""
    script = rat(3, 2, 1, 0)

    result, _warnings = run(script, window=entry_at(script))

    assert offsets(result) == [3, 2, 1, 0]
    assert result["primary_errors"] == 3
    assert result["strategy_features"]["center_crossings"] == 0
    assert result["strategy"] == "serial"
    # The project may still declare the 8.1 rule: the parameter decides, not the code.
    legacy, _more = run(script, window=entry_at(script), params={"strategy_direct_max_errors": 3})
    assert legacy["strategy"] == "direct"
    assert result["visits_by_distance"] == zeros(d0=1, d1=1, d2=1, d3=1)
    first = result["visit_sequence"][0]
    assert first["roi"] == "buraco_+03"
    assert first["t_enter_s"] == pytest.approx(1.0)
    assert first["t_exit_s"] == pytest.approx(1.9)
    assert first["dwell_s"] == pytest.approx(0.9)
    assert [v["before_encounter"] for v in result["visit_sequence"]] == [True] * 3 + [False]


def test_serial_trial_travels_the_rim_hole_by_hole():
    script = rat(5, 4, 3, 2, 1, 0)

    result, _warnings = run(script, window=entry_at(script))

    assert offsets(result) == [5, 4, 3, 2, 1, 0]
    assert result["primary_errors"] == 5
    assert result["total_errors"] == 5
    assert result["strategy_features"] == {
        "errors_before_target": 5,
        "center_crossings": 0,
        "adjacent_transition_fraction": 1.0,
        "n_transitions": 5,
    }
    assert result["strategy"] == result["strategy_auto"] == "serial"
    # Centre -> +5, four rim chords, then part of the last chord: the visit to the
    # target opens before the rat is centred on it (cover >= 0.3).
    chord = 2 * 150.0 * math.sin(math.pi / 20)
    assert 150.0 + 4 * chord < result["primary_path_length_cm"] < 150.0 + 5 * chord


def test_random_trial_crosses_the_centre_repeatedly():
    script = RatScript(TABLE.center).stay(1.0)
    script.poke(TABLE.hole_xy(5)).move(TABLE.center, 1.0)
    script.poke(TABLE.hole_xy(-6)).move(TABLE.center, 1.0)
    script.poke(TABLE.hole_xy(4)).poke(TABLE.hole_xy(0))

    result, _warnings = run(script, window=entry_at(script))

    assert offsets(result) == [5, -6, 4, 0]
    assert result["strategy_features"] == {
        "errors_before_target": 3,
        "center_crossings": 2,
        "adjacent_transition_fraction": 0.0,
        "n_transitions": 3,
    }
    assert result["strategy"] == "random"


def test_center_crossings_after_the_encounter_do_not_count():
    script = rat(1, 0).move(TABLE.center, 1.0).poke(TABLE.hole_xy(-1))

    result, _warnings = run(script, window=window(1.0, script.t, reason="delay", spec=V2_SPEC))

    assert offsets(result) == [1, 0, -1]
    assert result["strategy_features"]["center_crossings"] == 0
    # The search ends at the target: +1 -> toca is the only transition.
    assert result["strategy_features"]["n_transitions"] == 1
    assert result["strategy"] == "direct"
    assert result["primary_errors"] == 1
    assert result["total_errors"] == 2


def test_manual_strategy_correction_wins_and_is_marked():
    script = rat(0)

    result, _warnings = run(script, window=entry_at(script), inputs={"strategy_override": "random"})

    assert result["strategy"] == "random"
    assert result["strategy_source"] == "manual"
    assert result["strategy_auto"] == "direct"


# --- errors -------------------------------------------------------------------


def test_perseverative_errors_are_repeat_visits_to_a_decoy():
    script = rat(3, 2, 3, 0, 4, 5, 4)

    result, _warnings = run(script, window=window(1.0, script.t, reason="delay", spec=V2_SPEC))

    assert offsets(result) == [3, 2, 3, 0, 4, 5, 4]
    assert result["primary_errors"] == 3
    assert result["total_errors"] == 6
    assert result["perseverative_errors"] == 2
    assert [v["is_perseverative"] for v in result["visit_sequence"]] == [
        False,
        False,
        True,
        False,
        False,
        False,
        True,
    ]
    assert [v["order"] for v in result["visit_sequence"]] == [1, 2, 3, 4, 5, 6, 7]


def test_target_revisits_are_never_errors():
    result, _warnings = run(rat(0, 1, 0), window=window(1.0, 20.0, reason="delay", spec=V2_SPEC))

    assert offsets(result) == [0, 1, 0]
    assert [v["is_perseverative"] for v in result["visit_sequence"]] == [False] * 3
    assert result["visits_by_distance"] == zeros(d0=2, d1=1)


# --- censoring and timing ------------------------------------------------------


def test_censored_trial_without_target_nor_entry():
    script = rat(4, 5, 6)

    result, warnings = run(script, window=window(1.0, script.t, reason="delay", spec=V2_SPEC))

    assert result["encounter_latency_s"] == 240.0
    assert result["encounter_censored"] is True
    assert result["entry_latency_s"] == 240.0
    assert result["entry_censored"] is True
    assert result["entry_source"] == "censored"
    assert result["primary_errors"] == result["total_errors"] == 3
    assert result["primary_path_length_cm"] is None
    assert result["entry_path_length_cm"] is None
    assert all(v["before_encounter"] for v in result["visit_sequence"])
    assert result["strategy"] == "serial"
    assert warnings == []


def test_the_trial_ends_at_max_trial_s():
    script = rat(4, 5, 0)

    result, _warnings = run(
        script,
        window=window(1.0, script.t, reason="delay", spec=V2_SPEC),
        params={"max_trial_s": 3.0},
    )

    assert offsets(result) == [4, 5]
    assert result["encounter_latency_s"] == 3.0
    assert result["entry_latency_s"] == 3.0
    assert result["encounter_censored"] is True


def test_an_entry_after_the_ceiling_is_censored():
    script = rat(4, 5, 0)

    result, _warnings = run(script, window=entry_at(script), params={"max_trial_s": 3.0})

    assert script.t - 1.0 > 3.0
    assert result["entry_latency_s"] == 3.0
    assert result["entry_censored"] is True
    assert result["entry_source"] == "censored"
    assert result["entry_path_length_cm"] is None
    assert offsets(result) == [4, 5]
    assert result["total_errors"] == 2


def test_an_entry_exactly_at_the_ceiling_is_measured():
    script = rat(0, dwell_s=4.0)

    result, _warnings = run(script, window=entry_at(script, 4.0), params={"max_trial_s": 3.0})

    assert result["entry_latency_s"] == pytest.approx(3.0)
    assert result["entry_censored"] is False
    assert result["entry_source"] == "window"
    assert result["entry_path_length_cm"] == pytest.approx(150.0)


def test_a_visit_open_at_start_starts_at_start():
    script = RatScript(TABLE.hole_xy(2)).stay(1.5).move(TABLE.center, 1.0).poke(TABLE.hole_xy(0))

    result, _warnings = run(script, window=entry_at(script))

    first = result["visit_sequence"][0]
    assert first["roi"] == "buraco_+02"
    assert first["t_enter_s"] == 0.0
    assert result["primary_errors"] == 1


OPEN_AT_START_WARNING = (
    "The rat was already in {roi} at the trial start (the visit began before START), so "
    "the latency of that visit was not measured."
)


def test_a_first_hole_open_at_start_keeps_its_hole_but_not_its_latency():
    """The visit began before START: hole and score count, a latency of 0 would lie."""
    script = RatScript(TABLE.hole_xy(2)).stay(1.5).move(TABLE.center, 1.0).poke(TABLE.hole_xy(0))

    result, warnings = run(script, window=entry_at(script))

    assert (result["first_hole_offset"], result["first_hole_score"]) == (2, 3)
    assert result["first_error_latency_s"] is None
    assert result["attempts_to_target"] == 2
    assert OPEN_AT_START_WARNING.format(roi="buraco_+02") in warnings


def test_a_first_hole_that_starts_at_start_has_its_latency():
    script = rat(2, 0)

    result, warnings = run(script, window=entry_at(script))

    assert result["first_error_latency_s"] == pytest.approx(1.0)
    assert not [w for w in warnings if "already in" in w]


def test_a_target_open_at_start_is_found_but_its_latency_is_not_measured():
    script = RatScript(TABLE.hole_xy(0)).stay(1.5).move(TABLE.center, 1.0).stay(0.5)

    result, warnings = run(script, window=window(1.0, script.t, reason="end_of_stream"))

    assert result["encounter_source"] == "visit"
    assert result["encounter_censored"] is False
    assert result["encounter_latency_s"] is None
    assert result["primary_path_length_cm"] is None
    assert (result["first_hole_offset"], result["first_hole_score"]) == (0, 1)
    assert result["primary_errors"] == 0
    assert OPEN_AT_START_WARNING.format(roi="toca") in warnings


def test_a_visit_that_closed_before_start_is_not_open_at_start():
    script = RatScript(TABLE.hole_xy(2)).stay(0.5).move(TABLE.center, 1.0).poke(TABLE.hole_xy(3))

    result, warnings = run(script, window=window(2.0, script.t, reason="end_of_stream"))

    assert result["first_hole_offset"] == 3
    assert result["first_error_latency_s"] is not None
    assert not [w for w in warnings if "already in" in w]


def test_without_a_window_the_trial_starts_at_the_first_detection():
    script = RatScript(TABLE.center).move(TABLE.hole_xy(0), 1.0).stay(0.5)

    result, warnings = run(script, window=None)

    assert result["t_start_s"] == 0.0
    assert result["start_source"] == "recording"
    assert result["encounter_latency_s"] == pytest.approx(1.0)
    assert result["entry_latency_s"] is None
    assert result["entry_censored"] is None
    assert result["entry_source"] == "unavailable"
    assert len(warnings) == 2
    assert "START" in warnings[0]
    assert "burrow_entry" in warnings[1]


def test_a_v1_window_cannot_detect_the_entry():
    script = rat(0)

    result, warnings = run(script, window=window(1.0, 2.0, reason="roi_edge", spec=V1_SPEC))

    assert result["entry_source"] == "unavailable"
    assert result["entry_latency_s"] is None
    assert warnings == [
        "The analysis window of this Barnes trial cannot detect the burrow entry (it has "
        "no burrow_entry stop); the entry latency was not measured.",
        span_cut_warning(1.0, 1.6),
    ]


# --- probe ---------------------------------------------------------------------


def test_probe_trial_scores_the_first_hole():
    # -5 -> 0 cuts across the table: no other hole on the way.
    script = rat(3, -5, 0)

    result, _warnings = run(
        script, window=window(1.0, script.t, reason="delay"), inputs={"trial_type": "probe"}
    )

    assert offsets(result) == [3, -5, 0]
    assert result["trial_type"] == "probe"
    assert result["entry_latency_s"] is None
    assert result["entry_censored"] is None
    assert result["entry_source"] == "not_applicable"
    assert result["first_hole_offset"] == 3
    assert result["first_hole_score"] == 4
    assert result["first_error_latency_s"] == pytest.approx(1.0)
    assert result["attempts_to_target"] == 3


def test_probe_that_goes_straight_to_the_target():
    result, _warnings = run(
        rat(0), window=window(1.0, 5.0, reason="delay"), params={"default_trial_type": "probe"}
    )

    assert result["trial_type"] == "probe"
    assert result["first_hole_offset"] == 0
    assert result["first_hole_score"] == 1
    assert result["first_error_latency_s"] is None
    assert result["attempts_to_target"] == 1


def test_probe_score_is_capped_and_the_target_may_never_be_found():
    script = rat(10, 9)
    probe_window = window(1.0, script.t, reason="delay")

    default_cap, _ = run(script, window=probe_window, inputs={"trial_type": "probe"})
    small_cap, _ = run(
        script, window=probe_window, inputs={"trial_type": "probe"}, params={"probe_score_cap": 5}
    )

    assert default_cap["visit_sequence"][0]["roi"] == "buraco_oposto"
    assert default_cap["first_hole_offset"] == 10
    assert default_cap["first_hole_score"] == 10
    assert default_cap["attempts_to_target"] is None
    assert small_cap["first_hole_score"] == 5


def test_probe_without_any_visit_has_no_probe_metric():
    script = RatScript(TABLE.center).stay(3.0)

    result, _warnings = run(
        script, window=window(1.0, 3.0, reason="delay"), inputs={"trial_type": "probe"}
    )

    assert result["visit_sequence"] == []
    assert result["first_hole_offset"] is None
    assert result["first_hole_score"] is None
    assert result["first_error_latency_s"] is None
    assert result["attempts_to_target"] is None
    assert result["strategy"] is None
    assert result["strategy_source"] is None
    assert result["strategy_auto"] is None


def test_the_video_trial_type_overrides_the_project_default():
    result, _warnings = run(
        rat(0),
        window=entry_at(rat(0)),
        inputs={"trial_type": "training"},
        params={"default_trial_type": "probe"},
    )

    assert result["trial_type"] == "training"
    assert result["first_hole_offset"] == 0


def test_a_training_trial_scores_its_first_hole_like_the_lab_sheet():
    """The lab fills "Score Erro (1-10)" in training: v2 scores every trial."""
    script = rat(3, -5, 0)

    result, _warnings = run(script, window=entry_at(script))

    assert result["trial_type"] == "training"
    assert result["first_hole_offset"] == 3
    assert result["first_hole_score"] == 4
    assert result["first_error_latency_s"] == pytest.approx(1.0)
    assert result["attempts_to_target"] == 3


# --- quadrant ------------------------------------------------------------------


def test_the_quadrant_is_measured_over_the_trial_not_the_window():
    script = rat(4, 5, 0)
    context = make_context(
        script.frame(),
        TABLE.rois(),
        table=TABLE,
        window=window(1.0, script.t, reason="delay", spec=V2_SPEC),
        params={"max_trial_s": 3.0},
        quadrant_s=1.5,
    )

    result = compute_barnes_metrics(context)

    analyser = context.roi_analyzer
    assert isinstance(analyser, FakeRoiAnalyzer)
    assert analyser.spans == [(1.0, 4.0)]
    assert result["target_quadrant_time_s"] == 1.5
    assert result["target_quadrant_time_pct"] == pytest.approx(50.0)


def test_quadrant_share_of_a_recording_longer_than_the_trial_stays_a_share():
    """Real ROI analyser, no window, 300 s in the quadrant: 240 s, 100 %."""
    from zebtrack.analysis.analysis_service import AnalysisService
    from zebtrack.settings import load_settings

    in_quadrant = TABLE.ring_xy(0, radius=100.0)
    script = RatScript(in_quadrant).stay(300.0)

    report, *_rest = AnalysisService(settings_obj=load_settings()).run_full_analysis(
        trajectory_df=script.frame(),
        pixelcm_x=1.0,
        pixelcm_y=1.0,
        video_height_px=428,
        arena_polygon_px=TABLE.arena(),
        rois=TABLE.rois(),
        fps=10.0,
        freezing_vel_threshold=1.0,
        freezing_min_duration=1.0,
        behavioral_config={"protocol": "barnes", "protocol_params": {"barnes": {"n_holes": 20}}},
    )

    metrics = report["protocol_metrics"]
    whole = report["analise_roi"]["tempo_gasto_por_roi"]["quadrante_alvo"]["seconds"]
    assert whole == pytest.approx(300.0, abs=0.2)
    assert metrics["start_source"] == "recording"
    assert metrics["target_quadrant_time_s"] == pytest.approx(240.0, abs=0.2)
    assert 99.0 <= metrics["target_quadrant_time_pct"] <= 100.0


def test_without_the_quadrant_roi_the_quadrant_metrics_are_none():
    script = rat(0)

    no_roi, warnings = run(script, TABLE.rois(quadrant=False), window=entry_at(script))
    no_time, more = run(script, window=entry_at(script), quadrant_s=None)

    for result in (no_roi, no_time):
        assert result["status"] == "ok"
        assert result["target_quadrant_time_s"] is None
        assert result["target_quadrant_time_pct"] is None
    assert warnings == more
    assert warnings == [
        "The Barnes ROI quadrante_alvo is missing; the time in the target quadrant was "
        "not computed."
    ]


# --- refusals --------------------------------------------------------------------


def _unavailable(reason: str) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "protocol": "barnes",
        "version": METRICS_VERSION,
        "reason": reason,
    }


def test_no_rois_is_refused():
    result, warnings = run(rat(0), rois=[], window=entry_at(rat(0)))

    assert result == _unavailable("no_rois")
    assert warnings == ["This video has no ROIs; the Barnes metrics need the hole ROIs."]


def test_duplicate_barnes_names_are_warned():
    from zebtrack.analysis.roi import ROI

    stray = ROI("toca", TABLE.rois()[1].geometry.buffer(0.0), "px")

    result, warnings = run(rat(0), [*TABLE.rois(), stray], window=entry_at(rat(0)))

    assert result["status"] == "ok"
    assert warnings == [
        "Several ROIs share the Barnes name(s) toca; the Barnes metrics use the first ROI "
        "of each name."
    ]


def test_visits_the_slowdown_filter_cannot_judge_are_warned():
    script = rat(3, 0)

    result, warnings = run(
        script,
        window=entry_at(script),
        params={"visit_max_speed_cm_s": 20.0},
        gap_threshold_s=0.05,
    )

    assert result["visit_sequence"] == []
    assert warnings == [
        "2 possible hole visit(s) were left out of the Barnes metrics: the slowdown filter "
        "(visit_max_speed_cm_s) could not measure the speed around them (tracking gaps).",
        # The poke was dropped, the entry was measured: the entry is the encounter.
        ENTRY_WARNING,
        # ... and no visit was left at all: not a perfect run, not measured.
        NO_VISIT_WARNING,
    ]


def test_missing_holes_are_named():
    result, warnings = run(rat(0), TABLE.rois(omit=("toca", "buraco_-03")))

    assert result == _unavailable("layout_unresolved")
    assert warnings == [
        "The Barnes metrics were not computed: hole ROIs missing or empty: toca, buraco_-03."
    ]


def test_a_degenerate_ring_is_refused():
    from shapely.geometry import Point

    from zebtrack.analysis.roi import ROI

    rois = [ROI(r.name, Point(5.0, 5.0).buffer(3.0), "px") for r in TABLE.rois(quadrant=False)]

    result, warnings = run(rat(0), rois)

    assert result == _unavailable("layout_unresolved")
    assert warnings == ["The Barnes metrics were not computed: the hole ROIs do not form a ring."]


def test_two_animals_are_refused():
    first = rat(0).frame()
    second = rat(3).frame().assign(track_id=2.0)

    result, warnings = run(pd.concat([first, second], ignore_index=True))

    assert result == _unavailable("multi_animal")
    assert warnings == ["The Barnes metrics need one animal per video; this trajectory has 2."]


def test_untracked_rows_are_one_unidentified_subject():
    result, _warnings = run(rat(0).frame().assign(track_id=float("nan")), window=entry_at(rat(0)))

    assert result["status"] == "ok"


@pytest.mark.parametrize(
    "case",
    ["empty_trajectory", "empty_window", "start_after_the_data", "start_equals_stop"],
)
def test_nothing_to_measure(case):
    script = rat(0)
    trajectory: pd.DataFrame = script.frame()
    resolved: WindowResolution | None = entry_at(script)
    if case == "empty_trajectory":
        trajectory = trajectory.iloc[0:0]
    elif case == "empty_window":
        resolved = WindowResolution(
            status="start_not_met", spec_hash="sha256:" + "c" * 64, on_start_not_met="empty"
        )
    elif case == "start_after_the_data":
        resolved = window(50.0, 60.0)
    else:
        resolved = window(2.0, 2.0)

    result, warnings = run(trajectory, window=resolved)

    assert result == _unavailable("no_trajectory")
    assert warnings == [
        "The Barnes trial has no detection to measure; the Barnes metrics were not computed."
    ]


def test_the_trial_with_a_single_detection_is_measured():
    script = RatScript(TABLE.center)

    result, _warnings = run(script, window=window(0.0, 0.0001, reason="delay"))

    assert result["status"] == "ok"
    assert result["visit_sequence"] == []


def test_bad_params_and_inputs_warn_and_fall_back():
    result, warnings = run(
        rat(0),
        window=entry_at(rat(0)),
        params={"n_holes": "many"},
        inputs={"trial_type": "exam", "strategy_override": "zigzag"},
    )

    assert result["status"] == "ok"
    # The bad n_holes falls back to the default (18); the 20-hole names win.
    assert result["n_holes"] == 20
    assert result["trial_type"] == "training"
    assert result["strategy_source"] == "auto"
    assert len(warnings) == 4
    assert "n_holes" in warnings[0]
    assert "trial_type" in warnings[1]
    assert "strategy_override" in warnings[2]
    assert "20 holes" in warnings[3]


# --- hole count: the lab's 18-hole table and mismatches --------------------------

TABLE_18 = BarnesTable(n_holes=18)


def rat_18(*offsets: int) -> RatScript:
    script = RatScript(TABLE_18.center).stay(1.0)
    for offset in offsets:
        script.poke(TABLE_18.hole_xy(offset), travel_s=1.0, dwell_s=0.6)
    return script


def run_18(script: RatScript, **kwargs) -> tuple[dict[str, Any], list]:
    kwargs.setdefault("table", TABLE_18)
    return run(script, TABLE_18.rois(), **kwargs)


def test_eighteen_hole_probe_opposite_scores_ten():
    script = rat_18(9)

    result, warnings = run_18(
        script, window=window(1.0, script.t, reason="delay"), inputs={"trial_type": "probe"}
    )

    assert result["n_holes"] == 18
    assert result["visit_sequence"][0]["roi"] == "buraco_oposto"
    assert result["first_hole_offset"] == 9
    assert result["first_hole_score"] == 10
    assert list(result["visits_by_distance"]) == list(range(10))
    assert result["visits_by_distance"][9] == 1
    assert warnings == []


def test_eighteen_hole_serial_search_wraps_past_the_opposite_hole():
    script = rat_18(7, 8, 9, -8, -7)

    result, _warnings = run_18(script, window=window(1.0, script.t, reason="delay", spec=V2_SPEC))

    assert offsets(result) == [7, 8, 9, -8, -7]
    # 9 -> -8 is one hole on an 18-hole table (it would be 17 the long way round).
    assert result["strategy_features"]["adjacent_transition_fraction"] == 1.0
    assert result["strategy_features"]["n_transitions"] == 4
    assert result["strategy"] == "serial"
    assert result["visits_by_distance"] == {
        0: 0,
        1: 0,
        2: 0,
        3: 0,
        4: 0,
        5: 0,
        6: 0,
        7: 2,
        8: 2,
        9: 1,
    }


def test_twenty_hole_names_in_an_eighteen_hole_project_use_twenty():
    script = rat(10, 0)

    result, warnings = run(
        script,
        window=window(1.0, script.t, reason="delay", spec=V2_SPEC),
        params={"n_holes": 18},
    )

    assert result["n_holes"] == 20
    assert offsets(result) == [10, 0]
    assert list(result["visits_by_distance"]) == list(range(11))
    assert result["visits_by_distance"][10] == 1
    assert warnings == [
        "The Barnes ROIs of this video describe a table of 20 holes, but the project "
        "declares 18; the Barnes metrics use 20 holes."
    ]


def test_eighteen_hole_names_in_a_twenty_hole_project_use_eighteen():
    script = rat_18(9, 0)

    result, warnings = run_18(
        script,
        window=window(1.0, script.t, reason="delay", spec=V2_SPEC),
        params={"n_holes": 20},
        inputs={"trial_type": "probe"},
    )

    assert result["n_holes"] == 18
    assert result["first_hole_score"] == 10
    assert list(result["visits_by_distance"]) == list(range(10))
    assert warnings == [
        "The Barnes ROIs of this video describe a table of 18 holes, but the project "
        "declares 20; the Barnes metrics use 18 holes."
    ]


def test_without_any_decoy_name_there_is_no_table():
    rois = [roi for roi in TABLE.rois() if roi.name in ("toca", "quadrante_alvo")]

    result, warnings = run(rat(0), rois, window=entry_at(rat(0)))

    assert result == _unavailable("layout_unresolved")
    assert warnings == [
        "The Barnes metrics were not computed: no decoy hole ROI (buraco_+01, buraco_-01, "
        "...) was found."
    ]


# --- encounter and entry (B11) ------------------------------------------------------

ENTRY_WARNING = (
    "No nose poke in the escape hole was detected before the burrow entry; the encounter "
    "is the entry (the rat cannot enter without finding the hole)."
)
NO_VISIT_WARNING = (
    "No hole visit was detected in this Barnes trial, only the burrow entry: the first "
    "hole, its score, the first-error latency, the attempts to the target and the automatic "
    "search strategy were not measured. Check the hole ROIs of this video."
)


def test_an_entry_without_a_detected_poke_is_the_encounter():
    """B11: the window closed on the entry, the poke went undetected, and the
    encounter came out censored at the ceiling while the entry was 3.2 s."""
    script = rat(4, 5)

    result, warnings = run(script, window=entry_at(script), quadrant_s=1.0)

    assert offsets(result) == [4, 5]
    assert result["entry_latency_s"] == pytest.approx(3.2)
    assert result["encounter_latency_s"] == pytest.approx(3.2)
    assert result["encounter_censored"] is False
    assert result["encounter_source"] == "entry"
    assert result["primary_errors"] == result["total_errors"] == 2
    assert result["primary_path_length_cm"] == result["entry_path_length_cm"]
    assert [v["before_encounter"] for v in result["visit_sequence"]] == [True, True]
    # The entry is the first target hole: 4, 5, then the target.
    assert result["first_hole_offset"] == 4
    assert result["first_hole_score"] == 5
    assert result["first_error_latency_s"] == pytest.approx(1.0)
    assert result["attempts_to_target"] == 3
    assert result["strategy_features"] == {
        "errors_before_target": 2,
        "center_crossings": 0,
        "adjacent_transition_fraction": 0.5,
        "n_transitions": 2,
    }
    assert result["strategy"] == "direct"
    # Never in the visit list: it was not detected as a visit.
    assert result["visits_by_distance"][0] == 0
    assert warnings == [ENTRY_WARNING]


def test_an_entry_with_no_detected_visit_at_all_is_not_a_perfect_run():
    """Hole ROIs or visit detection that failed must not read as score 1, direct."""
    script = RatScript(TABLE.center).stay(1.0).move(TABLE.ring_xy(0, radius=100.0), 1.0)

    result, warnings = run(script, window=entry_at(script))

    assert result["visit_sequence"] == []
    assert result["encounter_source"] == "entry"
    assert result["encounter_latency_s"] == pytest.approx(result["entry_latency_s"])
    assert result["first_hole_offset"] is None
    assert result["first_hole_score"] is None
    assert result["first_error_latency_s"] is None
    assert result["attempts_to_target"] is None
    assert result["strategy"] is None
    assert result["strategy_auto"] is None
    assert result["strategy_source"] is None
    assert warnings == [ENTRY_WARNING, NO_VISIT_WARNING]


def test_a_manual_strategy_still_applies_when_no_visit_was_detected():
    script = RatScript(TABLE.center).stay(1.0).move(TABLE.ring_xy(0, radius=100.0), 1.0)

    result, _warnings = run(script, window=entry_at(script), inputs={"strategy_override": "serial"})

    assert (result["strategy"], result["strategy_source"]) == ("serial", "manual")
    assert result["strategy_auto"] is None


def test_a_detected_decoy_before_the_entry_keeps_the_first_hole_metrics():
    script = rat(3).move(TABLE.ring_xy(0, radius=100.0), 1.0)

    result, warnings = run(script, window=entry_at(script))

    assert result["encounter_source"] == "entry"
    assert result["first_hole_offset"] == 3
    assert result["attempts_to_target"] == 2
    assert result["strategy_auto"] is not None
    assert NO_VISIT_WARNING not in warnings


def test_a_detected_poke_keeps_its_own_time_before_the_entry():
    script = rat(0, dwell_s=2.0)

    result, warnings = run(script, window=entry_at(script, 3.5))

    assert result["encounter_source"] == "visit"
    assert result["encounter_latency_s"] == pytest.approx(1.0)
    assert result["encounter_latency_s"] < result["entry_latency_s"]
    assert warnings == []


@pytest.mark.parametrize("probe", [False, True])
def test_without_a_measured_entry_the_encounter_stays_censored(probe):
    script = rat(4, 5)
    spec = V2_SPEC if not probe else None
    kwargs: dict[str, Any] = {"inputs": {"trial_type": "probe"}} if probe else {}

    result, warnings = run(
        script, window=window(1.0, script.t, reason="delay", spec=spec), **kwargs
    )

    assert result["encounter_source"] == "censored"
    assert result["encounter_censored"] is True
    assert result["encounter_latency_s"] == 240.0
    assert ENTRY_WARNING not in warnings


# --- trial span (lab sheet: "Distancia", "Tempo Quadrante (Toca/Fora)") -----------


def test_the_span_ends_at_the_entry():
    script = rat(4, 5)
    context = make_context(
        script.frame(), TABLE.rois(), table=TABLE, window=entry_at(script), quadrant_s=1.2
    )

    result = compute_barnes_metrics(context)

    analyser = context.roi_analyzer
    assert isinstance(analyser, FakeRoiAnalyzer)
    assert analyser.spans == [(1.0, pytest.approx(4.2))]
    assert result["trial_span_s"] == pytest.approx(3.2)
    assert result["trial_path_length_cm"] == pytest.approx(result["entry_path_length_cm"])
    assert result["target_quadrant_time_s"] == 1.2
    assert result["outside_quadrant_time_s"] == pytest.approx(2.0)
    assert result["target_quadrant_time_pct"] == pytest.approx(1.2 / 3.2 * 100.0)


def test_without_an_entry_the_span_runs_to_the_end_of_the_recording():
    script = rat(4, 5, 6)

    result, _warnings = run(
        script, window=window(1.0, script.t, reason="delay", spec=V2_SPEC), quadrant_s=0.8
    )

    assert result["entry_censored"] is True
    assert result["entry_path_length_cm"] is None
    assert result["trial_span_s"] == pytest.approx(script.t - 1.0)
    # Centre -> +4 (150 cm), then two rim chords +4 -> +5 -> +6 (~46.9 cm each).
    chord = 2 * 150.0 * math.sin(math.pi / 20)
    assert result["trial_path_length_cm"] == pytest.approx(150.0 + 2 * chord, abs=1e-6)
    assert result["target_quadrant_time_s"] + result["outside_quadrant_time_s"] == pytest.approx(
        result["trial_span_s"]
    )


def test_without_an_entry_the_span_stops_at_the_ceiling():
    script = rat(4, 5, 0)

    result, _warnings = run(
        script,
        window=window(1.0, script.t, reason="delay", spec=V2_SPEC),
        params={"max_trial_s": 3.0},
        quadrant_s=0.5,
    )

    assert result["trial_span_s"] == pytest.approx(3.0)
    assert result["outside_quadrant_time_s"] == pytest.approx(2.5)
    assert result["entry_path_length_cm"] is None
    assert result["trial_path_length_cm"] is not None


def test_a_window_that_stops_on_the_first_touch_cuts_the_span_and_says_so():
    """A v1 window (stops on the touch) cannot see the entry, and the report's ROI
    analyser stops at its STOP: the span ends there too, warned (ADR-011)."""
    script = rat(0).stay(5.0)

    result, warnings = run(script, window=window(1.0, 2.0, reason="roi_edge", spec=V1_SPEC))

    assert result["entry_source"] == "unavailable"
    assert result["trial_span_s"] == pytest.approx(1.0)
    assert span_cut_warning(1.0, script.t - 1.0) in warnings


def test_a_window_stop_at_the_lab_end_of_the_span_is_not_a_cut():
    script = rat(4, 5, 0)

    result, warnings = run(script, window=window(1.0, script.t, reason="end_of_stream"))

    assert result["trial_span_s"] == pytest.approx(script.t - 1.0)
    assert not [w for w in warnings if "stopped" in w and "before the end" in w]


def test_the_path_and_the_undetected_time_stop_at_the_window_stop():
    script = rat(0).stay(1.0).move(TABLE.center, 1.0).vanish(2.0).stay(1.0)

    cut, _warnings = run(
        script, window=window(1.0, 3.0, reason="roi_edge", spec=V1_SPEC), gap_threshold_s=0.5
    )
    whole, _warnings = run(script, window=window(1.0, None, spec=V1_SPEC), gap_threshold_s=0.5)

    assert cut["trial_span_s"] == pytest.approx(2.0)
    assert cut["trial_path_length_cm"] == pytest.approx(150.0)
    assert cut["trial_span_undetected_s"] == 0.0
    assert whole["trial_path_length_cm"] == pytest.approx(300.0)
    assert whole["trial_span_undetected_s"] == pytest.approx(2.1)


def test_the_undetected_time_counts_the_edges_of_the_span():
    """START inside a tracking gap and the rat gone again before the STOP: both edge
    stretches are time with no detection, not only the gaps between detections."""
    script = rat(0).stay(1.0)
    gap_start = script.t
    script.vanish(2.0).stay(1.0).vanish(1.5)

    result, _warnings = run(
        script,
        window=window(gap_start + 0.5, script.t, reason="end_of_stream"),
        gap_threshold_s=0.5,
    )

    assert result["trial_span_s"] == pytest.approx(4.0)
    # 1.6 s from START to the first detection after the gap + 1.5 s from the last
    # detection to the STOP.
    assert result["trial_span_undetected_s"] == pytest.approx(3.1)


def test_the_quadrant_never_exceeds_the_span_and_a_longer_answer_is_warned():
    script = rat(0, dwell_s=2.0)

    result, warnings = run(
        script, window=entry_at(script, 3.5), quadrant_s=10.0, cap_quadrant_to_span=False
    )

    assert warnings == [
        "The time in the target quadrant (10.00 s) came out longer than the trial span "
        "(2.50 s); it was capped at the span."
    ]

    assert result["target_quadrant_time_s"] == pytest.approx(2.5)
    assert result["target_quadrant_time_pct"] == pytest.approx(100.0)
    assert result["outside_quadrant_time_s"] == pytest.approx(0.0)


def test_without_a_calibration_the_trial_path_is_not_a_number():
    script = rat(0)

    result, _warnings = run(script, window=entry_at(script), pixelcm=0.0)

    assert result["trial_path_length_cm"] is None
    assert result["trial_span_s"] > 0


def test_a_single_detection_still_has_a_span():
    script = RatScript(TABLE.center)

    result, _warnings = run(script, window=window(0.0, 0.0001, reason="delay"))

    assert result["trial_span_s"] == pytest.approx(0.0001)
    assert result["trial_path_length_cm"] == 0.0


# --- serialisation and dispatch ---------------------------------------------------


def test_metrics_survive_a_json_round_trip():
    script = rat(3, 2, 3, 0)
    result, _warnings = run(script, window=entry_at(script))

    restored = json.loads(json.dumps(result))

    assert list(restored["visits_by_distance"]) == [str(d) for d in range(11)]
    assert restored["visits_by_distance"]["3"] == 2
    assert all(isinstance(key, int) for key in result["visits_by_distance"])
    assert restored["visit_sequence"][2]["is_perseverative"] is True
    for key in ("t_start_s", "encounter_latency_s", "entry_latency_s", "primary_path_length_cm"):
        assert type(result[key]) is float
    for key in ("primary_errors", "total_errors", "perseverative_errors", "n_holes"):
        assert type(result[key]) is int
    assert restored == json.loads(json.dumps(restored))


def test_the_registry_dispatches_barnes_to_these_metrics():
    script = rat(0)
    context = make_context(script.frame(), TABLE.rois(), table=TABLE, window=entry_at(script))

    assert compute_protocol_metrics(context)["strategy"] == "direct"


def test_full_analysis_reports_the_barnes_metrics_with_the_report_rule():
    """Through ``AnalysisService``: the real hook, ROI analyser and gap threshold."""
    from zebtrack.analysis.analysis_service import AnalysisService
    from zebtrack.settings import load_settings

    script = rat(3, 2, 1, 0, dwell_s=1.0)
    service = AnalysisService(settings_obj=load_settings())

    report, *_rest = service.run_full_analysis(
        trajectory_df=script.frame(),
        pixelcm_x=1.0,
        pixelcm_y=1.0,
        video_height_px=428,
        arena_polygon_px=TABLE.arena(),
        rois=TABLE.rois(),
        fps=10.0,
        freezing_vel_threshold=1.0,
        freezing_min_duration=1.0,
        behavioral_config={"protocol": "barnes", "protocol_params": {"barnes": {"n_holes": 20}}},
        window=entry_at(script),
        protocol_inputs={"barnes": {"strategy_override": "serial"}},
    )

    metrics = report["protocol_metrics"]
    assert metrics["status"] == "ok"
    assert offsets(metrics) == [3, 2, 1, 0]
    assert metrics["strategy"] == "serial"
    assert metrics["strategy_source"] == "manual"
    quadrant = report["analise_roi"]["tempo_gasto_por_roi"]["quadrante_alvo"]["seconds"]
    assert quadrant > 0
    assert metrics["target_quadrant_time_s"] == quadrant


def test_a_v1_window_through_the_real_roi_analyser_keeps_toca_plus_fora_equal_to_the_span():
    """Round-1 A1: the report's ROI analyser is cut at the window STOP by
    ``restrict_to_window``; the span must end there too, or every second after the
    stop lands in "outside" while the rat sits in the quadrant."""
    from zebtrack.analysis.analysis_service import AnalysisService
    from zebtrack.settings import load_settings

    # Into the quadrant (+1), then the burrow at 5 s, where the rat stays 5 s more.
    script = rat(1, dwell_s=2.0).move(TABLE.hole_xy(0), 1.0).stay(5.0)
    report, *_rest = AnalysisService(settings_obj=load_settings()).run_full_analysis(
        trajectory_df=script.frame(),
        pixelcm_x=1.0,
        pixelcm_y=1.0,
        video_height_px=428,
        arena_polygon_px=TABLE.arena(),
        rois=TABLE.rois(),
        fps=10.0,
        freezing_vel_threshold=1.0,
        freezing_min_duration=1.0,
        behavioral_config={"protocol": "barnes", "protocol_params": {"barnes": {"n_holes": 20}}},
        # Preset v1: the window stops on the first touch of the burrow.
        window=window(1.0, 5.0, reason="roi_edge", spec=V1_SPEC),
    )

    metrics = report["protocol_metrics"]
    analysed = report["analise_roi"]["tempo_gasto_por_roi"]["quadrante_alvo"]["seconds"]
    assert metrics["trial_span_s"] == pytest.approx(4.0)
    assert metrics["target_quadrant_time_s"] == pytest.approx(analysed)
    assert metrics["target_quadrant_time_s"] + metrics["outside_quadrant_time_s"] == (
        pytest.approx(metrics["trial_span_s"])
    )
    # Without the cut the 5 s the rat spent in the burrow after the stop were "outside".
    assert metrics["outside_quadrant_time_s"] < 1.5
    assert span_cut_warning(4.0, script.t - 1.0) in report["validacao"]["avisos"]


# --- the window's ceiling vs the Barnes trial ceiling (TASK-089 S6) ------------------


def _preset_spec(max_s: float, **arguments: Any) -> dict[str, Any]:
    from zebtrack.core.conditions.presets import barnes_maze_preset_v2

    return barnes_maze_preset_v2(max_s=max_s, **arguments).model_dump(mode="json", by_alias=True)


SOONER_WARNING = (
    "The analysis window stops at most 180 s after the start, but the Barnes trial ceiling "
    "of this project is 240 s; the Barnes metrics use the shorter, 180 s, for the censoring "
    "and the trial span."
)
LATER_WARNING = (
    "The analysis window stops at most 300 s after the start, but the Barnes trial ceiling "
    "of this project is 240 s; the Barnes metrics use the shorter, 240 s, for the censoring "
    "and the trial span."
)


def test_a_window_whose_ceiling_matches_max_trial_s_says_nothing():
    script = rat(4, 5, 6)

    _result, warnings = run(
        script, window=window(1.0, script.t, reason="delay", spec=_preset_spec(240.0))
    )

    assert warnings == []


def test_a_window_that_stops_sooner_than_max_trial_s_is_warned():
    script = rat(4, 5, 6)

    result, warnings = run(
        script, window=window(1.0, script.t, reason="delay", spec=_preset_spec(180.0))
    )

    assert warnings == [SOONER_WARNING]
    # The window stopped watching at 180 s: censored there, never at 240 s.
    assert (result["entry_latency_s"], result["entry_censored"]) == (180.0, True)
    assert (result["encounter_latency_s"], result["encounter_censored"]) == (180.0, True)


def test_the_effective_ceiling_bounds_the_span_of_a_long_recording():
    script = rat(4).stay(5.0)

    result, warnings = run(
        script,
        window=window(1.0, script.t, reason="end_of_stream", spec=_preset_spec(3.0)),
        params={"max_trial_s": 240.0},
    )

    assert result["trial_span_s"] == pytest.approx(3.0)
    assert result["entry_latency_s"] == 3.0
    assert warnings[0].startswith("The analysis window stops at most 3 s after the start")


def test_a_window_that_outlasts_max_trial_s_is_warned():
    script = rat(4, 5, 6)

    result, warnings = run(
        script, window=window(1.0, script.t, reason="delay", spec=_preset_spec(300.0))
    )

    assert warnings == [LATER_WARNING]
    assert result["entry_latency_s"] == 240.0


def test_the_warning_follows_a_project_ceiling():
    script = rat(4, 5, 6)

    _result, warnings = run(
        script,
        window=window(1.0, script.t, reason="delay", spec=_preset_spec(180.0)),
        params={"max_trial_s": 180.0},
    )

    assert warnings == []


@pytest.mark.parametrize(
    "stop",
    [
        {"kind": "delay", "after": "start", "seconds": 180.0},
        {"kind": "first_of", "children": [{"kind": "delay", "after": "start", "seconds": 180.0}]},
        {
            "kind": "first_of",
            "children": [
                {"kind": "delay", "after": "start", "seconds": 400.0},
                {"kind": "delay", "after": "start", "seconds": 180.0},
            ],
        },
    ],
)
def test_the_window_ceiling_is_the_earliest_delay_after_start(stop):
    script = rat(4, 5, 6)

    _result, warnings = run(
        script, window=window(1.0, script.t, reason="delay", spec={"stop": stop})
    )

    assert SOONER_WARNING in warnings


@pytest.mark.parametrize(
    "stop",
    [
        {"kind": "delay", "after": {"kind": "end_of_stream"}, "seconds": 180.0},
        {"kind": "delay", "after": "start", "seconds": True},
        {"kind": "delay", "after": "start"},
        {"kind": "all_of", "children": [{"kind": "delay", "after": "start", "seconds": 180.0}]},
        {"kind": "first_of", "children": "garbage"},
        "garbage",
    ],
)
def test_lines_that_are_not_a_ceiling_are_not_read_as_one(stop):
    script = rat(4, 5, 6)

    _result, warnings = run(
        script, window=window(1.0, script.t, reason="delay", spec={"stop": stop})
    )

    assert SOONER_WARNING not in warnings
    assert not [w for w in warnings if w.startswith("The analysis window stops")]


# --- entry at a recording cut (metrics v3, VALIDATION.md §7.7) ----------------------

#: 15 px east of the escape hole: 1.5 hole radii (10 px), the box over a fifth of
#: the disk, too little for a nose poke (``visit_min_cover`` 0.3).
BESIDE_TOCA = (TABLE.hole_xy(0)[0] + 15.0, TABLE.hole_xy(0)[1])
#: 25 px east: 2.5 hole radii, past the default ``entry_cut_max_distance`` (2.0).
NEAR_TOCA = (TABLE.hole_xy(0)[0] + 25.0, TABLE.hole_xy(0)[1])


def cut_at(xy: tuple[float, float] = BESIDE_TOCA, *, stay_s: float = 1.5) -> RatScript:
    """A poke at +1, then the rat beside ``xy`` from t = 2.7 s (1.7 s after START)."""
    return rat(1).move(xy, 0.1).stay(stay_s)


def ended(script: RatScript, *, reason: str = "end_of_stream", spec=V2_SPEC) -> WindowResolution:
    return window(1.0, script.t, reason=reason, spec=spec)


def cut_warning(end_s: float, entry_s: float, ceiling: str = "240") -> str:
    return (
        f"The recording stopped {end_s:.1f} s after the start, before the trial ceiling "
        f"({ceiling} s), with the rat still at the escape hole: the burrow entry is taken "
        f"from the rat's arrival at the hole, {entry_s:.2f} s after the start (the lab "
        "stops the recording when the rat goes in). Check this video."
    )


def test_a_recording_cut_with_the_rat_at_the_hole_is_an_entry():
    script = cut_at()

    result, warnings = run(script, window=ended(script))

    assert result["entry_source"] == "recording_cut"
    assert result["entry_censored"] is False
    # Dated at the rat's arrival beside the hole, not at the end of the recording.
    assert result["entry_latency_s"] == pytest.approx(1.7)
    # The trial ends at that entry, as it ends at a window entry.
    assert result["trial_span_s"] == pytest.approx(1.7)
    assert result["entry_path_length_cm"] == pytest.approx(result["trial_path_length_cm"])
    assert offsets(result) == [1]
    # No poke in the escape hole before it: the entry is the encounter.
    assert (result["encounter_source"], result["encounter_censored"]) == ("entry", False)
    assert result["encounter_latency_s"] == pytest.approx(1.7)
    assert cut_warning(3.2, 1.7) in warnings
    assert ENTRY_WARNING in warnings


def test_a_poke_after_the_arrival_is_past_the_entry():
    """The trial ends at the arrival: a poke of the escape hole after it is not counted."""
    script = cut_at(stay_s=0.5).move(TABLE.hole_xy(0), 0.1).stay(1.0)

    result, _warnings = run(script, window=ended(script))

    assert result["entry_source"] == "recording_cut"
    assert result["entry_latency_s"] == pytest.approx(1.7)
    assert offsets(result) == [1]
    assert result["encounter_source"] == "entry"
    assert result["encounter_latency_s"] == pytest.approx(1.7)


def test_entry_at_cut_off_keeps_the_v2_censoring():
    script = cut_at()

    result, warnings = run(script, window=ended(script), params={"entry_at_cut": False})

    assert (result["entry_source"], result["entry_censored"]) == ("censored", True)
    assert result["entry_latency_s"] == 240.0
    assert result["trial_span_s"] == pytest.approx(script.t - 1.0)
    assert not [w for w in warnings if w.startswith("The recording stopped")]


def test_a_rat_away_from_the_hole_at_the_cut_is_censored():
    script = cut_at(NEAR_TOCA)

    result, _warnings = run(script, window=ended(script))
    wider, _more = run(script, window=ended(script), params={"entry_cut_max_distance": 3.0})

    assert (result["entry_source"], result["entry_latency_s"]) == ("censored", 240.0)
    assert wider["entry_source"] == "recording_cut"
    assert wider["entry_latency_s"] == pytest.approx(1.7)


def test_an_oversized_toca_does_not_stretch_the_reach():
    """The reach is in HOLE radii (the median hole ROI), never the toca's own size."""
    script = cut_at(NEAR_TOCA)
    big_toca = ROI("toca", Point(TABLE.hole_xy(0)).buffer(60.0), coordinate_space="px")

    result, _warnings = run(
        script, TABLE.rois(omit={"toca"}, extra=[big_toca]), window=ended(script)
    )

    assert result["entry_source"] == "censored"


def test_a_recording_that_reached_the_ceiling_is_censored():
    script = cut_at()  # ends 3.2 s after START

    at_ceiling, _warnings = run(script, window=ended(script), params={"max_trial_s": 3.0})
    before, _more = run(script, window=ended(script), params={"max_trial_s": 3.3})

    assert (at_ceiling["entry_source"], at_ceiling["entry_latency_s"]) == ("censored", 3.0)
    assert before["entry_source"] == "recording_cut"
    assert before["entry_latency_s"] == pytest.approx(1.7)


def test_only_a_recording_that_ended_is_a_cut():
    script = cut_at()

    ceiling, _warnings = run(script, window=ended(script, reason="delay"))
    no_entry_rule, _more = run(script, window=ended(script, spec=V1_SPEC))

    assert ceiling["entry_source"] == "censored"
    assert no_entry_rule["entry_source"] == "unavailable"


def test_a_probe_trial_has_no_cut_entry():
    # A probe has no escape box: the rat may poke the target after reaching it, and
    # that poke is part of the trial.
    script = cut_at(stay_s=0.5).move(TABLE.hole_xy(0), 0.1).stay(1.0)

    result, _warnings = run(script, window=ended(script), inputs={"trial_type": "probe"})

    assert result["entry_source"] == "not_applicable"
    assert result["trial_span_s"] == pytest.approx(script.t - 1.0)
    assert offsets(result) == [1, 0]


def test_a_rat_gone_for_entry_absent_s_before_the_cut_is_not_a_cut():
    """Longer than ``entry_absent_s``, the rat vanished: the window's own rule decides."""
    short = cut_at(stay_s=0.5).vanish(2.0)
    long = cut_at(stay_s=0.5).vanish(3.5)

    seen_late, _warnings = run(short, window=ended(short))
    gone, _more = run(long, window=ended(long))
    patient, _again = run(long, window=ended(long), params={"entry_absent_s": 4.0})

    assert seen_late["entry_source"] == "recording_cut"
    assert seen_late["entry_latency_s"] == pytest.approx(1.7)
    assert gone["entry_source"] == "censored"
    assert patient["entry_source"] == "recording_cut"


def test_a_rat_beside_the_hole_since_the_first_detection_has_no_arrival():
    script = RatScript(BESIDE_TOCA).stay(3.0)

    result, _warnings = run(script, window=ended(script))

    assert (result["entry_source"], result["entry_censored"]) == ("censored", True)


def test_a_tracking_gap_starts_a_new_stay_at_the_hole():
    script = cut_at(stay_s=1.0).vanish(1.0).stay(0.5)

    split, _warnings = run(script, window=ended(script), gap_threshold_s=0.5)
    whole, _more = run(script, window=ended(script))

    # The rat may have left unseen during the 1.1 s gap: its arrival is after it.
    assert split["entry_latency_s"] == pytest.approx(3.8)
    assert whole["entry_latency_s"] == pytest.approx(1.7)


def test_a_poke_in_the_escape_hole_before_the_cut_stays_the_encounter():
    script = rat(0, 2).move(BESIDE_TOCA, 0.1).stay(1.5)

    result, _warnings = run(script, window=ended(script))

    # toca -> +2 passes over +1 on the rim.
    assert offsets(result) == [0, 1, 2]
    assert result["encounter_source"] == "visit"
    assert result["encounter_latency_s"] == pytest.approx(1.0)
    assert result["entry_source"] == "recording_cut"
    assert result["entry_latency_s"] == pytest.approx(script.t - 1.0 - 1.5)
