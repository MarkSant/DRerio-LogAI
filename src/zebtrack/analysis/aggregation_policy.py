"""The report aggregation choices of a trials project (TASK-089, CONTRACTS §5.2-§5.3).

A project with trials must not count a trial as an animal. Its reports gain
aggregation levels (per animal x day, group x day x trial, group x day, learning
curve, wide), and the user chooses which levels and statistics come out when the
project is created. Those choices are persisted as
``project_data["report_aggregation"]``; this module is the only reader
(:func:`resolve_report_aggregation`) and the only writer
(:func:`set_report_aggregation`) of that key.

This module holds the model and its persistence only. The statistics themselves,
and ``METRIC_DIRECTIONS`` for the ``best`` per-animal statistic, belong to the
report stage (S3).

Every field is optional and defaults to "everything on". A corrupt value degrades
to that field's default with a ``aggregation_policy.<field>.invalid`` warning;
unknown levels, statistics or keys are dropped with a warning. Nothing here
raises on project data, like ``session_duration_resolver``.

``enabled`` is not persisted: it is ``trial_policy.trials_enabled(project_data)``,
so a project without trials never aggregates, whatever it stores.
"""

from __future__ import annotations

import math
import numbers
from collections.abc import Mapping, MutableMapping
from typing import Any, Final, Literal, get_args

import structlog
from pydantic import BaseModel, ConfigDict

from zebtrack.core.services.trial_policy import trials_enabled

log = structlog.get_logger()

__all__ = [
    "AGGREGATION_KEY",
    "AggregationLevel",
    "AnimalStatistic",
    "GroupStatistic",
    "ReportAggregation",
    "default_report_aggregation",
    "resolve_report_aggregation",
    "set_report_aggregation",
]

AGGREGATION_KEY: Final = "report_aggregation"
AGGREGATION_VERSION: Final = 1

AggregationLevel = Literal[
    "raw", "per_animal_day", "group_day_trial", "group_day", "learning_curve", "wide"
]
AnimalStatistic = Literal["mean", "median", "best", "first", "last"]
GroupStatistic = Literal["mean", "sd", "sem", "median", "iqr", "min", "max", "ci95", "n"]

#: Persistence order of the levels and of the default group statistics.
AGGREGATION_LEVELS: Final[tuple[AggregationLevel, ...]] = get_args(AggregationLevel)
ANIMAL_STATISTICS: Final[tuple[AnimalStatistic, ...]] = get_args(AnimalStatistic)
GROUP_STATISTICS: Final[tuple[GroupStatistic, ...]] = get_args(GroupStatistic)

DEFAULT_ANIMAL_STATISTIC: Final[AnimalStatistic] = "mean"
DEFAULT_DELTA_LAST_FIRST: Final = True
DEFAULT_CI_LEVEL: Final = 0.95

_KNOWN_KEYS: Final = frozenset(
    {
        "version",
        "levels",
        "per_animal_statistic",
        "delta_last_first",
        "group_statistics",
        "ci_level",
    }
)


class ReportAggregation(BaseModel):
    """The resolved aggregation choices. Frozen; build one with the resolver."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool
    levels: frozenset[AggregationLevel]
    per_animal_statistic: AnimalStatistic
    delta_last_first: bool
    group_statistics: tuple[GroupStatistic, ...]
    ci_level: float


def default_report_aggregation() -> ReportAggregation:
    """Everything on; ``enabled`` is ``False`` because no project means no trials."""
    return ReportAggregation(
        enabled=False,
        levels=frozenset(AGGREGATION_LEVELS),
        per_animal_statistic=DEFAULT_ANIMAL_STATISTIC,
        delta_last_first=DEFAULT_DELTA_LAST_FIRST,
        group_statistics=GROUP_STATISTICS,
        ci_level=DEFAULT_CI_LEVEL,
    )


def _invalid(field: str, value: object) -> None:
    log.warning(f"aggregation_policy.{field}.invalid", value=repr(value))


def _levels(raw: object) -> frozenset[AggregationLevel]:
    if raw is None:
        return frozenset(AGGREGATION_LEVELS)
    if not isinstance(raw, Mapping):
        _invalid("levels", raw)
        return frozenset(AGGREGATION_LEVELS)
    unknown = sorted(str(name) for name in raw if name not in AGGREGATION_LEVELS)
    if unknown:
        log.warning("aggregation_policy.levels.unknown", levels=unknown)
    chosen: set[AggregationLevel] = set()
    for level in AGGREGATION_LEVELS:
        flag = raw.get(level, True)
        if not isinstance(flag, bool):
            _invalid(f"levels.{level}", flag)
            flag = True
        if flag:
            chosen.add(level)
    return frozenset(chosen)


def _animal_statistic(raw: object) -> AnimalStatistic:
    if raw is None:
        return DEFAULT_ANIMAL_STATISTIC
    for statistic in ANIMAL_STATISTICS:
        if raw == statistic:
            return statistic
    _invalid("per_animal_statistic", raw)
    return DEFAULT_ANIMAL_STATISTIC


def _delta_last_first(raw: object) -> bool:
    if raw is None:
        return DEFAULT_DELTA_LAST_FIRST
    if isinstance(raw, bool):
        return raw
    _invalid("delta_last_first", raw)
    return DEFAULT_DELTA_LAST_FIRST


def _group_statistics(raw: object) -> tuple[GroupStatistic, ...]:
    if raw is None:
        return GROUP_STATISTICS
    if isinstance(raw, str) or not isinstance(raw, list | tuple):
        _invalid("group_statistics", raw)
        return GROUP_STATISTICS
    chosen: list[GroupStatistic] = []
    unknown: list[str] = []
    for item in raw:
        known = next((s for s in GROUP_STATISTICS if item == s), None)
        if known is None:
            unknown.append(repr(item))
        elif known not in chosen:
            chosen.append(known)
    if unknown:
        log.warning("aggregation_policy.group_statistics.unknown", statistics=unknown)
        if not chosen:
            # Every entry was garbage: that is a corrupt value, not a choice of none.
            return GROUP_STATISTICS
    if not chosen:
        # An explicit empty list is the user's choice, kept; but the reports will
        # show no group statistic at all, which is worth saying.
        log.warning("aggregation_policy.group_statistics.empty")
    return tuple(chosen)


def _ci_level(raw: object) -> float:
    if raw is None:
        return DEFAULT_CI_LEVEL
    if isinstance(raw, numbers.Real) and not isinstance(raw, bool):
        level = float(raw)
        if math.isfinite(level) and 0.0 < level < 1.0:
            return level
    _invalid("ci_level", raw)
    return DEFAULT_CI_LEVEL


def resolve_report_aggregation(project_data: Mapping[str, Any] | None) -> ReportAggregation:
    """The only reader of ``project_data["report_aggregation"]``.

    ``enabled`` is ``trial_policy.trials_enabled(project_data)``. Never raises on
    project data: a corrupt field takes its default, with a warning, and a
    ``version`` this code does not know gives the defaults for every field.
    """
    enabled = trials_enabled(project_data)
    raw: object = project_data.get(AGGREGATION_KEY) if isinstance(project_data, Mapping) else None
    if raw is None:
        return default_report_aggregation().model_copy(update={"enabled": enabled})
    if not isinstance(raw, Mapping):
        _invalid("report_aggregation", raw)
        return default_report_aggregation().model_copy(update={"enabled": enabled})

    version = raw.get("version", AGGREGATION_VERSION)
    if version != AGGREGATION_VERSION or isinstance(version, bool):
        # A version this code does not know may mean something else by the same
        # fields (a future one, written by a newer app): none of them is trusted.
        log.warning("aggregation_policy.version.unknown", version=repr(version))
        return default_report_aggregation().model_copy(update={"enabled": enabled})
    unknown = sorted(str(key) for key in raw if key not in _KNOWN_KEYS)
    if unknown:
        log.warning("aggregation_policy.keys.unknown", keys=unknown)

    return ReportAggregation(
        enabled=enabled,
        levels=_levels(raw.get("levels")),
        per_animal_statistic=_animal_statistic(raw.get("per_animal_statistic")),
        delta_last_first=_delta_last_first(raw.get("delta_last_first")),
        group_statistics=_group_statistics(raw.get("group_statistics")),
        ci_level=_ci_level(raw.get("ci_level")),
    )


def set_report_aggregation(
    project_data: MutableMapping[str, Any], value: ReportAggregation
) -> None:
    """The only writer (the wizard, S2). Serialises every field except ``enabled``."""
    project_data[AGGREGATION_KEY] = {
        "version": AGGREGATION_VERSION,
        "levels": {level: level in value.levels for level in AGGREGATION_LEVELS},
        "per_animal_statistic": value.per_animal_statistic,
        "delta_last_first": value.delta_last_first,
        "group_statistics": list(value.group_statistics),
        "ci_level": value.ci_level,
    }
