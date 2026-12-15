"""Contract tests of ``analysis/aggregation_policy.py`` (TASK-089, CONTRACTS §5.2-§5.3).

The model and its persistence: defaults are "everything on", a corrupt field takes
its default with a warning (never raises), unknown levels and statistics are
dropped with a warning, ``enabled`` follows ``trials_enabled`` and is never
persisted, and what the writer stores the reader reads back unchanged.
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import MutableMapping
from typing import Any

import pydantic
import pytest
import structlog.testing

from zebtrack.analysis import aggregation_policy as ap

TRIALS = {"_wizard_metadata": {"custom_regex_patterns": {"trial_pattern": r"-(\d+)\.\w+$"}}}
ALL_LEVELS = frozenset(
    {"raw", "per_animal_day", "group_day_trial", "group_day", "learning_curve", "wide"}
)
ALL_GROUP_STATS = ("mean", "sd", "sem", "median", "iqr", "min", "max", "ci95", "n")


def _with(raw: Any) -> dict[str, Any]:
    return {**copy.deepcopy(TRIALS), "report_aggregation": raw}


def _events(logs: list[MutableMapping[str, Any]]) -> list[str]:
    return [entry["event"] for entry in logs]


def test_default_is_everything_on_and_disabled() -> None:
    default = ap.default_report_aggregation()
    assert default.enabled is False
    assert default.levels == ALL_LEVELS
    assert default.per_animal_statistic == "mean"
    assert default.delta_last_first is True
    assert default.group_statistics == ALL_GROUP_STATS
    assert default.ci_level == 0.95


@pytest.mark.parametrize("project", [None, {}, {"project_type": "pre-recorded"}])
def test_a_project_without_trials_is_the_disabled_default(project: Any) -> None:
    assert ap.resolve_report_aggregation(project) == ap.default_report_aggregation()


def test_a_trials_project_without_choices_is_enabled_with_every_level() -> None:
    resolved = ap.resolve_report_aggregation(TRIALS)
    assert resolved.enabled is True
    assert resolved.levels == ALL_LEVELS
    assert resolved.group_statistics == ALL_GROUP_STATS


def test_enabled_follows_trials_not_what_is_stored() -> None:
    choices = {"levels": {"wide": False}}
    assert ap.resolve_report_aggregation({"report_aggregation": choices}).enabled is False
    assert ap.resolve_report_aggregation(
        {"trials_per_day": 3, "report_aggregation": choices}
    ).enabled


def test_choices_are_read() -> None:
    resolved = ap.resolve_report_aggregation(
        _with(
            {
                "version": 1,
                "levels": {"wide": False, "learning_curve": False},
                "per_animal_statistic": "best",
                "delta_last_first": False,
                "group_statistics": ["n", "mean", "ci95"],
                "ci_level": 0.9,
            }
        )
    )
    assert resolved.levels == ALL_LEVELS - {"wide", "learning_curve"}
    assert resolved.per_animal_statistic == "best"
    assert resolved.delta_last_first is False
    assert resolved.group_statistics == ("n", "mean", "ci95")
    assert resolved.ci_level == 0.9


@pytest.mark.parametrize("statistic", ["mean", "median", "best", "first", "last"])
def test_every_per_animal_statistic_is_accepted(statistic: str) -> None:
    resolved = ap.resolve_report_aggregation(_with({"per_animal_statistic": statistic}))
    assert resolved.per_animal_statistic == statistic


def test_an_empty_group_statistics_list_is_a_choice_with_a_warning() -> None:
    """Hub review #11: kept (the user chose it), but a report with no group statistic
    is worth a warning."""
    with structlog.testing.capture_logs() as logs:
        resolved = ap.resolve_report_aggregation(_with({"group_statistics": []}))
    assert resolved.group_statistics == ()
    assert [(e["event"], e["log_level"]) for e in logs] == [
        ("aggregation_policy.group_statistics.empty", "warning")
    ]


def test_duplicate_group_statistics_are_kept_once_in_order() -> None:
    resolved = ap.resolve_report_aggregation(_with({"group_statistics": ["sd", "mean", "sd"]}))
    assert resolved.group_statistics == ("sd", "mean")


@pytest.mark.parametrize(
    ("raw", "field", "event"),
    [
        ({"per_animal_statistic": "mode"}, "per_animal_statistic", "per_animal_statistic.invalid"),
        ({"per_animal_statistic": 1}, "per_animal_statistic", "per_animal_statistic.invalid"),
        ({"delta_last_first": "yes"}, "delta_last_first", "delta_last_first.invalid"),
        ({"delta_last_first": 1}, "delta_last_first", "delta_last_first.invalid"),
        ({"delta_last_first": "no"}, "delta_last_first", "delta_last_first.invalid"),
        ({"group_statistics": "mean"}, "group_statistics", "group_statistics.invalid"),
        ({"group_statistics": {"mean": True}}, "group_statistics", "group_statistics.invalid"),
        ({"ci_level": 1.0}, "ci_level", "ci_level.invalid"),
        ({"ci_level": 0}, "ci_level", "ci_level.invalid"),
        ({"ci_level": "0.9"}, "ci_level", "ci_level.invalid"),
        ({"ci_level": True}, "ci_level", "ci_level.invalid"),
        ({"ci_level": float("nan")}, "ci_level", "ci_level.invalid"),
        ({"levels": ["raw"]}, "levels", "levels.invalid"),
    ],
)
def test_a_corrupt_field_takes_its_default_with_a_warning(
    raw: dict[str, Any], field: str, event: str
) -> None:
    with structlog.testing.capture_logs() as logs:
        resolved = ap.resolve_report_aggregation(_with(raw))
    default = ap.default_report_aggregation()
    assert getattr(resolved, field) == getattr(default, field)
    assert _events(logs) == [f"aggregation_policy.{event}"]
    assert logs[0]["log_level"] == "warning"


def test_a_level_flag_that_is_not_a_bool_is_on_with_a_warning() -> None:
    with structlog.testing.capture_logs() as logs:
        resolved = ap.resolve_report_aggregation(_with({"levels": {"wide": "no", "raw": False}}))
    assert resolved.levels == ALL_LEVELS - {"raw"}
    assert _events(logs) == ["aggregation_policy.levels.wide.invalid"]


def test_unknown_levels_statistics_and_keys_are_dropped_with_a_warning() -> None:
    with structlog.testing.capture_logs() as logs:
        resolved = ap.resolve_report_aggregation(
            _with(
                {
                    "levels": {"per_trial": True, "wide": False},
                    "group_statistics": ["mean", "variance"],
                    "colour": "red",
                }
            )
        )
    assert resolved.levels == ALL_LEVELS - {"wide"}
    assert resolved.group_statistics == ("mean",)
    assert set(_events(logs)) == {
        "aggregation_policy.keys.unknown",
        "aggregation_policy.levels.unknown",
        "aggregation_policy.group_statistics.unknown",
    }


def test_group_statistics_all_unknown_is_corrupt_not_empty() -> None:
    resolved = ap.resolve_report_aggregation(_with({"group_statistics": ["variance", 3]}))
    assert resolved.group_statistics == ALL_GROUP_STATS


@pytest.mark.parametrize("raw", ["everything", 3, ["raw"]])
def test_a_report_aggregation_that_is_not_a_dict_is_the_default(raw: Any) -> None:
    with structlog.testing.capture_logs() as logs:
        resolved = ap.resolve_report_aggregation(_with(raw))
    assert resolved == ap.default_report_aggregation().model_copy(update={"enabled": True})
    assert _events(logs) == ["aggregation_policy.report_aggregation.invalid"]


@pytest.mark.parametrize("version", [2, 0, "1", None, True])
def test_an_unknown_version_falls_back_to_the_defaults_with_a_warning(version: object) -> None:
    """Hub review #11: a future version may mean something else by the same fields,
    so none of them is trusted."""
    project = _with({"version": version, "ci_level": 0.8, "group_statistics": ["n"]})
    with structlog.testing.capture_logs() as logs:
        resolved = ap.resolve_report_aggregation(project)
    assert resolved == ap.default_report_aggregation().model_copy(
        update={"enabled": resolved.enabled}
    )
    assert _events(logs) == ["aggregation_policy.version.unknown"]


def test_a_missing_version_is_the_current_one() -> None:
    with structlog.testing.capture_logs() as logs:
        resolved = ap.resolve_report_aggregation(_with({"ci_level": 0.8}))
    assert resolved.ci_level == 0.8
    assert logs == []


def test_resolving_never_writes() -> None:
    project = _with({"levels": {"wide": False}, "bogus": 1})
    before = copy.deepcopy(project)
    ap.resolve_report_aggregation(project)
    assert project == before


def test_the_writer_stores_every_field_except_enabled() -> None:
    project: dict[str, Any] = copy.deepcopy(TRIALS)
    ap.set_report_aggregation(project, ap.default_report_aggregation())
    assert project["report_aggregation"] == {
        "version": 1,
        "levels": {
            "raw": True,
            "per_animal_day": True,
            "group_day_trial": True,
            "group_day": True,
            "learning_curve": True,
            "wide": True,
        },
        "per_animal_statistic": "mean",
        "delta_last_first": True,
        "group_statistics": list(ALL_GROUP_STATS),
        "ci_level": 0.95,
    }
    json.dumps(project)  # persisted as JSON


def test_what_is_written_is_read_back() -> None:
    chosen = ap.ReportAggregation(
        enabled=True,
        levels=frozenset({"raw", "group_day"}),
        per_animal_statistic="last",
        delta_last_first=False,
        group_statistics=("median", "iqr", "n"),
        ci_level=0.99,
    )
    project: dict[str, Any] = copy.deepcopy(TRIALS)
    ap.set_report_aggregation(project, chosen)
    round_trip = json.loads(json.dumps(project))
    with structlog.testing.capture_logs() as logs:
        assert ap.resolve_report_aggregation(round_trip) == chosen
    assert logs == []


def test_the_model_is_frozen_and_strict() -> None:
    default = ap.default_report_aggregation()
    with pytest.raises(pydantic.ValidationError):
        default.ci_level = 0.5  # type: ignore[misc]
    with pytest.raises(pydantic.ValidationError):
        ap.ReportAggregation(**default.model_dump(), colour="red")  # type: ignore[call-arg]
    with pytest.raises(pydantic.ValidationError):
        ap.ReportAggregation(**{**default.model_dump(), "per_animal_statistic": "mode"})


# --- statistics (S3): hand-computed values ----------------------------------------
#
# [1, 2, 3]: mean 2, sample SD 1, SEM 1/sqrt(3) = 0.577350, median 2, Q1 1.5 and Q3
# 2.5 (linear interpolation) so IQR 1, t(0.975, df=2) = 4.302653 so the 95 % CI is
# 2 -/+ 2.484138; t(0.95, df=2) = 2.919986 so the 90 % CI is 2 -/+ 1.685854.


def test_describe_values_matches_the_hand_computation() -> None:
    stats = ap.describe_values([3, 1, 2], ap.GROUP_STATISTICS)
    assert list(stats) == [
        "mean", "sd", "sem", "median", "iqr", "min", "max", "ci95_low", "ci95_high", "n"
    ]  # fmt: skip
    assert stats["mean"] == pytest.approx(2.0)
    assert stats["sd"] == pytest.approx(1.0)
    assert stats["sem"] == pytest.approx(0.5773503, rel=1e-6)
    assert stats["median"] == pytest.approx(2.0)
    assert stats["iqr"] == pytest.approx(1.0)
    assert (stats["min"], stats["max"], stats["n"]) == (1.0, 3.0, 3.0)
    assert stats["ci95_low"] == pytest.approx(2 - 2.4841377, rel=1e-6)
    assert stats["ci95_high"] == pytest.approx(2 + 2.4841377, rel=1e-6)


def test_the_interval_follows_the_chosen_level_and_names_it() -> None:
    stats = ap.describe_values([1, 2, 3], ("ci95",), ci_level=0.9)
    assert set(stats) == {"ci90_low", "ci90_high"}
    assert stats["ci90_low"] == pytest.approx(2 - 1.6858545, rel=1e-6)
    assert stats["ci90_high"] == pytest.approx(2 + 1.6858545, rel=1e-6)
    assert ap.ci_label(0.95) == "ci95"
    assert ap.ci_label(0.975) == "ci97_5"
    assert ap.group_statistic_columns(("n", "ci95", "mean"), 0.9) == (
        "n",
        "ci90_low",
        "ci90_high",
        "mean",
    )


def test_one_animal_has_no_spread_and_no_interval() -> None:
    """n < 2: SD, SEM and the CI are EMPTY (NaN), never zero; the rest is defined."""
    stats = ap.describe_values([5.0], ap.GROUP_STATISTICS)
    assert stats["mean"] == stats["median"] == stats["min"] == stats["max"] == 5.0
    assert stats["iqr"] == 0.0
    assert stats["n"] == 1.0
    for key in ("sd", "sem", "ci95_low", "ci95_high"):
        assert math.isnan(stats[key]), key


def test_no_value_at_all_is_n_zero_and_empty_cells() -> None:
    stats = ap.describe_values([], ap.GROUP_STATISTICS)
    assert stats["n"] == 0.0
    for key in ("mean", "sd", "sem", "median", "iqr", "min", "max", "ci95_low"):
        assert math.isnan(stats[key]), key


def test_only_finite_numbers_are_values() -> None:
    """None, NaN, inf, text and booleans are not a measurement of an animal."""
    stats = ap.describe_values([1, None, math.nan, math.inf, "7", True, 3], ("mean", "n"))
    assert stats == {"mean": 2.0, "n": 2.0}


def test_two_values_have_the_t_interval_with_one_degree_of_freedom() -> None:
    # [1, 3]: mean 2, SD sqrt(2), SEM 1, t(0.975, 1) = 12.706205.
    stats = ap.describe_values([1, 3], ("ci95",))
    assert stats["ci95_low"] == pytest.approx(2 - 12.7062047, rel=1e-6)
    assert stats["ci95_high"] == pytest.approx(2 + 12.7062047, rel=1e-6)


TRIALS_OF_ONE_ANIMAL = [(3, 30.0), (1, 10.0), (2, 50.0)]  # rows out of trial order


@pytest.mark.parametrize(
    ("statistic", "direction", "expected"),
    [
        ("mean", None, 30.0),
        ("median", None, 30.0),
        ("first", None, 10.0),  # trial 1, although it is the second row
        ("last", None, 30.0),  # trial 3, although it is the first row
        ("best", "lower", 10.0),
        ("best", "higher", 50.0),
    ],
)
def test_animal_value_per_statistic(statistic: Any, direction: Any, expected: float) -> None:
    assert ap.animal_value(TRIALS_OF_ONE_ANIMAL, statistic, direction) == expected


def test_best_without_a_direction_is_empty_never_a_guess() -> None:
    assert math.isnan(ap.animal_value(TRIALS_OF_ONE_ANIMAL, "best", None))


def test_a_missing_trial_value_is_not_a_trial() -> None:
    values = [(1, math.nan), (2, 20.0), (3, None), (4, 40.0)]
    assert ap.animal_value(values, "first", None) == 20.0
    assert ap.animal_value(values, "last", None) == 40.0
    assert ap.animal_value(values, "mean", None) == 30.0
    assert ap.delta_last_first(values) == 20.0
    assert math.isnan(ap.animal_value([(1, None)], "mean", None))


def test_median_of_an_even_count_interpolates() -> None:
    assert ap.animal_value([(1, 1.0), (2, 2.0), (3, 4.0), (4, 10.0)], "median", None) == 3.0


def test_delta_last_first_follows_the_trial_number() -> None:
    assert ap.delta_last_first(TRIALS_OF_ONE_ANIMAL) == 20.0  # 30 (T3) - 10 (T1)
    assert math.isnan(ap.delta_last_first([(1, 5.0)]))
    assert math.isnan(ap.delta_last_first([]))


def test_a_trial_number_given_twice_is_one_trial_their_mean() -> None:
    """T1 = 10 and 20 is one trial valued 15: the trials are 15 and 30."""
    values = [(1, 10.0), (1, 20.0), (2, 30.0)]
    assert ap.animal_value(values, "mean", None) == 22.5
    assert ap.animal_value(values, "median", None) == 22.5
    assert ap.animal_value(values, "first", None) == 15.0
    assert ap.animal_value(values, "best", "lower") == 15.0
    assert ap.delta_last_first(values) == 15.0
    # A missing value is not a recording of the trial: T1 stays 20.
    assert ap.animal_value([(1, math.nan), (1, 20.0), (2, 30.0)], "first", None) == 20.0


def test_unnumbered_trials_stay_one_per_row() -> None:
    """``inf`` marks a trial without a number: two of them are two trials, never one."""
    values = [(math.inf, 10.0), (math.inf, 20.0), (2, 60.0)]
    assert ap.animal_value(values, "mean", None) == 30.0
    assert ap.animal_value(values, "last", None) == 20.0


def test_metric_directions_are_the_ones_the_user_confirmed() -> None:
    """S0, Q2: latencies, errors, path lengths lower; target-quadrant time higher."""
    assert ap.metric_direction("barnes_entry_latency_s") == "lower"
    assert ap.metric_direction("barnes_encounter_latency_s") == "lower"
    assert ap.metric_direction("barnes_primary_errors") == "lower"
    assert ap.metric_direction("barnes_primary_path_cm") == "lower"
    assert ap.metric_direction("barnes_probe_first_hole_score") == "lower"
    assert ap.metric_direction("barnes_target_quadrant_pct") == "higher"
    assert ap.metric_direction("barnes_target_quadrant_time_s") == "higher"
    # A generic metric has no "better" side: the report never picks one.
    assert ap.metric_direction("total_distance_cm") is None
    assert ap.metric_direction("latency_to_Meio_s") is None
    assert set(ap.METRIC_DIRECTIONS.values()) == {"lower", "higher"}
