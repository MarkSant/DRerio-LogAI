"""Barnes aggregates (learning curves, strategy distribution, probe): numbers and censoring."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest
from docx import Document
from matplotlib.patches import Rectangle
from tests.analysis.reporters.barnes_report_builders import legacy_v1_row, tidy_row

from zebtrack.analysis.data_transformer import DataTransformer
from zebtrack.analysis.reporters.barnes_aggregates import (
    TRIAL_CURVES_SHEET,
    VERSION_NOTES_SHEET,
    aggregate_notes,
    barnes_sheets,
    is_barnes_frame,
    learning_curve_figure,
    learning_curves,
    metrics_version_note,
    probe_comparison,
    probe_figure,
    render_barnes_aggregates,
    render_barnes_per_animal,
    strategy_distribution,
    strategy_figure,
    to_internal_columns,
    trial_learning_curves,
    visit_rule_note,
)

pytestmark = pytest.mark.unit


def _frame(*rows: dict) -> pd.DataFrame:
    return pd.DataFrame(list(rows))


def _probe_row(subject: str, **fields) -> dict:
    return tidy_row("CTL", "Dia_6", subject, trial_type="probe", **fields)


def _curve(curves: pd.DataFrame, group: str, day: str, metric: str) -> pd.Series:
    match = curves[
        (curves["group"] == group) & (curves["day"] == day) & (curves["metric"] == metric)
    ]
    assert len(match) == 1
    return match.iloc[0]


def _text(document) -> str:
    parts = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


# --- learning curves ----------------------------------------------------------------


def test_the_learning_curve_is_mean_and_sem_per_group_and_day():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=20.0, primary=2, total=4),
        tidy_row("CTL", "Dia_1", "2", encounter=40.0, primary=4, total=6),
        tidy_row("CTL", "Dia_2", "1", encounter=10.0, primary=0, total=1),
    )

    curves = learning_curves(df)

    point = _curve(curves, "CTL", "Dia_1", "encounter_latency_s")
    assert point["n"] == 2
    assert point["mean"] == pytest.approx(30.0)
    assert point["sem"] == pytest.approx(10.0)  # std 14.142 / sqrt(2)
    assert _curve(curves, "CTL", "Dia_1", "primary_errors")["mean"] == pytest.approx(3.0)
    assert _curve(curves, "CTL", "Dia_1", "total_errors")["mean"] == pytest.approx(5.0)
    assert _curve(curves, "CTL", "Dia_2", "encounter_latency_s")["mean"] == pytest.approx(10.0)


def test_a_single_trial_has_a_mean_and_no_sem_never_zero():
    curves = learning_curves(_frame(tidy_row("CTL", "Dia_1", "1", encounter=20.0)))

    point = _curve(curves, "CTL", "Dia_1", "encounter_latency_s")

    assert point["n"] == 1
    assert point["mean"] == pytest.approx(20.0)
    assert math.isnan(point["sem"])


def test_censored_latencies_are_counted_flagged_and_kept_out_of_the_observed_mean():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=20.0),
        tidy_row("CTL", "Dia_1", "2", encounter=240.0, encounter_censored=True),
        tidy_row("CTL", "Dia_1", "3", encounter=40.0),
    )

    point = _curve(learning_curves(df), "CTL", "Dia_1", "encounter_latency_s")

    assert point["n"] == 3
    assert point["n_censored"] == 1
    assert point["mean"] == pytest.approx((20 + 240 + 40) / 3)  # at the ceiling: a lower bound
    assert point["mean_observed"] == pytest.approx(30.0)  # uncensored trials only


def test_a_missing_entry_latency_is_not_a_trial_and_not_a_zero():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", entry=None, entry_censored=None),
        tidy_row("CTL", "Dia_1", "2", entry=50.0),
    )

    point = _curve(learning_curves(df), "CTL", "Dia_1", "entry_latency_s")

    assert point["n"] == 1
    assert point["mean"] == pytest.approx(50.0)


def test_a_block_with_no_entry_at_all_has_an_empty_mean():
    df = _frame(tidy_row("CTL", "Dia_1", "1", entry=None, entry_censored=None))

    point = _curve(learning_curves(df), "CTL", "Dia_1", "entry_latency_s")

    assert point["n"] == 0
    assert math.isnan(point["mean"])


def test_probe_trials_and_failed_trials_stay_out_of_the_training_curves():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=20.0),
        tidy_row("CTL", "Dia_1", "2", trial_type="probe", encounter=999.0),
        tidy_row("CTL", "Dia_1", "3", status="unavailable"),
    )

    point = _curve(learning_curves(df), "CTL", "Dia_1", "encounter_latency_s")

    assert point["n"] == 1
    assert point["mean"] == pytest.approx(20.0)


def test_days_sort_naturally_and_groups_keep_their_order():
    df = _frame(
        tidy_row("B", "Dia_10", "1"),
        tidy_row("B", "Dia_2", "1"),
        tidy_row("A", "Dia_1", "1"),
    )

    curves = learning_curves(df)

    blocks = list(dict.fromkeys(zip(curves["group"], curves["day"], strict=True)))
    assert blocks == [("B", "Dia_2"), ("B", "Dia_10"), ("A", "Dia_1")]


# --- strategy ---------------------------------------------------------------------


def test_the_strategy_distribution_is_a_fraction_of_trials_with_a_strategy():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", strategy="direct"),
        tidy_row("CTL", "Dia_1", "2", strategy="serial"),
        tidy_row("CTL", "Dia_1", "3", strategy="serial"),
        tidy_row("CTL", "Dia_1", "4", strategy=None),  # no hole visited: not in the denominator
    )

    dist = strategy_distribution(df)

    by = dict(zip(dist["strategy"], dist["fraction"], strict=True))
    assert by == {"direct": pytest.approx(1 / 3), "serial": pytest.approx(2 / 3), "random": 0.0}
    # Counts of TRIALS: per strategy, and the block's total under its 8.1 name and
    # meaning (n_trials), which 8.1 scripts divide by.
    assert dict(zip(dist["strategy"], dist["n_strategy_trials"], strict=True)) == {
        "direct": 1,
        "serial": 2,
        "random": 0,
    }
    assert set(dist["n_trials"]) == {3}
    assert list(dist.columns) == [
        "group",
        "day",
        "strategy",
        "n_strategy_trials",
        "n_trials",
        "n_animals",
        "fraction",
    ]


def test_a_manually_corrected_strategy_counts_as_its_corrected_value():
    df = _frame(tidy_row("CTL", "Dia_1", "1", strategy="random", strategy_source="manual"))

    dist = strategy_distribution(df)

    assert dist.set_index("strategy").loc["random", "n_strategy_trials"] == 1


# --- probe ------------------------------------------------------------------------


def test_the_probe_comparison_is_per_group_and_skips_values_that_do_not_exist():
    df = _frame(
        _probe_row(
            "1",
            probe_offset=-3,
            probe_score=4,
            probe_error_latency=12.0,
            probe_attempts=2,
            quadrant_pct=30.0,
        ),
        _probe_row(
            "2",
            probe_offset=0,
            probe_score=1,
            probe_error_latency=None,
            probe_attempts=1,
            quadrant_pct=50.0,
        ),
        tidy_row("CTL", "Dia_1", "3", encounter=10.0),  # training: not a probe
    )

    probe = probe_comparison(df).set_index("metric")

    assert probe.loc["first_hole_score", "mean"] == pytest.approx(2.5)
    assert probe.loc["first_hole_distance", "mean"] == pytest.approx(1.5)  # |-3| and |0|
    assert probe.loc["first_error_latency_s", "n"] == 1  # the direct hit has no error latency
    assert probe.loc["first_error_latency_s", "mean"] == pytest.approx(12.0)
    assert probe.loc["target_quadrant_pct", "mean"] == pytest.approx(40.0)


def test_without_probe_trials_the_probe_comparison_is_empty():
    assert probe_comparison(_frame(tidy_row("CTL", "Dia_1", "1"))).empty


# --- columns and detection -----------------------------------------------------------


def test_display_names_map_back_to_the_internal_columns():
    internal = _frame(tidy_row("CTL", "Dia_1", "1", primary=2))
    shown = DataTransformer().prepare_for_display(internal)

    back = to_internal_columns(shown)

    for column in ("barnes_status", "barnes_primary_errors", "barnes_visits_d03"):
        assert column in back.columns
    assert back["barnes_primary_errors"].iloc[0] == 2
    assert to_internal_columns(internal).equals(internal)


def test_only_a_frame_with_barnes_columns_is_a_barnes_frame():
    assert is_barnes_frame(_frame(tidy_row("CTL", "Dia_1", "1")))
    assert is_barnes_frame(DataTransformer().prepare_for_display(_frame(tidy_row("A", "d", "1"))))
    assert not is_barnes_frame(pd.DataFrame({"group_id": ["A"], "total_distance_cm": [1.0]}))


def test_the_workbook_sheets_have_stable_english_names_and_leave_empty_ones_out():
    df = _frame(tidy_row("CTL", "Dia_1", "1"))

    assert list(barnes_sheets(df)) == ["barnes_learning_curves", "barnes_strategy"]
    probe_df = _frame(_probe_row("1", probe_offset=1, probe_score=2, probe_attempts=3))
    assert "barnes_probe" in barnes_sheets(probe_df)
    assert barnes_sheets(pd.DataFrame({"group_id": ["A"]})) == {}


# --- Word ---------------------------------------------------------------------------


def test_the_word_section_shows_censoring_next_to_the_latency():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=20.0),
        tidy_row("CTL", "Dia_1", "2", encounter=240.0, encounter_censored=True),
    )
    document = Document()

    written = render_barnes_aggregates(document, df)

    text = _text(document)
    assert written is True
    assert "Barnes Maze Results" in text
    assert "130.00 ± 110.00 [1/2 censored]" in text
    assert "lower bound" in text


def test_a_generic_frame_writes_nothing():
    document = Document()

    written = render_barnes_aggregates(document, pd.DataFrame({"group_id": ["A"]}))

    assert written is False
    assert len(document.paragraphs) == 0
    assert not document.tables


def test_a_barnes_frame_without_a_computed_trial_says_so():
    document = Document()

    render_barnes_aggregates(document, _frame(tidy_row("CTL", "Dia_1", "1", status="unavailable")))

    assert "No Barnes trial with computed metrics" in _text(document)


def test_the_learning_curve_figure_is_only_added_for_more_than_one_day():
    one_day = _frame(tidy_row("CTL", "Dia_1", "1"), tidy_row("CTL", "Dia_1", "2"))
    two_days = _frame(tidy_row("CTL", "Dia_1", "1"), tidy_row("CTL", "Dia_2", "1"))
    single, multi = Document(), Document()

    render_barnes_aggregates(single, one_day)
    render_barnes_aggregates(multi, two_days)

    assert len(single.inline_shapes) == 1  # strategy bars only
    assert len(multi.inline_shapes) == 2  # + the learning curves


def test_the_strategy_probe_and_curve_figures_draw_something():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=240.0, encounter_censored=True),
        tidy_row("CTL", "Dia_2", "1"),
        _probe_row("2", probe_offset=2, probe_score=3, probe_attempts=2),
    )

    curve = learning_curve_figure(learning_curves(df))
    strategy = strategy_figure(strategy_distribution(df))
    probe = probe_figure(probe_comparison(df))

    assert curve is not None
    assert len(curve.axes) == 6
    # the censored point is drawn hollow and labelled "1/1"
    assert "1/1" in [t.get_text() for ax in curve.axes for t in ax.texts]
    assert strategy is not None
    assert len(strategy.axes[0].patches) == 6  # 3 strategies x 2 blocks
    assert probe is not None
    assert len(probe.axes) == 2
    assert learning_curve_figure(pd.DataFrame()) is None
    assert strategy_figure(pd.DataFrame()) is None
    assert probe_figure(pd.DataFrame()) is None


def test_the_per_animal_table_marks_censoring_corrections_and_failures():
    corrected = tidy_row(
        "CTL",
        "Dia_1",
        "2",
        encounter=240.0,
        encounter_censored=True,
        strategy="random",
        strategy_source="manual",
    )
    frame = _frame(
        {**tidy_row("CTL", "Dia_1", "1", encounter=20.0), "animal": "R1"},
        {**corrected, "animal": "R2"},
        {**tidy_row("CTL", "Dia_1", "3", status="unavailable"), "animal": "R3"},
    )
    document = Document()

    written = render_barnes_per_animal(document, frame)

    rows = {r.cells[0].text: [c.text for c in r.cells] for r in document.tables[0].rows[1:]}
    assert written is True
    assert rows["R1"][2] == "20.00"
    assert rows["R2"][2] == "≥ 240.00 s (censored)"
    assert rows["R2"][7] == "Random (corrected)"
    assert rows["R3"][1] == "Status: unavailable"
    assert rows["R3"][2:] == ["N/A"] * 6


def test_the_per_animal_table_reads_the_partial_reports_display_columns():
    internal = _frame({**tidy_row("CTL", "Dia_1", "1", primary=3), "animal": "R1"})
    shown = DataTransformer().prepare_for_display(internal)
    document = Document()

    render_barnes_per_animal(document, shown)

    assert [c.text for c in document.tables[0].rows[1].cells][4] == "3"
    assert render_barnes_per_animal(Document(), pd.DataFrame({"animal": ["x"]})) is False


# --- robustness: null groups, undefined SEM --------------------------------------------


def _null_group_frame() -> pd.DataFrame:
    return _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=20.0),
        {**tidy_row("x", "Dia_1", "2", encounter=40.0), "group_id": None},
        {**tidy_row("x", "Dia_1", "3", encounter=60.0), "group_id": float("nan")},
        {**_probe_row("4", probe_offset=1, probe_score=2, probe_attempts=2), "group_id": None},
    )


def test_a_null_group_is_its_own_bucket_in_every_aggregate_and_never_raises():
    df = _null_group_frame()

    curves = learning_curves(df)
    strategies = strategy_distribution(df)
    probes = probe_comparison(df)

    assert list(dict.fromkeys(curves["group"])) == ["CTL", "(no group)"]
    point = _curve(curves, "(no group)", "Dia_1", "encounter_latency_s")
    assert point["n"] == 2
    assert point["mean"] == pytest.approx(50.0)
    assert _curve(curves, "CTL", "Dia_1", "encounter_latency_s")["n"] == 1
    assert set(strategies["group"]) == {"CTL", "(no group)"}
    assert set(probes["group"]) == {"(no group)"}
    sheets = barnes_sheets(df)
    assert set(sheets) == {
        "barnes_learning_curves",
        "barnes_strategy",
        "barnes_probe",
        VERSION_NOTES_SHEET,
    }
    # The three rows without a group are three animals, and the notes say so.
    assert sheets[VERSION_NOTES_SHEET].to_dict("records") == [
        {
            "topic": "identity",
            "note": "3 row(s) have no group or subject: each one is counted as a separate "
            "animal. Assign their group and subject to aggregate them correctly.",
        }
    ]


def test_the_word_section_and_figures_survive_a_null_group():
    df = _null_group_frame()
    document = Document()

    render_barnes_aggregates(document, df)

    assert "(no group)" in _text(document)
    assert learning_curve_figure(learning_curves(df)) is not None
    assert strategy_figure(strategy_distribution(df)) is not None
    assert probe_figure(probe_comparison(df)) is not None


def test_a_frame_without_null_groups_is_returned_untouched():
    df = _frame(tidy_row("CTL", "Dia_1", "1"))

    from zebtrack.analysis.reporters.barnes_aggregates import _label_groups

    assert _label_groups(df, "group_id") is df
    assert _label_groups(df, "no_such_column") is df


def _error_bars(figure) -> list[int]:
    from matplotlib.container import ErrorbarContainer

    return [sum(isinstance(c, ErrorbarContainer) for c in ax.containers) for ax in figure.axes]


def test_the_curve_draws_no_error_bar_where_the_sem_is_undefined():
    one_trial = _frame(tidy_row("CTL", "Dia_1", "1"), tidy_row("CTL", "Dia_2", "1"))
    two_trials = _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=20.0),
        tidy_row("CTL", "Dia_1", "2", encounter=40.0),
        tidy_row("CTL", "Dia_2", "1"),
    )

    undefined = learning_curve_figure(learning_curves(one_trial))
    partly = learning_curve_figure(learning_curves(two_trials))

    assert undefined is not None
    assert partly is not None
    assert _error_bars(undefined) == [0] * 6  # n=1 everywhere: no SEM, no bar
    # only the n=2 point has one; no row scores a first hole, so that panel is empty
    assert _error_bars(partly) == [1, 1, 1, 1, 0, 1]


def test_the_probe_figure_has_no_error_bar_for_a_single_probe_and_no_bar_for_no_data():
    one = _frame(_probe_row("1", probe_offset=1, probe_score=2, probe_attempts=2))
    figure = probe_figure(probe_comparison(one))

    assert figure is not None
    assert _error_bars(figure) == [0, 0]

    two = _frame(
        _probe_row("1", probe_offset=1, probe_score=2, probe_attempts=2),
        _probe_row("2", probe_offset=3, probe_score=4, probe_attempts=3),
    )
    figure = probe_figure(probe_comparison(two))
    assert figure is not None
    assert _error_bars(figure) == [1, 1]

    # a probe group with no value for the plotted metric draws no bar at all
    empty = pd.DataFrame(
        {
            "group": ["A"],
            "metric": ["first_hole_score"],
            "n": [0],
            "mean": [np.nan],
            "sem": [np.nan],
        }
    )
    figure = probe_figure(empty)
    assert figure is not None
    heights = [p.get_height() for p in figure.axes[0].patches if isinstance(p, Rectangle)]
    assert all(np.isnan(h) for h in heights)


def test_an_undated_trial_never_breaks_the_word_section():
    """The unified ``day`` is a nullable integer since the S0 hub review (item 1):
    one undated video puts ``<NA>`` among the days. ``d in days`` on it raised
    ``TypeError: boolean value of NA is ambiguous`` and the whole Word report was
    lost. The undated trials stay in the tables and are left off the day axis."""
    from zebtrack.coordinators._unified_report_mixin import _homogeneous_day

    df = _homogeneous_day(
        _frame(
            tidy_row("CTL", "Dia_1", "1"),
            tidy_row("CTL", "Dia_2", "1"),
            tidy_row("CTL", None, "2"),  # type: ignore[arg-type]
            tidy_row("CBD", "Dia_1", "3"),
        )
    )
    assert str(df["day"].dtype) == "Int64"
    document = Document()

    assert render_barnes_aggregates(document, df) is True

    assert len(document.inline_shapes) == 2  # the curve figure is still drawn
    curves = learning_curves(df)
    figure = learning_curve_figure(curves)
    assert figure is not None
    for ax in figure.axes:
        for line in ax.get_lines():
            xs = np.asarray(line.get_xdata(), dtype=float)
            assert ((xs >= 0) & (xs <= 1)).all()  # days 1 and 2 only


# --- n = animals, the most recent video replaces, trials (TASK-089 S6) ------------------


def test_n_counts_animals_and_an_animals_trials_are_averaged_first():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=10.0, trial=1),
        tidy_row("CTL", "Dia_1", "1", encounter=30.0, trial=2),
        tidy_row("CTL", "Dia_1", "2", encounter=60.0, trial=1),
    )

    point = _curve(learning_curves(df), "CTL", "Dia_1", "encounter_latency_s")

    assert point["n"] == 2  # animals 1 and 2, never 3 trials
    assert point["n_trials"] == 3
    assert point["mean"] == pytest.approx((20.0 + 60.0) / 2)  # animal 1 = mean(10, 30)
    assert point["sem"] == pytest.approx(20.0)  # std(20, 60) / sqrt(2)


def test_the_same_animal_is_one_animal_however_its_subject_is_spelled():
    df = _frame(
        {**tidy_row("CTL", "Dia_1", "x", encounter=10.0), "subject": "01"},
        {**tidy_row("CTL", "Dia_1", "x", encounter=30.0), "subject": 1},
    )

    assert _curve(learning_curves(df), "CTL", "Dia_1", "encounter_latency_s")["n"] == 1


def test_a_row_without_a_subject_is_its_own_animal():
    df = _frame(
        {**tidy_row("CTL", "Dia_1", "x", encounter=10.0), "subject": None},
        {**tidy_row("CTL", "Dia_1", "x", encounter=30.0), "subject": None},
    )

    assert _curve(learning_curves(df), "CTL", "Dia_1", "encounter_latency_s")["n"] == 2


def test_the_partial_reports_animal_column_is_the_subject():
    df = pd.DataFrame(
        [
            {
                **tidy_row("CTL", "Dia_1", "1", encounter=10.0),
                "grupo": "CTL",
                "dia": 1,
                "animal": "R1",
            },
            {
                **tidy_row("CTL", "Dia_1", "2", encounter=30.0),
                "grupo": "CTL",
                "dia": 1,
                "animal": "R1",
            },
        ]
    ).drop(columns=["subject", "group_id", "day"])

    curves = learning_curves(df, group_col="grupo", day_col="dia")

    assert curves.loc[curves["metric"] == "encounter_latency_s", "n"].tolist() == [1]


def test_a_replaced_video_enters_no_barnes_statistic():
    kept = tidy_row("CTL", "Dia_1", "1", encounter=20.0, trial=1)
    replaced = {**tidy_row("CTL", "Dia_1", "1", encounter=200.0, trial=1), "superseded_by": "b.mp4"}
    df = _frame({**kept, "superseded_by": None}, replaced)
    # The partial report reads the column under its display name.
    shown = df.rename(columns={"superseded_by": "Superseded by"})

    for frame in (df, shown):
        point = _curve(learning_curves(frame), "CTL", "Dia_1", "encounter_latency_s")
        assert (point["n"], point["n_trials"]) == (1, 1)
        assert point["mean"] == pytest.approx(20.0)
    document = Document()
    render_barnes_per_animal(document, df.assign(animal="R1"))
    assert len(document.tables[0].rows) == 2  # header + the kept video only


def test_the_trial_curves_follow_the_sessions_in_recording_order():
    df = _frame(
        tidy_row("CTL", "Dia_2", "1", encounter=5.0, trial=1),
        tidy_row("CTL", "Dia_1", "1", encounter=40.0, trial=2),
        tidy_row("CTL", "Dia_1", "1", encounter=60.0, trial=1),
        tidy_row("CTL", "Dia_1", "2", encounter=240.0, encounter_censored=True, trial=1),
        tidy_row("CBD", "Dia_1", "3", encounter=30.0, trial=1),
    )

    curves = trial_learning_curves(df)
    encounter = curves[curves["metric"] == "encounter_latency_s"]

    assert list(encounter["session"]) == ["D1-T1", "D1-T2", "D2-T1", "D1-T1"]
    assert list(encounter["group"]) == ["CTL", "CTL", "CTL", "CBD"]
    assert list(encounter["session_index"]) == [1, 2, 3, 1]
    first = encounter.iloc[0]
    assert (first["n"], first["n_trials"], first["n_censored"]) == (2, 2, 1)
    assert first["mean"] == pytest.approx(150.0)  # animals 1 (60) and 2 (240, censored)
    assert first["mean_observed"] == pytest.approx(60.0)
    assert (first["day"], first["trial"]) == ("Dia_1", 1)


def test_without_trials_there_are_no_trial_curves():
    df = _frame(tidy_row("CTL", "Dia_1", "1"), tidy_row("CTL", "Dia_2", "1"))

    assert trial_learning_curves(df).empty
    assert TRIAL_CURVES_SHEET not in barnes_sheets(df)
    document = Document()
    render_barnes_aggregates(document, df)
    assert "Learning curves by trial" not in _text(document)


def test_with_trials_the_workbook_and_the_word_section_have_the_trial_curves():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=40.0, trial=1),
        tidy_row("CTL", "Dia_1", "1", encounter=20.0, trial=2),
    )

    sheets = barnes_sheets(df)
    document = Document()
    render_barnes_aggregates(document, df)

    assert list(sheets) == [
        "barnes_learning_curves",
        TRIAL_CURVES_SHEET,
        "barnes_strategy",
    ]
    assert set(sheets[TRIAL_CURVES_SHEET]["session"]) == {"D1-T1", "D1-T2"}
    text = _text(document)
    assert "Learning curves by trial" in text
    assert "D1-T2" in text
    # one day (no day figure), two sessions (a session figure), strategy bars
    assert len(document.inline_shapes) == 2
    figure = learning_curve_figure(trial_learning_curves(df))
    assert figure is not None
    assert [t.get_text() for t in figure.axes[0].get_xticklabels()] == ["D1-T1", "D1-T2"]


def test_the_strategy_distribution_says_how_many_animals_it_covers():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", strategy="direct", trial=1),
        tidy_row("CTL", "Dia_1", "1", strategy="serial", trial=2),
        tidy_row("CTL", "Dia_1", "2", strategy="serial", trial=1),
    )

    dist = strategy_distribution(df)

    assert set(dist["n_trials"]) == {3}
    assert set(dist["n_animals"]) == {2}


def test_an_animal_with_two_probes_counts_once():
    df = _frame(
        _probe_row("1", probe_offset=1, probe_score=2, probe_attempts=2),
        _probe_row("1", probe_offset=3, probe_score=4, probe_attempts=4),
        _probe_row("2", probe_offset=0, probe_score=1, probe_attempts=1),
    )

    score = probe_comparison(df).set_index("metric").loc["first_hole_score"]

    assert score["n"] == 2
    assert score["mean"] == pytest.approx((3.0 + 1.0) / 2)


# --- metrics versions: 8.1 summaries next to v2 ones -------------------------------------


def _mixed_frame() -> pd.DataFrame:
    return _frame(
        _probe_row("1", probe_offset=2, probe_score=3, probe_attempts=3),
        legacy_v1_row(_probe_row("2", probe_offset=4, probe_score=5, probe_attempts=5)),
        legacy_v1_row(tidy_row("CTL", "Dia_1", "3", probe_offset=1, probe_score=2)),
    )


def test_a_v1_summary_is_read_under_the_v2_names():
    df = _mixed_frame()
    assert "barnes_probe_first_hole_score" in df.columns

    score = probe_comparison(df).set_index("metric").loc["first_hole_score"]

    assert score["n"] == 2  # animal 1 (v2) and animal 2 (8.1, a probe)
    assert score["mean"] == pytest.approx(4.0)


def test_the_display_names_of_a_v1_summary_are_read_too():
    shown = DataTransformer().prepare_for_display(_mixed_frame())
    assert "Barnes Probe First Hole Score" in shown.columns

    by_group = probe_comparison(shown, group_col="Group", subject_col="Subject")
    score = by_group.set_index("metric").loc["first_hole_score"]

    assert score["n"] == 2


def test_a_report_mixing_metric_versions_says_so_everywhere():
    df = _mixed_frame()

    note = metrics_version_note(df)
    sheets = barnes_sheets(df)
    document = Document()
    render_barnes_aggregates(document, df)

    assert note is not None
    assert note.startswith("2 of 3 Barnes trials in this report were measured with version 1")
    # By identity, never by experiment id: an id repeats across the days.
    assert "update them: CTL / Dia_6 / 2, CTL / Dia_1 / 3." in note
    for metric in (
        "encounter latency",
        "distance to the encounter",
        "primary errors",
        "search strategy",
        "time in the target quadrant",
        "first hole",
        "trial span",
        "undetected time",
    ):
        assert metric in note
    assert sheets[VERSION_NOTES_SHEET].to_dict("records") == [
        {"topic": "metrics_version", "note": note}
    ]
    assert note in _text(document)


def test_a_report_of_version_one_only_says_so_too():
    df = _frame(legacy_v1_row(tidy_row("CTL", "Dia_1", "1")))

    note = metrics_version_note(df)

    assert note is not None
    assert note.startswith("The Barnes trials of this report were measured with version 1")


def test_a_current_version_report_has_no_version_note():
    df = _frame(tidy_row("CTL", "Dia_1", "1"), _probe_row("2", probe_score=3))

    assert metrics_version_note(df) is None
    assert VERSION_NOTES_SHEET not in barnes_sheets(df)
    assert metrics_version_note(pd.DataFrame({"group_id": ["A"]})) is None


def _v2(row: dict) -> dict:
    """``row`` as metrics version 2 wrote it: no entry at a recording cut."""
    return {**row, "barnes_metrics_version": 2}


CUT_CHANGE = (
    "In a trial of an older version, a recording that stopped before the ceiling with the rat "
    "still at the escape hole is censored at the ceiling; version 3 counts it as an entry, "
    "dated at the rat's arrival at the hole (entry source 'recording_cut')"
)


def test_a_report_with_version_two_trials_names_only_the_cut_change():
    df = _frame(_v2(tidy_row("CTL", "Dia_1", "1")), tidy_row("CTL", "Dia_1", "2"))

    note = metrics_version_note(df)

    assert note is not None
    assert note.startswith(
        "1 of 2 Barnes trials in this report were measured with version 2 of the Barnes "
        "metrics, the others with version 3."
    )
    assert CUT_CHANGE in note
    # Version 2 already had everything version 1 lacked: that list is not repeated.
    assert "version-1 trial" not in note
    assert note.endswith("update them: CTL / Dia_1 / 1.")


def test_a_report_of_version_two_only_says_so_too():
    note = metrics_version_note(_frame(_v2(tidy_row("CTL", "Dia_1", "1"))))

    assert note is not None
    assert note.startswith(
        "The Barnes trials of this report were measured with version 2 of the Barnes "
        "metrics; this version computes version 3."
    )


def test_a_report_mixing_versions_one_and_two_names_both_changes():
    v1 = legacy_v1_row(tidy_row("CTL", "Dia_1", "1"))
    v2 = _v2(tidy_row("CTL", "Dia_1", "2"))

    some = metrics_version_note(_frame(v1, v2, tidy_row("CTL", "Dia_1", "3")))
    every = metrics_version_note(_frame(v1, v2))

    assert some is not None and every is not None
    assert some.startswith(
        "2 of 3 Barnes trials in this report were measured with versions 1 (DRerio 8.1) "
        "and 2 of the Barnes metrics, the others with version 3."
    )
    assert every.startswith(
        "The Barnes trials of this report were measured with versions 1 (DRerio 8.1) and 2 "
        "of the Barnes metrics; this version computes version 3."
    )
    for note in (some, every):
        assert "These metrics of a version-1 trial differ from version 3" in note
        assert CUT_CHANGE in note


def test_a_version_one_note_names_the_cut_change_too():
    note = metrics_version_note(_frame(legacy_v1_row(tidy_row("CTL", "Dia_1", "1"))))

    assert note is not None
    assert CUT_CHANGE in note


def test_a_version_two_note_without_any_identity_says_older_version():
    row = _v2(tidy_row("CTL", "Dia_1", "1"))
    for column in ("group_id", "day", "subject", "experiment_id"):
        row.pop(column)

    note = metrics_version_note(_frame(row))

    assert note is not None
    assert note.endswith(
        "Regenerate the individual reports of the older-version videos to update them; this "
        "report cannot name them (their summaries have no group, day, subject or "
        "experiment id)."
    )


def test_only_computed_trials_count_for_the_version_note():
    failed_v1 = legacy_v1_row(tidy_row("CTL", "Dia_1", "1", status="unavailable"))
    replaced_v1 = {**legacy_v1_row(tidy_row("CTL", "Dia_1", "2")), "superseded_by": "new.mp4"}

    assert metrics_version_note(_frame(tidy_row("CTL", "Dia_1", "3"), failed_v1)) is None
    assert metrics_version_note(_frame(tidy_row("CTL", "Dia_1", "3"), replaced_v1)) is None


def test_a_v2_value_is_never_overwritten_by_a_v1_column():
    row = _probe_row("1", probe_offset=2, probe_score=3, probe_attempts=3)
    both = {**row, "barnes_probe_first_hole_score": 9}

    score = probe_comparison(_frame(both)).set_index("metric").loc["first_hole_score"]

    assert score["mean"] == pytest.approx(3.0)


def test_the_per_animal_table_lists_the_trial_and_the_first_hole_score():
    df = _frame(
        {**tidy_row("CTL", "Dia_1", "1", probe_score=4, trial=2), "animal": "R1"},
        {**tidy_row("CTL", "Dia_1", "1", probe_score=None), "animal": "R2", "trial": None},
    )
    document = Document()

    render_barnes_per_animal(document, df)

    table = document.tables[0]
    header = [c.text for c in table.rows[0].cells]
    assert header[:3] == ["Animal", "Trial", "Trial type"]
    assert header[7] == "First hole score"
    first, second = ([c.text for c in r.cells] for r in table.rows[1:])
    assert (first[1], first[7]) == ("2", "4")
    assert (second[1], second[7]) == ("N/A", "N/A")


def test_a_censored_flag_without_a_latency_is_not_a_censored_trial():
    """``n_censored`` counts trials whose latency IS the ceiling, never an empty cell."""
    frame = pd.DataFrame(
        [
            tidy_row("A", "Dia_1", "1", encounter=20.0),
            tidy_row("A", "Dia_1", "2", encounter=None, encounter_censored=True),
        ]
    )

    curves = learning_curves(frame)

    latency = curves[curves["metric"] == "encounter_latency_s"].iloc[0]
    assert (latency["n"], latency["n_trials"], latency["n_censored"]) == (1, 1, 0)


# --- round 1 of the hub review (TASK-089 S6) --------------------------------------------


def _from_entry(row: dict) -> dict:
    return {**row, "barnes_encounter_source": "entry"}


def test_the_curves_count_the_encounters_taken_from_the_entry():
    df = _frame(
        _from_entry(tidy_row("CTL", "Dia_1", "1", encounter=20.0)),
        tidy_row("CTL", "Dia_1", "2", encounter=30.0),
    )

    curves = learning_curves(df)
    document = Document()
    render_barnes_aggregates(document, df, with_figures=False)

    assert _curve(curves, "CTL", "Dia_1", "encounter_latency_s")["n_from_entry"] == 1
    # Only the encounter has a source: every other metric counts none.
    assert _curve(curves, "CTL", "Dia_1", "primary_errors")["n_from_entry"] == 0
    assert "[encounter from the entry: 1/2]" in _text(document)


def test_a_row_without_a_trial_is_left_out_of_the_session_curves_only_and_named():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=20.0, trial=1),
        tidy_row("CTL", "Dia_1", "2", encounter=40.0, trial=None) | {"trial": None},
    )

    by_day = _curve(learning_curves(df), "CTL", "Dia_1", "encounter_latency_s")
    by_session = trial_learning_curves(df)
    notes = dict(aggregate_notes(df))

    assert by_day["n"] == 2
    assert set(by_session.loc[by_session["metric"] == "encounter_latency_s", "n"]) == {1}
    assert notes["untrialed"] == (
        "These trials have no trial number, so they are left out of the learning curves "
        "by session; the learning curves by day include them: CTL / Dia_1 / 2."
    )
    assert barnes_sheets(df)[VERSION_NOTES_SHEET]["topic"].tolist() == ["untrialed"]


def test_a_project_without_trials_has_no_untrialed_note():
    df = _frame(tidy_row("CTL", "Dia_1", "1"), tidy_row("CTL", "Dia_1", "2"))

    assert aggregate_notes(df) == []


def test_two_spellings_of_one_day_are_one_session():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", encounter=20.0, trial=1),
        tidy_row("CTL", "Dia_01", "2", encounter=40.0, trial=1),
    )

    curves = trial_learning_curves(df)
    encounter = curves[curves["metric"] == "encounter_latency_s"]

    assert encounter["session"].tolist() == ["D1-T1"]
    assert encounter["n"].tolist() == [2]
    assert encounter["day"].tolist() == ["Dia_1"]


def test_a_barnes_failure_degrades_the_sheets_to_one_unavailable_line(monkeypatch):
    from zebtrack.analysis.reporters import barnes_aggregates

    def broken(*_args, **_kwargs):
        raise KeyError("barnes_encounter_latency_s")

    monkeypatch.setattr(barnes_aggregates, "learning_curves", broken)

    sheets = barnes_sheets(_frame(tidy_row("CTL", "Dia_1", "1")))

    assert list(sheets) == [VERSION_NOTES_SHEET]
    [record] = sheets[VERSION_NOTES_SHEET].to_dict("records")
    assert record["topic"] == "unavailable"
    assert record["note"].startswith("Barnes section unavailable: the Barnes aggregates could not")
    assert "(KeyError)" in record["note"]


def test_a_barnes_failure_degrades_the_word_section_to_one_unavailable_line(monkeypatch):
    from zebtrack.analysis.reporters import barnes_aggregates

    def broken(*_args, **_kwargs):
        raise TypeError("boolean value of NA is ambiguous")

    monkeypatch.setattr(barnes_aggregates, "strategy_distribution", broken)
    document = Document()

    written = render_barnes_aggregates(document, _frame(tidy_row("CTL", "Dia_1", "1")))

    paragraphs = [p.text for p in document.paragraphs]
    assert written is True
    assert paragraphs[0] == "Barnes Maze Results"
    assert paragraphs[1].startswith("Barnes section unavailable")
    # Every table is computed before any is written: nothing half-way.
    assert document.tables == []


def test_a_generic_frame_has_no_barnes_sheet():
    assert barnes_sheets(pd.DataFrame({"group_id": ["A"], "total_distance_cm": [1.0]})) == {}


def test_a_version_note_without_any_identity_says_so_in_a_sentence():
    row = legacy_v1_row(tidy_row("CTL", "Dia_1", "1"))
    for column in ("group_id", "day", "subject", "experiment_id"):
        row.pop(column)

    note = metrics_version_note(_frame(row))

    assert note is not None
    assert note.endswith(
        "Regenerate the individual reports of the version-1 videos to update them; this "
        "report cannot name them (their summaries have no group, day, subject or "
        "experiment id)."
    )


def test_a_version_note_names_a_trial_by_its_number():
    note = metrics_version_note(_frame(legacy_v1_row(tidy_row("CTL", "Dia_2", "4", trial=3))))

    assert note is not None
    assert "update them: CTL / Dia_2 / 4 / T3." in note


def test_the_strategy_figure_says_trials_and_animals():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", strategy="direct", trial=1),
        tidy_row("CTL", "Dia_1", "1", strategy="serial", trial=2),
    )

    figure = strategy_figure(strategy_distribution(df))

    assert figure is not None
    labels = [text.get_text() for text in figure.axes[0].texts]
    assert labels == ["trials: 2\nanimals: 1"]


# --- TASK-089 S8 review: trials of different visit rules -----------------------------


def test_a_report_mixing_visit_rules_says_so_everywhere():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1", visit_rule="bbox_cover"),
        tidy_row("CTL", "Dia_1", "2", visit_rule="head_point"),
        tidy_row("CTL", "Dia_1", "3", visit_rule="head_point"),
    )

    note = visit_rule_note(df)
    sheets = barnes_sheets(df)
    document = Document()
    render_barnes_aggregates(document, df)

    assert note is not None
    assert note.startswith(
        "The Barnes trials of this report were measured with different visit rules: "
        "bbox_cover (1), head_point (2)."
    )
    assert "not comparable" in note
    assert sheets[VERSION_NOTES_SHEET].to_dict("records") == [{"topic": "visit_rule", "note": note}]
    assert note in _text(document)
    assert ("visit_rule", note) in aggregate_notes(df)


def test_a_blank_rule_on_a_computed_trial_reads_as_bbox_cover():
    # A summary written before the rule existed: its column is blank (or absent).
    blank = tidy_row("CTL", "Dia_1", "1")
    assert blank["barnes_visit_rule"] is None
    head = tidy_row("CTL", "Dia_1", "2", visit_rule="head_point")
    v1 = legacy_v1_row(tidy_row("CTL", "Dia_1", "3"))
    v1.pop("barnes_visit_rule", None)

    mixed = visit_rule_note(_frame(blank, head))
    with_v1 = visit_rule_note(_frame(v1, head))
    no_column = visit_rule_note(_frame(v1, legacy_v1_row(tidy_row("CTL", "Dia_1", "4"))))

    assert mixed is not None and "bbox_cover (1), head_point (1)" in mixed
    assert with_v1 is not None and "bbox_cover (1), head_point (1)" in with_v1
    assert no_column is None
    assert visit_rule_note(_frame(blank, tidy_row("CTL", "Dia_1", "5", visit_rule=" "))) is None
    assert (
        visit_rule_note(_frame(blank, tidy_row("CTL", "Dia_1", "6", visit_rule="bbox_cover")))
        is None
    )


def test_only_computed_current_trials_count_for_the_rule_note():
    head = tidy_row("CTL", "Dia_1", "1", visit_rule="head_point")
    failed = tidy_row("CTL", "Dia_1", "2", status="unavailable")
    replaced = {**tidy_row("CTL", "Dia_1", "3"), "superseded_by": "new.mp4"}

    assert visit_rule_note(_frame(head, failed)) is None
    assert visit_rule_note(_frame(head, replaced)) is None
    assert visit_rule_note(pd.DataFrame({"group_id": ["A"]})) is None


def test_the_rule_note_reads_display_names():
    df = _frame(
        tidy_row("CTL", "Dia_1", "1"),
        tidy_row("CTL", "Dia_1", "2", visit_rule="head_point"),
    )
    shown = DataTransformer().prepare_for_display(df)
    assert "Barnes Visit Rule" in shown.columns

    note = visit_rule_note(shown)

    assert note is not None and "bbox_cover (1), head_point (1)" in note


def test_a_report_of_one_rule_and_an_old_version_has_only_the_version_note():
    df = _frame(
        legacy_v1_row(tidy_row("CTL", "Dia_1", "1")),
        tidy_row("CTL", "Dia_1", "2", visit_rule="bbox_cover"),
    )

    assert [topic for topic, _note in aggregate_notes(df)] == ["metrics_version"]
