"""Contract tests of ``analysis/aggregation_policy.py`` (TASK-089, CONTRACTS §5.2-§5.3).

The model and its persistence: defaults are "everything on", a corrupt field takes
its default with a warning (never raises), unknown levels and statistics are
dropped with a warning, ``enabled`` follows ``trials_enabled`` and is never
persisted, and what the writer stores the reader reads back unchanged.
"""

from __future__ import annotations

import copy
import json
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
