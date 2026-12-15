"""The report aggregation choices of a trials project (TASK-089, CONTRACTS §5.2-§5.3).

A project with trials must not count a trial as an animal. Its reports gain
aggregation levels (per animal x day, group x day x trial, group x day, learning
curve, wide), and the user chooses which levels and statistics come out when the
project is created. Those choices are persisted as
``project_data["report_aggregation"]``; this module is the only reader
(:func:`resolve_report_aggregation`) and the only writer
(:func:`set_report_aggregation`) of that key.

The model and its persistence come first (S1). The pure statistics follow (S3):
``METRIC_DIRECTIONS`` for the ``best`` per-animal statistic, the per-animal value of
a set of trials (:func:`animal_value`, :func:`delta_last_first`) and the group
statistics over animals (:func:`describe_values`). The DataFrame levels that use
them live in ``analysis/reporters/trial_aggregates.py``.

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
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from typing import Any, Final, Literal, get_args

import structlog
from pydantic import BaseModel, ConfigDict

from zebtrack.core.services.trial_policy import trials_enabled

log = structlog.get_logger()

__all__ = [
    "AGGREGATION_KEY",
    "METRIC_DIRECTIONS",
    "AggregationLevel",
    "AnimalStatistic",
    "GroupStatistic",
    "MetricDirection",
    "ReportAggregation",
    "animal_value",
    "ci_label",
    "default_report_aggregation",
    "delta_last_first",
    "describe_values",
    "group_statistic_columns",
    "metric_direction",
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


# ---------------------------------------------------------------------------
# Statistics (S3, CONTRACTS §5.2-§5.4)
# ---------------------------------------------------------------------------

MetricDirection = Literal["lower", "higher"]

#: Which way is "better" for a metric, for the ``best`` per-animal statistic.
#: Confirmed by the user in S0 (Q2): latencies, errors and path lengths are better
#: LOW; time in the target quadrant is better HIGH. Keys are the internal summary
#: column names. A metric absent from this table has no direction: its ``best``
#: value stays empty and the report's notes say so. Generic ROI metrics
#: (``latency_to_<roi>_s``, ``time_in_<roi>_s``) are deliberately absent: whether
#: reaching an ROI sooner is better depends on what that ROI is.
#: The ``barnes_first_*`` / ``barnes_attempts_to_target`` / ``barnes_trial_path_*``
#: keys are the names Barnes metrics v2 gives the probe metrics (CONTRACTS §6, S6).
METRIC_DIRECTIONS: Final[Mapping[str, MetricDirection]] = {
    "barnes_encounter_latency_s": "lower",
    "barnes_entry_latency_s": "lower",
    "barnes_primary_errors": "lower",
    "barnes_total_errors": "lower",
    "barnes_perseverative_errors": "lower",
    "barnes_primary_path_cm": "lower",
    "barnes_entry_path_cm": "lower",
    "barnes_probe_first_error_latency_s": "lower",
    "barnes_first_error_latency_s": "lower",
    # Holes visited before the target (CONTRACTS §1): fewer is better.
    "barnes_probe_attempts_to_target": "lower",
    "barnes_attempts_to_target": "lower",
    # ``min(|offset| + 1, cap)``: 1 is the target itself.
    "barnes_probe_first_hole_score": "lower",
    "barnes_first_hole_score": "lower",
    "barnes_trial_path_length_cm": "lower",
    "barnes_target_quadrant_time_s": "higher",
    "barnes_target_quadrant_pct": "higher",
}


def metric_direction(metric: str) -> MetricDirection | None:
    """The direction of ``metric`` (internal column name), or ``None`` when it has none."""
    return METRIC_DIRECTIONS.get(metric)


def _finite(values: Iterable[object]) -> list[float]:
    """The finite numbers among ``values``; text, ``None``, NaN and booleans are dropped."""
    kept: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            continue
        number = float(value)
        if math.isfinite(number):
            kept.append(number)
    return kept


def _quantile(ordered: list[float], q: float) -> float:
    """Linear-interpolation quantile (pandas/numpy default) of an ordered list."""
    position = (len(ordered) - 1) * q
    low = math.floor(position)
    high = math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _ordered_trials(values_by_trial: Sequence[tuple[float, object]]) -> list[tuple[float, float]]:
    """One ``(trial, value)`` per trial with a finite value, in trial-number order.

    A trial number given twice (the same trial recorded in two videos) is ONE
    trial valued the mean of its recordings: otherwise ``first`` would be whichever
    video came first and ``mean`` would weigh that trial double. ``inf`` marks a
    trial without a number; those stay one per row, since nothing says two of them
    are the same trial.
    """
    numbered: dict[float, list[float]] = {}
    unnumbered: list[tuple[float, float]] = []
    for trial, value in values_by_trial:
        finite = _finite([value])
        if not finite:
            continue
        number = float(trial)
        if math.isfinite(number):
            numbered.setdefault(number, []).append(finite[0])
        else:
            unnumbered.append((number, finite[0]))
    kept = [(number, sum(values) / len(values)) for number, values in numbered.items()]
    return sorted(kept, key=lambda pair: pair[0]) + unnumbered


def animal_value(
    values_by_trial: Sequence[tuple[float, object]],
    statistic: AnimalStatistic,
    direction: MetricDirection | None,
) -> float:
    """One animal's value from its trials, by the chosen per-animal statistic.

    ``values_by_trial`` pairs a trial number with that trial's value; ``first`` and
    ``last`` follow the trial NUMBER, not the row order. A missing value is not a
    trial (it is skipped). ``best`` needs a direction: without one the result is
    NaN, never a guess. NaN when no trial has a value.
    """
    trials = _ordered_trials(values_by_trial)
    if not trials:
        return math.nan
    values = [value for _trial, value in trials]
    if statistic == "mean":
        return sum(values) / len(values)
    if statistic == "median":
        return _quantile(sorted(values), 0.5)
    if statistic == "first":
        return values[0]
    if statistic == "last":
        return values[-1]
    if direction == "lower":
        return min(values)
    if direction == "higher":
        return max(values)
    return math.nan


def delta_last_first(values_by_trial: Sequence[tuple[float, object]]) -> float:
    """Last trial minus first trial (by trial number); NaN with fewer than two values."""
    trials = _ordered_trials(values_by_trial)
    if len(trials) < 2:
        return math.nan
    return trials[-1][1] - trials[0][1]


def ci_label(ci_level: float) -> str:
    """Column token of an interval at ``ci_level``: 0.95 -> ``ci95``, 0.9 -> ``ci90``.

    The token names the level actually computed, so a project that chose 90 % never
    gets a column that says 95.
    """
    percent = ci_level * 100
    rounded = round(percent)
    if math.isclose(percent, rounded, abs_tol=1e-9):
        return f"ci{rounded}"
    return "ci" + f"{percent:g}".replace(".", "_")


def group_statistic_columns(
    statistics: Sequence[GroupStatistic], ci_level: float
) -> tuple[str, ...]:
    """The column suffixes :func:`describe_values` returns, in the chosen order.

    ``ci95`` expands to ``<label>_low`` / ``<label>_high`` (:func:`ci_label`).
    """
    suffixes: list[str] = []
    for statistic in statistics:
        if statistic == "ci95":
            label = ci_label(ci_level)
            suffixes.extend((f"{label}_low", f"{label}_high"))
        else:
            suffixes.append(statistic)
    return tuple(suffixes)


def describe_values(
    values: Iterable[object],
    statistics: Sequence[GroupStatistic],
    ci_level: float = DEFAULT_CI_LEVEL,
) -> dict[str, float]:
    """The chosen group statistics of ``values`` (one value per ANIMAL).

    ``sd`` and ``sem`` are sample statistics (ddof = 1); ``iqr`` is Q3 - Q1 with
    linear interpolation; ``ci95`` is the t-based interval of the mean at
    ``ci_level`` (``scipy.stats.t``). With n < 2 the spread statistics and the
    interval are NaN (an empty cell), never zero; ``n`` counts the finite values.
    Keys follow :func:`group_statistic_columns`.
    """
    data = _finite(values)
    n = len(data)
    ordered = sorted(data)
    mean = sum(data) / n if n else math.nan
    sd = math.sqrt(sum((value - mean) ** 2 for value in data) / (n - 1)) if n >= 2 else math.nan
    sem = sd / math.sqrt(n) if n >= 2 else math.nan
    out: dict[str, float] = {}
    for statistic in statistics:
        if statistic == "mean":
            out["mean"] = mean
        elif statistic == "sd":
            out["sd"] = sd
        elif statistic == "sem":
            out["sem"] = sem
        elif statistic == "median":
            out["median"] = _quantile(ordered, 0.5) if n else math.nan
        elif statistic == "iqr":
            out["iqr"] = _quantile(ordered, 0.75) - _quantile(ordered, 0.25) if n else math.nan
        elif statistic == "min":
            out["min"] = ordered[0] if n else math.nan
        elif statistic == "max":
            out["max"] = ordered[-1] if n else math.nan
        elif statistic == "n":
            out["n"] = float(n)
        else:  # ci95
            label = ci_label(ci_level)
            low = high = math.nan
            if n >= 2:
                from scipy.stats import t as student_t

                half = float(student_t.ppf((1 + ci_level) / 2, n - 1)) * sem
                low, high = mean - half, mean + half
            out[f"{label}_low"] = low
            out[f"{label}_high"] = high
    return out
