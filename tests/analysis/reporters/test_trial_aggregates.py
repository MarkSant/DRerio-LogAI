"""The aggregation levels of a trials project (TASK-089 S3, CONTRACTS §5.4).

Every expected value below is computed by hand from the frame :func:`_lab`, two
groups x three animals x three trials on one day:

``total_distance_cm`` = 10 * animal + trial (+ 100 in CBD), so the CTRL animals
average 12, 22 and 32 over their trials: CTRL x day 1 has mean 22, SD 10 and
n = 3 animals. Counting trials as animals would give n = 9 and SD 7.5.

``barnes_entry_latency_s`` (``c`` = censored at the 60 s ceiling)::

    CTRL 1: 60c 40 20   mean 40   best 20   first 60   last 20   delta -40
    CTRL 2: 50  30 10   mean 30
    CTRL 3: 60c 60c 30  mean 50
    CBD  1: 60c 60c 60c mean 60
    CBD  2: 45  35 25   mean 35
    CBD  3: 55  45 35   mean 45
"""

from __future__ import annotations

import math
from typing import Any

import pandas as pd
import pytest
from docx import Document

from zebtrack.analysis.aggregation_policy import resolve_report_aggregation
from zebtrack.analysis.reporters import trial_aggregates as ta

TRIALS_ON = {"trials_per_day": 3}

LATENCY = {
    ("CTRL", 1): (60, 40, 20),
    ("CTRL", 2): (50, 30, 10),
    ("CTRL", 3): (60, 60, 30),
    ("CBD", 1): (60, 60, 60),
    ("CBD", 2): (45, 35, 25),
    ("CBD", 3): (55, 45, 35),
}


def _lab() -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for (group, animal), latencies in LATENCY.items():
        for trial, latency in enumerate(latencies, start=1):
            rows.append(
                {
                    "group_id": group,
                    "subject": animal,
                    "day": 1,
                    "trial": trial,
                    "experiment_id": f"{group}{animal}-{trial}",
                    "total_distance_cm": 10 * animal + trial + (100 if group == "CBD" else 0),
                    "barnes_entry_latency_s": float(latency),
                    "barnes_entry_censored": latency == 60,
                    "speed_burst_threshold_cm_s": 5.0,
                    "validation_total_frames": 100,
                    "aquarium_perspective": "top_down",
                }
            )
    return pd.DataFrame(rows)


def _aggregate(df: pd.DataFrame, **choices: Any) -> ta.TrialAggregates:
    project = {**TRIALS_ON, "report_aggregation": choices} if choices else dict(TRIALS_ON)
    aggregates = ta.compute_trial_aggregates(df, resolve_report_aggregation(project))
    assert aggregates is not None
    return aggregates


def _row(frame: pd.DataFrame, **keys: Any) -> pd.Series:
    mask = pd.Series(True, index=frame.index)
    for column, value in keys.items():
        mask &= frame[column] == value
    assert int(mask.sum()) == 1, keys
    return frame[mask].iloc[0]


# --- off / empty -----------------------------------------------------------------


def test_nothing_without_trials() -> None:
    """A project without trials gets no level, no sheet, no note."""
    assert ta.compute_trial_aggregates(_lab(), resolve_report_aggregation({})) is None
    assert ta.trial_sheets(_lab(), resolve_report_aggregation(None)) == {}
    assert ta.aggregation_note_rows(None) == []


def test_nothing_for_an_empty_frame() -> None:
    assert (
        ta.compute_trial_aggregates(pd.DataFrame(), resolve_report_aggregation(TRIALS_ON)) is None
    )


def test_every_level_has_its_sheet_in_level_order() -> None:
    assert list(_aggregate(_lab()).sheets) == [
        "animal_day",
        "group_day_trial",
        "group_day",
        "learning_curve",
        "wide_by_animal",
    ]


def test_only_the_chosen_levels_come_out() -> None:
    aggregates = _aggregate(_lab(), levels={"per_animal_day": False, "wide": False})
    assert list(aggregates.sheets) == ["group_day_trial", "group_day", "learning_curve"]
    # group_day is still computed from the per-animal values it does not show.
    assert _row(aggregates.sheets["group_day"], group_id="CTRL")["n_animals"] == 3


# --- metric columns ----------------------------------------------------------------


def test_metric_columns_are_measurements_only() -> None:
    assert ta.trial_metric_columns(_lab()) == ["total_distance_cm", "barnes_entry_latency_s"]


def test_display_named_identity_and_run_columns_are_not_metrics() -> None:
    """The block report feeds an individual report's Sheet1 (display names)."""
    sheet1 = pd.DataFrame(
        {
            "Day": [1],
            "Subject": [2],
            "Trial": [1],
            "Aquarium": [1],
            "Val: Coverage (%)": [100.0],
            "Analysis Window Start (s)": [0.0],
            "Speed Burst Threshold (cm/s)": [5.0],
            "Total Distance (cm)": [12.0],
            "grupo": ["CTRL"],
            "dia": [1],
            "animal": ["2"],
        }
    )
    cols = ta.FrameColumns(group="grupo", subject="animal", day="dia", trial="Trial")
    assert ta.trial_metric_columns(sheet1, cols) == ["Total Distance (cm)"]


def test_censored_companions_in_both_naming_schemes() -> None:
    internal = ["latency_to_Meio_s", "latency_censored_Meio", "x_s", "x_s_censored"]
    assert ta.censored_companion("latency_to_Meio_s", internal) == "latency_censored_Meio"
    assert ta.censored_companion("x_s", internal) == "x_s_censored"
    barnes = ["barnes_encounter_latency_s", "barnes_encounter_censored"]
    assert ta.censored_companion("barnes_encounter_latency_s", barnes) == (
        "barnes_encounter_censored"
    )
    display = [
        "Latency to Meio (s)",
        "Latency to Meio Censored",
        "Barnes Entry Latency (s)",
        "Barnes Entry Censored",
    ]
    assert ta.censored_companion("Latency to Meio (s)", display) == "Latency to Meio Censored"
    assert ta.censored_companion("Barnes Entry Latency (s)", display) == "Barnes Entry Censored"
    assert ta.censored_companion("total_distance_cm", internal + barnes) is None


# --- per animal x day --------------------------------------------------------------


def test_animal_day_is_one_row_per_animal_with_the_mean_of_its_trials() -> None:
    sheet = _aggregate(_lab()).sheets["animal_day"]
    assert len(sheet) == 6
    first = _row(sheet, group_id="CTRL", subject=1)
    assert first["n_trials"] == 3
    assert first["total_distance_cm"] == pytest.approx(12.0)
    assert first["barnes_entry_latency_s"] == pytest.approx(40.0)
    assert first["barnes_entry_latency_s_delta_last_first"] == pytest.approx(-40.0)
    assert first["total_distance_cm_delta_last_first"] == pytest.approx(2.0)
    assert first["barnes_entry_latency_s_n_censored"] == 1
    assert _row(sheet, group_id="CTRL", subject=3)["barnes_entry_latency_s_n_censored"] == 2
    assert _row(sheet, group_id="CBD", subject=1)["barnes_entry_latency_s_n_censored"] == 3
    # A metric without a censored companion gets no censoring column.
    assert "total_distance_cm_n_censored" not in sheet.columns


@pytest.mark.parametrize(
    ("statistic", "latency", "distance"),
    [("median", 40.0, 12.0), ("first", 60.0, 11.0), ("last", 20.0, 13.0)],
)
def test_animal_day_statistic_is_the_chosen_one(
    statistic: str, latency: float, distance: float
) -> None:
    sheet = _aggregate(_lab(), per_animal_statistic=statistic).sheets["animal_day"]
    first = _row(sheet, group_id="CTRL", subject=1)
    assert first["barnes_entry_latency_s"] == pytest.approx(latency)
    assert first["total_distance_cm"] == pytest.approx(distance)


def test_best_follows_the_metric_direction_and_skips_undirected_metrics() -> None:
    aggregates = _aggregate(_lab(), per_animal_statistic="best")
    first = _row(aggregates.sheets["animal_day"], group_id="CTRL", subject=1)
    assert first["barnes_entry_latency_s"] == pytest.approx(20.0)  # a latency: lower
    assert math.isnan(first["total_distance_cm"])  # no direction: no best
    notes = dict(aggregates.notes)
    assert "total_distance_cm" in notes["best"]
    assert "barnes_entry_latency_s" not in notes["best"]


def test_no_delta_when_the_user_turned_it_off() -> None:
    sheet = _aggregate(_lab(), delta_last_first=False).sheets["animal_day"]
    assert not [c for c in sheet.columns if c.endswith("_delta_last_first")]


# --- group x day: n = animals ------------------------------------------------------


def test_group_day_counts_animals_never_trials() -> None:
    sheet = _aggregate(_lab()).sheets["group_day"]
    ctrl = _row(sheet, group_id="CTRL")
    assert ctrl["n_animals"] == 3
    assert ctrl["total_distance_cm_n"] == 3
    assert ctrl["total_distance_cm_mean"] == pytest.approx(22.0)
    assert ctrl["total_distance_cm_sd"] == pytest.approx(10.0)  # 9 trials would be 7.5
    assert ctrl["total_distance_cm_sem"] == pytest.approx(10 / math.sqrt(3))
    # t(0.975, df=2) * 10 / sqrt(3) = 24.841377
    assert ctrl["total_distance_cm_ci95_low"] == pytest.approx(22 - 24.841377, rel=1e-6)
    assert ctrl["total_distance_cm_ci95_high"] == pytest.approx(22 + 24.841377, rel=1e-6)
    assert ctrl["barnes_entry_latency_s_mean"] == pytest.approx(40.0)
    assert ctrl["barnes_entry_latency_s_n_censored"] == 3  # trials, summed over animals
    cbd = _row(sheet, group_id="CBD")
    assert cbd["barnes_entry_latency_s_mean"] == pytest.approx((60 + 35 + 45) / 3)
    assert cbd["barnes_entry_latency_s_n_censored"] == 3


def test_group_day_uses_the_per_animal_statistic() -> None:
    sheet = _aggregate(_lab(), per_animal_statistic="first").sheets["group_day"]
    # first trials of CTRL: 60, 50, 60
    assert _row(sheet, group_id="CTRL")["barnes_entry_latency_s_mean"] == pytest.approx(170 / 3)


def test_group_statistics_follow_the_users_choice() -> None:
    sheet = _aggregate(_lab(), group_statistics=["n", "mean"]).sheets["group_day"]
    assert [c for c in sheet.columns if c.startswith("total_distance_cm_")] == [
        "total_distance_cm_n",
        "total_distance_cm_mean",
    ]


def test_one_animal_has_an_empty_interval() -> None:
    one = _lab()
    one = one[(one["group_id"] == "CTRL") & (one["subject"] == 1)]
    row = _aggregate(one).sheets["group_day"].iloc[0]
    assert row["n_animals"] == 1
    assert math.isnan(row["total_distance_cm_ci95_low"])
    assert math.isnan(row["total_distance_cm_sd"])


# --- group x day x trial -----------------------------------------------------------


def test_group_day_trial_is_statistics_over_the_animals_of_one_trial() -> None:
    sheet = _aggregate(_lab()).sheets["group_day_trial"]
    assert len(sheet) == 6
    first = _row(sheet, group_id="CTRL", trial=1)
    assert first["n_animals"] == 3
    assert first["barnes_entry_latency_s_mean"] == pytest.approx(170 / 3)
    assert first["barnes_entry_latency_s_n_censored"] == 2
    assert first["total_distance_cm_mean"] == pytest.approx(21.0)


def test_a_superseded_video_never_enters_a_trial_cell() -> None:
    """CTRL 1 trial 1 retaken (15): the original (11) is marked, so CTRL T1 is 15, 21, 31."""
    lab = _lab()
    lab[ta.SUPERSEDED_COLUMN] = ""
    lab.loc[0, ta.SUPERSEDED_COLUMN] = "CTRL1-1-retake.mp4"
    df = pd.concat(
        [lab, lab.iloc[[0]].assign(total_distance_cm=15, **{ta.SUPERSEDED_COLUMN: ""})],
        ignore_index=True,
    )
    aggregates = _aggregate(df)
    first = _row(aggregates.sheets["group_day_trial"], group_id="CTRL", trial=1)
    assert first["n_animals"] == 3
    assert first["total_distance_cm_mean"] == pytest.approx((15 + 21 + 31) / 3)
    assert _row(aggregates.sheets["animal_day"], group_id="CTRL", subject=1)["n_trials"] == 3


def _retaken() -> pd.DataFrame:
    """Animal A/1, day 1: trial 1 recorded twice, an OLDER 10 and a NEWER 20; trial 2 = 30.

    ``trial_policy.latest_per_cell`` marks the older video ``superseded_by`` the
    newer one, so trial 1 is 20 in every level: trials 20 and 30, mean 25,
    median 25, first 20, best (lower) 20, last 30, delta 10. Averaging would give
    trial 1 = 15; counting both rows, mean 20 and first 10.
    """
    return pd.DataFrame(
        {
            "group_id": "A",
            "subject": 1,
            "day": 1,
            "trial": [1, 1, 2],
            "barnes_entry_latency_s": [10.0, 20.0, 30.0],
            ta.SUPERSEDED_COLUMN: ["new.mp4", "", ""],
        }
    )


@pytest.mark.parametrize(
    ("statistic", "expected"),
    [("mean", 25.0), ("median", 25.0), ("first", 20.0), ("best", 20.0), ("last", 30.0)],
)
def test_a_retaken_trial_is_its_most_recent_video(statistic: str, expected: float) -> None:
    sheets = _aggregate(_retaken(), per_animal_statistic=statistic).sheets
    animal = _row(sheets["animal_day"], group_id="A", subject=1)
    assert animal["barnes_entry_latency_s"] == pytest.approx(expected)
    assert animal["barnes_entry_latency_s_delta_last_first"] == pytest.approx(10.0)
    assert animal["n_trials"] == 2
    day = _row(sheets["group_day"], group_id="A", day=1)
    assert day["barnes_entry_latency_s_mean"] == pytest.approx(expected)
    assert day["n_animals"] == 1


def test_the_retaken_trial_is_20_in_the_trial_levels_too() -> None:
    sheets = _aggregate(_retaken()).sheets
    cell = _row(sheets["group_day_trial"], group_id="A", trial=1)
    assert cell["barnes_entry_latency_s_mean"] == pytest.approx(20.0)
    assert cell["n_animals"] == 1
    curve = _row(sheets["learning_curve"], group_id="A", trial=1)
    assert curve["barnes_entry_latency_s_mean"] == pytest.approx(20.0)
    wide = sheets["wide_by_animal"].iloc[0]
    assert wide["barnes_entry_latency_s_D1_T1"] == pytest.approx(20.0)
    assert ta.collapse_trials(_retaken()).iloc[0]["barnes_entry_latency_s"] == pytest.approx(25.0)


def test_n_censored_counts_the_kept_trials_never_a_replaced_copy() -> None:
    """A/1: T1 old copy censored (60c, replaced), T1 new 20, T2 60c.

    Censored trials kept: only T2. Counting rows would give 2.
    """
    df = pd.DataFrame(
        {
            "group_id": "A",
            "subject": 1,
            "day": 1,
            "trial": [1, 1, 2],
            "barnes_entry_latency_s": [60.0, 20.0, 60.0],
            "barnes_entry_censored": [True, False, True],
            ta.SUPERSEDED_COLUMN: ["new.mp4", "", ""],
        }
    )
    sheets = _aggregate(df).sheets
    assert (
        _row(sheets["animal_day"], group_id="A", subject=1)["barnes_entry_latency_s_n_censored"]
        == 1
    )
    assert _row(sheets["group_day"], group_id="A", day=1)["barnes_entry_latency_s_n_censored"] == 1
    trial_cells = sheets["group_day_trial"]
    assert list(trial_cells["barnes_entry_latency_s_n_censored"]) == [0, 1]
    curve = sheets["learning_curve"]
    assert list(curve["barnes_entry_latency_s_n_censored"]) == [0, 1]


def test_drop_superseded_keeps_a_frame_without_the_column_untouched() -> None:
    lab = _lab()
    assert ta.drop_superseded(lab) is lab
    assert list(ta.drop_superseded(_retaken())["barnes_entry_latency_s"]) == [20.0, 30.0]


def test_the_notes_state_the_rule_then_each_replaced_video() -> None:
    from zebtrack.core.services.trial_policy import SupersededVideo

    video = SupersededVideo(
        path="C:/lab/GC1-1.mp4",
        kept_path="C:/lab/GC1-1-retake.mp4",
        cell=("GC", "Dia_1", "1", 1),
        recorded_at=1.0,
        kept_source="file_time",
    )
    rows = ta.superseded_note_rows([video])
    assert [row["note"] for row in rows] == [
        ta.superseded_rule(),
        "GC / 1, Dia_1, trial 1: GC1-1.mp4 was replaced by the more recent "
        "GC1-1-retake.mp4 (by file time).",
    ]
    assert (rows[1]["group"], rows[1]["day"], rows[1]["subject"]) == ("GC", "Dia_1", "1")
    assert {row["scope"] for row in rows} == {ta.AGGREGATION_NOTE_SCOPE}
    assert ta.superseded_note_rows([]) == []


def test_an_unresolved_duplicate_trial_is_refused_never_averaged() -> None:
    """No ``superseded_by``: nothing says which video counts, so no number is made up."""
    df = _retaken().drop(columns=[ta.SUPERSEDED_COLUMN])
    with pytest.raises(ta.DuplicateTrialError, match="trial 1"):
        ta.compute_trial_aggregates(df, resolve_report_aggregation(TRIALS_ON))
    assert ta.per_animal_rows(df) is None


def test_rows_without_a_trial_are_left_out_and_named() -> None:
    """A/1: two rows of unknown trial (10, 20) and trial 2 (60). Only trial 2 counts.

    Treating the unknown rows as trials would make first/last depend on row order.
    """
    df = pd.DataFrame(
        {
            "group_id": "A",
            "subject": 1,
            "day": 1,
            "trial": [None, "junk", 2],
            "experiment_id": ["A1-x", "A1-y", "A1-2"],
            "barnes_entry_latency_s": [10.0, 20.0, 60.0],
        }
    )
    aggregates = _aggregate(df)
    animal = _row(aggregates.sheets["animal_day"], group_id="A", subject=1)
    assert animal["barnes_entry_latency_s"] == pytest.approx(60.0)
    assert animal["n_trials"] == 1
    assert aggregates.untrialed == ("A1-x", "A1-y")
    notes = dict(aggregates.notes)
    assert "A1-x, A1-y" in notes["untrialed"]
    assert list(aggregates.sheets["group_day_trial"]["trial"]) == [2]
    assert ta.collapse_trials(df).iloc[0]["barnes_entry_latency_s"] == pytest.approx(60.0)


def test_a_row_without_a_trial_or_an_id_is_named_by_its_identity() -> None:
    df = pd.DataFrame(
        {
            "group_id": ["A", "A"],
            "subject": [1, 1],
            "day": [1, 1],
            "trial": [None, 1],
            "total_distance_cm": [5.0, 7.0],
        }
    )
    assert _aggregate(df).untrialed == ("A / 1 / 1",)


def test_a_project_without_untrialed_rows_has_no_such_note() -> None:
    aggregates = _aggregate(_lab())
    assert aggregates.untrialed == ()
    assert "untrialed" not in dict(aggregates.notes)


def _one_animal_written_three_ways() -> pd.DataFrame:
    """Group A, day 1: subject ``"01"``, ``1`` and ``1.0`` are ONE animal, its folder
    ``Sujeito_01``; the group is written ``"A"`` and ``" A "``. Trials 1, 2, 3 = 10, 20, 60.
    """
    return pd.DataFrame(
        {
            "group_id": ["A", " A ", "A"],
            "subject": pd.Series(["01", 1, 1.0], dtype=object),
            "day": 1,
            "trial": [1, 2, 3],
            "barnes_entry_latency_s": [10.0, 20.0, 60.0],
        }
    )


def test_a_subject_written_three_ways_is_one_animal() -> None:
    sheets = _aggregate(_one_animal_written_three_ways()).sheets
    animal_day = sheets["animal_day"]
    assert len(animal_day) == 1
    animal = animal_day.iloc[0]
    assert animal["n_trials"] == 3
    assert animal["subject"] == "01"  # the label as first written
    assert animal["barnes_entry_latency_s"] == pytest.approx(30.0)
    group_day = sheets["group_day"]
    assert len(group_day) == 1
    assert group_day.iloc[0]["n_animals"] == 1
    trial_cells = sheets["group_day_trial"]
    assert list(trial_cells["group_id"]) == ["A", "A", "A"]
    assert list(trial_cells["n_animals"]) == [1, 1, 1]
    assert list(sheets["learning_curve"]["n_animals"]) == [1, 1, 1]
    assert len(sheets["wide_by_animal"]) == 1
    collapsed = ta.collapse_trials(_one_animal_written_three_ways())
    assert len(collapsed) == 1
    assert collapsed.iloc[0]["barnes_entry_latency_s"] == pytest.approx(30.0)


def test_collapse_writes_one_label_per_group() -> None:
    """Animal 2 is written " A " first: the by-group tables still see ONE group A."""
    df = pd.concat(
        [
            _one_animal_written_three_ways(),
            pd.DataFrame(
                {
                    "group_id": [" A ", "A"],
                    "subject": [2, 2],
                    "day": 1,
                    "trial": [1, 2],
                    "barnes_entry_latency_s": [5.0, 7.0],
                }
            ),
        ],
        ignore_index=True,
    )
    collapsed = ta.collapse_trials(df)
    assert list(collapsed["group_id"]) == ["A", "A"]
    assert sorted(collapsed["barnes_entry_latency_s"]) == pytest.approx([6.0, 30.0])


def test_two_subjects_stay_two_animals_whatever_their_spelling() -> None:
    df = _one_animal_written_three_ways().assign(subject=pd.Series(["01", 2, "1"], dtype=object))
    animal_day = _aggregate(df).sheets["animal_day"]
    assert sorted(animal_day["n_trials"]) == [1, 2]
    assert _row(_aggregate(df).sheets["group_day"], group_id="A")["n_animals"] == 2


# --- learning curve and wide -------------------------------------------------------


def _two_days() -> pd.DataFrame:
    """Day 1 trials 1-2 and day 2 trial 1, the day written as a live session does."""
    rows = []
    for group, base in (("CTRL", 0.0), ("CBD", 100.0)):
        for animal in (1, 2):
            for day, trial in (("Dia_1", 1), (1, 2), ("Dia_02", 1)):
                rows.append(
                    {
                        "group_id": group,
                        "subject": animal,
                        "day": day,
                        "trial": trial,
                        "total_distance_cm": base + animal + 10 * trial,
                    }
                )
    return pd.DataFrame(rows)


def test_learning_curve_follows_the_session_order() -> None:
    curve = _aggregate(_two_days()).sheets["learning_curve"]
    ctrl = curve[curve["group_id"] == "CTRL"]
    assert list(ctrl["session"]) == ["D1-T1", "D1-T2", "D2-T1"]
    assert list(ctrl["session_index"]) == [1, 2, 3]
    first = ctrl.iloc[0]
    assert first["n_animals"] == 2
    assert first["total_distance_cm_mean"] == pytest.approx(11.5)  # 11, 12
    assert first["total_distance_cm_sem"] == pytest.approx(0.5)
    assert first["total_distance_cm_n"] == 2


def test_wide_is_one_row_per_animal_one_column_per_session() -> None:
    wide = _aggregate(_two_days()).sheets["wide_by_animal"]
    assert list(wide.columns) == [
        "group_id",
        "subject",
        "total_distance_cm_D1_T1",
        "total_distance_cm_D1_T2",
        "total_distance_cm_D2_T1",
    ]
    assert len(wide) == 4
    ctrl_1 = _row(wide, group_id="CTRL", subject=1)
    assert list(ctrl_1.iloc[2:]) == [11.0, 21.0, 11.0]


def test_wide_of_the_lab_frame_matches_the_lab_sheet_layout() -> None:
    wide = _aggregate(_lab()).sheets["wide_by_animal"]
    row = _row(wide, group_id="CBD", subject=2)
    assert row["barnes_entry_latency_s_D1_T1"] == 45.0
    assert row["barnes_entry_latency_s_D1_T3"] == 25.0
    assert row["total_distance_cm_D1_T2"] == 122.0


def test_a_day_written_two_ways_is_one_day() -> None:
    """``"Dia_1"`` (live) and ``1`` (pre-recorded) are the same day (INVENTORY B5)."""
    sheet = _aggregate(_two_days()).sheets["animal_day"]
    assert len(sheet) == 8  # 4 animals x 2 days, not 3 day labels
    assert sorted(set(sheet["day"])) == [1, 2]


# --- identity ----------------------------------------------------------------------


def test_rows_without_a_subject_are_never_merged_into_one_animal() -> None:
    df = pd.DataFrame(
        {
            "group_id": ["N/A", "N/A", "CTRL"],
            "subject": ["N/A", "N/A", None],
            "day": [1, 1, 1],
            "trial": [1, 1, 1],
            "total_distance_cm": [1.0, 3.0, 5.0],
        }
    )
    aggregates = _aggregate(df)
    by_trial = aggregates.sheets["group_day_trial"]
    assert _row(by_trial, group_id="N/A")["n_animals"] == 2
    assert _row(by_trial, group_id="CTRL")["n_animals"] == 1
    assert len(aggregates.sheets["animal_day"]) == 3
    assert "3" in dict(aggregates.notes)["identity"]


def test_the_block_report_column_names_are_accepted() -> None:
    df = _lab().rename(columns={"group_id": "grupo", "subject": "animal", "day": "dia"})
    sheets = ta.trial_sheets(
        df,
        resolve_report_aggregation(TRIALS_ON),
        group_col="grupo",
        subject_col="animal",
        day_col="dia",
    )
    ctrl = sheets["group_day"][sheets["group_day"]["grupo"] == "CTRL"].iloc[0]
    assert ctrl["n_animals"] == 3
    assert ctrl["total_distance_cm_mean"] == pytest.approx(22.0)


# --- notes, collapse, Word ---------------------------------------------------------


def test_notes_explain_each_enabled_level_and_ride_in_the_notes_sheet() -> None:
    aggregates = _aggregate(_lab(), levels={"wide": False})
    topics = [topic for topic, _text in aggregates.notes]
    assert topics[:6] == [
        "n",
        "Data",
        "animal_day",
        "group_day_trial",
        "group_day",
        "learning_curve",
    ]
    assert "wide_by_animal" not in topics
    assert "censoring" in topics
    rows = ta.aggregation_note_rows(aggregates)
    assert {row["scope"] for row in rows} == {"aggregation"}
    assert list(rows[0]) == ["day", "group", "scope", "subject", "note", "updated_at"]


def test_collapse_trials_gives_one_row_per_animal_and_day() -> None:
    collapsed = ta.collapse_trials(_lab())
    assert len(collapsed) == 6
    assert "trial" not in collapsed.columns
    ctrl_1 = _row(collapsed, group_id="CTRL", subject=1)
    assert ctrl_1["total_distance_cm"] == pytest.approx(12.0)
    assert ctrl_1["barnes_entry_latency_s"] == pytest.approx(40.0)


def test_per_animal_rows_is_the_collapse_or_none_never_the_rows(monkeypatch) -> None:
    collapsed = ta.per_animal_rows(_lab())
    assert collapsed is not None
    assert len(collapsed) == 6  # 18 videos, 6 animals

    def _boom(*_args: Any, **_kwargs: Any) -> pd.DataFrame:
        raise ValueError("synthetic")

    monkeypatch.setattr(ta, "collapse_trials", _boom)
    assert ta.per_animal_rows(_lab()) is None


def test_the_word_section_has_one_heading_per_enabled_level() -> None:
    document = Document()
    aggregation = resolve_report_aggregation(TRIALS_ON)
    ta.render_trial_aggregates(
        document, ta.compute_trial_aggregates(_lab(), aggregation), aggregation
    )
    headings = [
        p.text
        for p in document.paragraphs
        if p.style is not None and str(p.style.name).startswith("Heading")
    ]
    assert headings[0] == "Trials: aggregation levels"
    for fragment in (
        "(animal_day)",
        "(group_day_trial)",
        "(group_day)",
        "(learning_curve)",
        "(wide_by_animal)",
    ):
        assert any(fragment in h for h in headings), fragment
    # The directed metric comes first, then the generic priority list.
    assert "Barnes Entry Latency (s)" in headings
    assert len(document.inline_shapes) == 2  # one learning-curve figure per key metric
    assert len(document.tables) > 0


def test_the_word_section_is_absent_without_trials() -> None:
    document = Document()
    ta.render_trial_aggregates(document, None, resolve_report_aggregation({}))
    assert document.paragraphs == []
    assert document.tables == []


def test_the_head_point_fallback_share_is_never_averaged():
    """TASK-089 S8 review: a quality figure of the measurement, not a behaviour."""
    from tests.analysis.reporters.barnes_report_builders import tidy_row

    from zebtrack.analysis.data_transformer import DataTransformer

    df = pd.DataFrame(
        [
            tidy_row("CTL", "Dia_1", "1", trial=1, visit_rule="head_point", fallback=0.1),
            tidy_row("CTL", "Dia_1", "1", trial=2, visit_rule="head_point", fallback=0.3),
            tidy_row("CTL", "Dia_1", "2", trial=1, visit_rule="head_point", fallback=0.2),
        ]
    )

    aggregates = _aggregate(df)
    shown = DataTransformer().prepare_for_display(df)

    assert "barnes_head_point_fallback_fraction" not in aggregates.metrics
    assert "barnes_encounter_latency_s" in aggregates.metrics
    column = "Barnes Head-Point Centre Fallback (fraction)"
    assert column in shown.columns
    assert column not in ta.trial_metric_columns(
        shown, ta.FrameColumns(group="Group", subject="Subject", day="Day", trial="Trial")
    )


def test_the_barnes_metrics_version_is_never_averaged_in_a_barnes_trials_project():
    """TASK-089 S6 round 1: the version is a label of the trial, not a measurement."""
    from tests.analysis.reporters.barnes_report_builders import tidy_row

    from zebtrack.analysis.data_transformer import DataTransformer

    df = pd.DataFrame(
        [
            tidy_row("CTL", "Dia_1", "1", trial=1),
            tidy_row("CTL", "Dia_1", "1", trial=2, encounter=20.0),
            tidy_row("CTL", "Dia_1", "2", trial=1, encounter=40.0),
        ]
    )

    aggregates = _aggregate(df)
    shown = DataTransformer().prepare_for_display(df)

    assert "barnes_metrics_version" not in aggregates.metrics
    assert "barnes_encounter_latency_s" in aggregates.metrics
    for sheet in aggregates.sheets.values():
        assert not [c for c in sheet.columns if "barnes_metrics_version" in str(c)]
    assert "Barnes Metrics Version" in shown.columns
    assert "Barnes Metrics Version" not in ta.trial_metric_columns(
        shown, ta.FrameColumns(group="Group", subject="Subject", day="Day", trial="Trial")
    )
