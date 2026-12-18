"""Aggregation levels of a trials project (TASK-089, CONTRACTS §5.4).

A project with trials records each animal several times a day. Counting every
trial as an animal is pseudo-replication: the n of a group triples and its SD is
a spread of trials, not of animals. This module turns the unified table (one row
per video, i.e. per trial) into the levels the user chose at project creation
(``aggregation_policy.resolve_report_aggregation``):

========================  =================  ========================================
Level                     Sheet              Rows
========================  =================  ========================================
raw                       ``Data`` (exists)  one per video / trial, with ``trial``
per animal x day          ``animal_day``     one per (group, subject, day)
group x day x trial       ``group_day_trial`` one per (group, day, trial)
group x day               ``group_day``      one per (group, day), FROM ``animal_day``
learning curve            ``learning_curve`` one per (group, session ``D1-T1`` ...)
wide per animal           ``wide_by_animal`` one per (group, subject), ``<m>_D<d>_T<t>``
========================  =================  ========================================

**n is the number of distinct animals, (group, subject), everywhere.** Two videos
of one animal in one cell (a duplicated trial) are averaged into that animal's
value first. A row whose group or subject is missing or ``N/A`` is never merged
with another one: it is its own animal, and the notes say so (multi-aquarium rows
without a design, INVENTORY B1).

Column names are persistence tokens (CONTRACTS §8), never translated: the identity
columns keep their internal names (``group_id``, ``subject``, ``day``, ``trial``),
a metric keeps its summary name, and the derived columns are
``<metric>_<statistic>``, ``<metric>_delta_last_first``, ``<metric>_n_censored``
and ``<metric>_D<d>_T<t>``. Only the Word section and the notes are translated.

Censoring: a metric with a censored companion (``<metric>_censored``,
``latency_censored_<roi>`` for ``latency_to_<roi>_s``, ``barnes_<x>_censored`` for
``barnes_<x>_latency_s``, or the display forms ``... Censored``) gets
``<metric>_n_censored`` at every level: the number of TRIALS of that cell whose
value is the ceiling, a lower bound and not a measurement. The value itself is
aggregated as stored (at the ceiling), as the Barnes learning curves do.

The frame may use other column names (the block report reads ``grupo`` / ``dia``
/ ``animal``): every entry point takes them as keyword arguments.
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any, Final

import pandas as pd
import structlog
from docx.document import Document as DocxDocument
from docx.shared import Inches
from matplotlib.figure import Figure

from zebtrack.analysis.aggregation_policy import (
    AggregationLevel,
    ReportAggregation,
    animal_value,
    delta_last_first,
    describe_values,
    group_statistic_columns,
    metric_direction,
)
from zebtrack.analysis.reporters.reporter_context import _
from zebtrack.core.services.trial_policy import (
    SUPERSEDED_COLUMN,
    TRIAL_COLUMN,
    SupersededVideo,
    day_key,
    group_key,
    parse_trial,
    subject_key,
)

log = structlog.get_logger(__name__)

__all__ = [
    "AGGREGATION_NOTE_SCOPE",
    "LEVEL_SHEETS",
    "SUPERSEDED_COLUMN",
    "DuplicateTrialError",
    "TrialAggregates",
    "aggregation_note_rows",
    "animal_key",
    "censored_companion",
    "collapse_trials",
    "compute_trial_aggregates",
    "drop_superseded",
    "per_animal_rows",
    "recordings_caveat",
    "render_trial_aggregates",
    "session_label",
    "superseded_lines",
    "superseded_note_rows",
    "superseded_rule",
    "trial_metric_columns",
    "trial_sheets",
    "untrialed_warning",
]

#: Sheet of each level (CONTRACTS §5.4). ``raw`` is the existing ``Data`` sheet.
LEVEL_SHEETS: Final[Mapping[AggregationLevel, str]] = {
    "per_animal_day": "animal_day",
    "group_day_trial": "group_day_trial",
    "group_day": "group_day",
    "learning_curve": "learning_curve",
    "wide": "wide_by_animal",
}

#: ``scope`` of the aggregation rows appended to the ``Notes`` sheet, whose other
#: rows are the researcher's ``block`` / ``subject`` notes (``experiment_notes``).
AGGREGATION_NOTE_SCOPE: Final = "aggregation"

#: Identity values that are not an identity (the enrichment writes ``N/A``).
_MISSING_LABELS: Final = frozenset({"", "n/a", "na", "nan", "none", "<na>"})

#: Columns that label a row or describe the run, never a measurement.
_NON_METRIC: Final = frozenset(
    {
        "group",
        "group_id",
        "grupo",
        "subject",
        "subject_id",
        "animal",
        "day",
        "dia",
        TRIAL_COLUMN,
        SUPERSEDED_COLUMN,
        "experiment_id",
        "aquarium_id",
        "camera_index",
        "num_aquariums",
        "animals_per_aquarium",
        "is_multi_aquarium",
        "track_id",
        # The version of the Barnes metrics that measured a trial: a label, never
        # a measurement to average (TASK-089 S6).
        "barnes_metrics_version",
        # How much of a head_point trial was judged by the body centre: a quality
        # figure of the measurement, never a behaviour to average (TASK-089 S8).
        "barnes_head_point_fallback_fraction",
        # Display names (an individual report's Sheet1, read by the block report).
        "Group",
        "Subject",
        "Day",
        "Trial",
        "Superseded by",
        "Experiment ID",
        "Aquarium",
        "Barnes Metrics Version",
        "Barnes Head-Point Centre Fallback (fraction)",
    }
)
_NON_METRIC_PREFIXES: Final = (
    "validation_",
    "roi_color_",
    "window_",
    "latency_censored_",
    "latency_present_at_start_",
    # Display forms of the run/quality columns above.
    "Val: ",
    "Analysis Window",
)

#: Learning-curve statistics: fixed, a curve is drawn as mean ± SEM.
_CURVE_STATISTICS: Final = ("mean", "sem", "n")

#: Metrics the Word section shows first (the spreadsheet always has them all).
_WORD_PRIORITY: Final = (
    "total_distance_cm",
    "mean_speed_cm_s",
    "total_roi_entries",
    "tortuosity",
)
_WORD_MAX_METRICS: Final = 6
_WORD_MAX_SESSIONS: Final = 10

_DAY_NUMBER: Final = re.compile(r"^Dia_(\d+)$")


@dataclass(frozen=True)
class FrameColumns:
    """Names of the identity columns in the frame being aggregated."""

    group: str = "group_id"
    subject: str = "subject"
    day: str = "day"
    trial: str = TRIAL_COLUMN


@dataclass(frozen=True)
class TrialAggregates:
    """The enabled levels of one report, with the notes that explain them."""

    #: Sheet name -> frame, in level order; only the enabled levels.
    sheets: dict[str, pd.DataFrame]
    #: (sheet or topic, translated text), for the ``Notes`` sheet and the Word section.
    notes: list[tuple[str, str]]
    #: The metric columns aggregated, in frame order.
    metrics: tuple[str, ...]
    #: The frame's identity column names.
    columns: FrameColumns = field(default_factory=FrameColumns)
    #: The videos left out of every level because their trial is unknown.
    untrialed: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Frame helpers
# ---------------------------------------------------------------------------


def _missing(value: object) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):  # type: ignore[call-overload]
            return True
    except (TypeError, ValueError):
        return False
    return str(value).strip().lower() in _MISSING_LABELS


def _day_value(value: object) -> int | str | None:
    """One day, one value: ``1``, ``"1"``, ``"Dia_01"``, ``"Day 1"`` are day 1."""
    if _missing(value):
        return None
    # ``trial_policy.day_key``: the cell key of latest_per_cell, so a day the
    # report reads as one is one cell there too.
    match = _DAY_NUMBER.match(day_key(value))
    return int(match.group(1)) if match else str(value).strip()


def _sort_key(value: object) -> tuple[int, float, str]:
    """Numbers first, in numeric order; then text; then missing values."""
    if value is None:
        return (2, 0.0, "")
    if isinstance(value, int | float) and not isinstance(value, bool):
        return (0, float(value), "")
    return (1, 0.0, str(value))


def _token(value: object) -> str:
    """``value`` as a column-name fragment: ``1`` -> ``1``, ``"Pre test"`` -> ``Pre_test``."""
    text = re.sub(r"[^0-9A-Za-z]+", "_", str(value)).strip("_")
    return text or "NA"


def _truthy(value: object) -> bool:
    return value is True or value == 1 or str(value).strip().lower() == "true"


def animal_key(group: object, subject: object) -> str | None:
    """The key of the animal ``(group, subject)``; ``None`` when either is missing.

    The cell key of ``trial_policy.latest_per_cell``: ``subject_key`` ("01", 1 and
    1.0 are one animal, their folder is Sujeito_01) and ``group_key`` ("A" and " A "
    are one group). A row with no key is never merged with another one: the caller
    counts it as its own animal. Every reader that counts animals (these levels, the
    Barnes aggregates) keys them here.
    """
    if _missing(group) or _missing(subject):
        return None
    # A repr, not a NUL-joined string: pandas hashes object strings as C strings,
    # so "A\x00 1" and "A\x00 2" were ONE animal.
    return repr((group_key(group), subject_key(subject)))


def censored_companion(metric: str, columns: Iterable[str]) -> str | None:
    """The column flagging ``metric`` as censored (at the ceiling), or ``None``.

    Internal names: ``<metric>_censored``; ``latency_to_<roi>_s`` ->
    ``latency_censored_<roi>``; ``<x>_latency_s`` -> ``<x>_censored`` (Barnes).
    Display names: ``<metric> Censored``; ``Latency to <roi> (s)`` ->
    ``Latency to <roi> Censored``; ``<x> Latency (s)`` -> ``<x> Censored``.
    """
    available = set(columns)
    candidates = [f"{metric}_censored", f"{metric} Censored"]
    roi = re.match(r"^latency_to_(.+)_s$", metric)
    if roi:
        candidates.append(f"latency_censored_{roi.group(1)}")
    if metric.endswith("_latency_s"):
        candidates.append(metric[: -len("_latency_s")] + "_censored")
    display = re.match(r"^(.*?)(?: Latency)? \(s\)$", metric)
    if display:
        candidates.append(f"{display.group(1)} Censored")
    if metric.endswith(" (s)"):
        candidates.append(metric[: -len(" (s)")] + " Censored")
    return next((c for c in candidates if c in available and c != metric), None)


def trial_metric_columns(df: pd.DataFrame, columns: FrameColumns | None = None) -> list[str]:
    """The columns that MEASURE a trial: numeric, not identity, not run settings.

    Excluded: identity columns, booleans (censoring flags), ``validation_*``,
    ``roi_color_*``, ``window_*`` and any ``*threshold*`` column (a setting, the
    same for every trial), and censoring flag columns themselves.
    """
    cols = columns or FrameColumns()
    identity = set(_NON_METRIC) | {cols.group, cols.subject, cols.day, cols.trial}
    flags = {censored_companion(str(c), df.columns) for c in df.columns} - {None}
    metrics: list[str] = []
    for column in df.columns:
        name = str(column)
        lowered = name.lower()
        if name in identity or name in flags:
            continue
        if any(name.startswith(prefix) for prefix in _NON_METRIC_PREFIXES):
            continue
        if "threshold" in lowered or lowered.endswith("censored"):
            continue
        series = df[column]
        if pd.api.types.is_bool_dtype(series):
            continue
        numeric = pd.to_numeric(series, errors="coerce")
        present = series.notna()
        if not present.any():
            # An all-empty column (an ROI no video has) is still a metric column
            # only if its dtype says so; text columns are dropped.
            if pd.api.types.is_numeric_dtype(series):
                metrics.append(name)
            continue
        if numeric[present].notna().all():
            metrics.append(name)
    return metrics


@dataclass(frozen=True)
class _Prepared:
    frame: pd.DataFrame  # _animal, _group, _subject, _day, _trial + metrics + _cens::<m>
    metrics: tuple[str, ...]
    censored: tuple[str, ...]
    anonymous_rows: int
    untrialed: tuple[str, ...]


class DuplicateTrialError(ValueError):
    """Two rows of one animal hold the same trial number of the same day.

    The report keeps a cell's most recent video (``trial_policy.latest_per_cell``)
    and marks the others in ``superseded_by``; a duplicate that reaches the
    statistics was never resolved, and no rule may pick one in its place.
    """


def drop_superseded(df: pd.DataFrame) -> pd.DataFrame:
    """``df`` without the rows a more recent video replaced (``superseded_by`` set).

    ``df`` itself when it has no such column (a project without trials).
    """
    if SUPERSEDED_COLUMN not in df.columns:
        return df
    replaced = [not _missing(value) for value in df[SUPERSEDED_COLUMN]]
    return df.loc[[not gone for gone in replaced]] if any(replaced) else df


def _row_label(row: pd.Series, columns: FrameColumns) -> str:
    """The video of a row, for a warning: its experiment id, else its identity."""
    for name in ("experiment_id", "Experiment ID"):
        if name in row.index and not _missing(row[name]):
            return str(row[name])
    return " / ".join(
        "N/A" if name not in row.index or _missing(row[name]) else str(row[name])
        for name in (columns.group, columns.subject, columns.day)
    )


def _analysable(df: pd.DataFrame, columns: FrameColumns) -> tuple[pd.DataFrame, tuple[str, ...]]:
    """The rows the statistics read, and the videos left out for lack of a trial.

    Rows a more recent video replaced are dropped (:func:`drop_superseded`). A row
    whose trial is unknown is dropped too and named: first, last, best and the
    trial levels all need the trial's number, and the order of the rows never
    stands in for it. The unified report never has such a row (every video of a
    trials project resolves a trial, by default 1, through
    ``trial_policy.resolve_entry_trial``); a frame from elsewhere may.
    """
    df = drop_superseded(df)
    trials: list[int | None] = (
        [parse_trial(value) for value in df[columns.trial]]
        if columns.trial in df.columns
        else [None] * len(df)
    )
    unknown = [trial is None for trial in trials]
    if not any(unknown):
        return df, ()
    left_out = tuple(
        _row_label(row, columns)
        for (_index, row), gone in zip(df.iterrows(), unknown, strict=True)
        if gone
    )
    log.warning("trial_aggregates.untrialed_rows", videos=list(left_out))
    return df.loc[[not gone for gone in unknown]], left_out


def _refuse_duplicate_trials(frame: pd.DataFrame) -> None:
    numbered = frame.loc[[trial is not None for trial in frame["_trial"]]]
    seen: set[tuple[Any, Any, Any]] = set()
    for animal, day, trial, group, subject in zip(
        numbered["_animal"],
        numbered["_day"],
        numbered["_trial"],
        numbered["_group"],
        numbered["_subject"],
        strict=True,
    ):
        if (animal, day, trial) in seen:
            raise DuplicateTrialError(
                _(
                    "{group} / {subject}, day {day}, trial {trial} is in the data more "
                    "than once: only its most recent video may enter the statistics."
                ).format(group=group, subject=subject, day=day, trial=trial)
            )
        seen.add((animal, day, trial))


def _prepare(df: pd.DataFrame, columns: FrameColumns) -> _Prepared:
    df, untrialed = _analysable(df, columns)
    metrics = tuple(trial_metric_columns(df, columns))
    groups = df[columns.group] if columns.group in df.columns else pd.Series(None, index=df.index)
    subjects = (
        df[columns.subject] if columns.subject in df.columns else pd.Series(None, index=df.index)
    )
    days = df[columns.day] if columns.day in df.columns else pd.Series(None, index=df.index)
    trials = df[columns.trial] if columns.trial in df.columns else pd.Series(None, index=df.index)

    animals: list[str] = []
    # One key per animal, the cell key of ``trial_policy.latest_per_cell``:
    # ``subject_key`` ("01", 1 and 1.0 are one animal, their folder is Sujeito_01)
    # and ``group_key`` ("A" and " A " are one group). The levels group by the
    # group's LABEL, so it is the label of its key: the value as first written. A
    # subject's label is its animal's first row (an int stays an int in the sheets).
    group_labels: list[object] = []
    subject_labels: list[object] = []
    group_label_of: dict[str, object] = {}
    identified: list[bool] = []
    anonymous = 0
    for position, (group, subject) in enumerate(zip(groups, subjects, strict=True)):
        group_text = None if _missing(group) else group_key(group)
        group_labels.append(
            "N/A" if group_text is None else group_label_of.setdefault(group_text, group)
        )
        subject_labels.append("N/A" if _missing(subject) else subject)
        key = animal_key(group, subject)
        if key is None:
            # Never merge two rows of unknown identity into one animal.
            animals.append(repr(("#row", position)))
            identified.append(False)
            anonymous += 1
        else:
            identified.append(True)
            animals.append(key)

    frame = pd.DataFrame(
        {
            "_animal": animals,
            "_group": group_labels,
            "_subject": subject_labels,
            # Object columns: a missing day or trial stays None. Inferred, a None
            # beside numbers became NaN, and NaN != NaN split every lookup by key.
            "_day": pd.Series([_day_value(v) for v in days], index=df.index, dtype=object),
            "_trial": pd.Series([parse_trial(v) for v in trials], index=df.index, dtype=object),
        },
        index=df.index,
    )
    _refuse_duplicate_trials(frame.loc[identified])
    censored: list[str] = []
    for metric in metrics:
        frame[metric] = pd.to_numeric(df[metric], errors="coerce")
        companion = censored_companion(metric, df.columns)
        if companion is not None:
            frame[f"_cens::{metric}"] = df[companion].map(_truthy).astype(bool)
            censored.append(metric)
    return _Prepared(frame.reset_index(drop=True), metrics, tuple(censored), anonymous, untrialed)


def _cells(frame: pd.DataFrame, keys: Sequence[str]) -> list[tuple[tuple[Any, ...], pd.DataFrame]]:
    """Groups of ``frame`` by ``keys``, in natural order, missing keys kept."""
    groups: dict[tuple[Any, ...], list[int]] = {}
    for index, values in enumerate(zip(*(frame[k] for k in keys), strict=True)):
        groups.setdefault(tuple(values), []).append(index)
    ordered = sorted(groups, key=lambda key: tuple(_sort_key(v) for v in key))
    return [(key, frame.iloc[groups[key]]) for key in ordered]


def _animal_means(cell: pd.DataFrame, metric: str) -> list[float]:
    """One value per animal of ``cell``: the mean of that animal's rows."""
    return [float(v) for v in cell.groupby("_animal", sort=False)[metric].mean().dropna()]


def _trial_pairs(cell: pd.DataFrame, metric: str) -> list[tuple[float, object]]:
    """``(trial, value)`` of one animal's rows: one row per trial, every trial numbered.

    :func:`_analysable` left out the rows without a trial and the replaced videos,
    and :func:`_refuse_duplicate_trials` refused a trial given twice.
    """
    return list(zip(cell["_trial"], cell[metric], strict=True))


def _n_censored(cell: pd.DataFrame, metric: str) -> int:
    flags = cell.get(f"_cens::{metric}")
    if flags is None:
        return 0
    return int((flags & cell[metric].notna()).sum())


def _identity(value: object) -> object:
    return pd.NA if value is None else value


# ---------------------------------------------------------------------------
# Levels
# ---------------------------------------------------------------------------


def _animal_day(prepared: _Prepared, aggregation: ReportAggregation, cols: FrameColumns):
    rows: list[dict[str, Any]] = []
    for (_animal, day), cell in _cells(prepared.frame, ("_animal", "_day")):
        first = cell.iloc[0]
        row: dict[str, Any] = {
            cols.group: first["_group"],
            cols.subject: first["_subject"],
            cols.day: _identity(day),
            "n_trials": int(cell["_trial"].nunique()),
        }
        for metric in prepared.metrics:
            pairs = _trial_pairs(cell, metric)
            row[metric] = animal_value(
                pairs, aggregation.per_animal_statistic, metric_direction(metric)
            )
            if aggregation.delta_last_first:
                row[f"{metric}_delta_last_first"] = delta_last_first(pairs)
            if metric in prepared.censored:
                row[f"{metric}_n_censored"] = _n_censored(cell, metric)
        rows.append(row)
    ordered = sorted(
        rows,
        key=lambda r: (
            _sort_key(r[cols.group]),
            _sort_key(r[cols.subject]),
            _sort_key(None if pd.isna(r[cols.day]) else r[cols.day]),
        ),
    )
    return pd.DataFrame(ordered)


def _describe_row(
    row: dict[str, Any],
    metric: str,
    values: list[float],
    aggregation: ReportAggregation,
) -> None:
    stats = describe_values(values, aggregation.group_statistics, aggregation.ci_level)
    for suffix, value in stats.items():
        row[f"{metric}_{suffix}"] = int(value) if suffix == "n" else value


def _group_day_trial(prepared: _Prepared, aggregation: ReportAggregation, cols: FrameColumns):
    rows: list[dict[str, Any]] = []
    for (group, day, trial), cell in _cells(prepared.frame, ("_group", "_day", "_trial")):
        row: dict[str, Any] = {
            cols.group: group,
            cols.day: _identity(day),
            cols.trial: _identity(trial),
            "n_animals": int(cell["_animal"].nunique()),
        }
        for metric in prepared.metrics:
            _describe_row(row, metric, _animal_means(cell, metric), aggregation)
            if metric in prepared.censored:
                row[f"{metric}_n_censored"] = _n_censored(cell, metric)
        rows.append(row)
    return pd.DataFrame(rows)


def _group_day(
    prepared: _Prepared,
    animal_day: pd.DataFrame,
    aggregation: ReportAggregation,
    cols: FrameColumns,
):
    """Group x day statistics computed from ``animal_day``: one value per animal."""
    rows: list[dict[str, Any]] = []
    frame = animal_day.copy()
    frame["_group"] = frame[cols.group]
    frame["_day"] = [None if pd.isna(d) else d for d in frame[cols.day]]
    for (group, day), cell in _cells(frame, ("_group", "_day")):
        row: dict[str, Any] = {
            cols.group: group,
            cols.day: _identity(day),
            "n_animals": len(cell),
        }
        for metric in prepared.metrics:
            values = [float(v) for v in cell[metric].dropna()]
            _describe_row(row, metric, values, aggregation)
            if metric in prepared.censored:
                row[f"{metric}_n_censored"] = int(cell[f"{metric}_n_censored"].sum())
        rows.append(row)
    return pd.DataFrame(rows)


def _sessions(frame: pd.DataFrame) -> list[tuple[Any, Any]]:
    """Distinct (day, trial) pairs in session order: D1-T1, D1-T2, ..., D2-T1."""
    pairs = {(d, t) for d, t in zip(frame["_day"], frame["_trial"], strict=True)}
    return sorted(pairs, key=lambda p: (_sort_key(p[0]), _sort_key(p[1])))


def session_label(day: Any, trial: Any) -> str:
    """``D<day>-T<trial>`` of a session (``NA`` for a missing part): ``D1-T2``.

    The day is read as the levels read it (``1``, ``"01"`` and ``"Dia_1"`` are day 1).
    """
    day = _day_value(day)
    day_text = "NA" if day is None else _token(day)
    trial_text = "NA" if trial is None else str(trial)
    return f"D{day_text}-T{trial_text}"


def _learning_curve(prepared: _Prepared, cols: FrameColumns):
    order = {pair: index for index, pair in enumerate(_sessions(prepared.frame), start=1)}
    rows: list[dict[str, Any]] = []
    for (group, day, trial), cell in _cells(prepared.frame, ("_group", "_day", "_trial")):
        row: dict[str, Any] = {
            cols.group: group,
            "session": session_label(day, trial),
            "session_index": order[(day, trial)],
            cols.day: _identity(day),
            cols.trial: _identity(trial),
            "n_animals": int(cell["_animal"].nunique()),
        }
        for metric in prepared.metrics:
            stats = describe_values(_animal_means(cell, metric), _CURVE_STATISTICS)
            row[f"{metric}_mean"] = stats["mean"]
            row[f"{metric}_sem"] = stats["sem"]
            row[f"{metric}_n"] = int(stats["n"])
            if metric in prepared.censored:
                row[f"{metric}_n_censored"] = _n_censored(cell, metric)
        rows.append(row)
    ordered = sorted(rows, key=lambda r: (_sort_key(r[cols.group]), r["session_index"]))
    return pd.DataFrame(ordered)


def _wide(prepared: _Prepared, cols: FrameColumns):
    """One row per animal; ``<metric>_D<d>_T<t>``, the layout of the lab's sheet."""
    sessions = _sessions(prepared.frame)
    rows: list[dict[str, Any]] = []
    for (_animal,), cell in _cells(prepared.frame, ("_animal",)):
        first = cell.iloc[0]
        row: dict[str, Any] = {cols.group: first["_group"], cols.subject: first["_subject"]}
        by_session = {key: part for key, part in _cells(cell, ("_day", "_trial"))}
        for metric in prepared.metrics:
            for day, trial in sessions:
                name = f"{metric}_D{'NA' if day is None else _token(day)}_T"
                name += "NA" if trial is None else str(trial)
                part = by_session.get((day, trial))
                row[name] = float(part[metric].mean()) if part is not None else math.nan
        rows.append(row)
    ordered = sorted(rows, key=lambda r: (_sort_key(r[cols.group]), _sort_key(r[cols.subject])))
    return pd.DataFrame(ordered)


# ---------------------------------------------------------------------------
# Notes
# ---------------------------------------------------------------------------


def _level_descriptions(aggregation: ReportAggregation) -> dict[str, str]:
    statistic = {
        "mean": _("the mean of its trials"),
        "median": _("the median of its trials"),
        "best": _("its best trial"),
        "first": _("its first trial"),
        "last": _("its last trial"),
    }[aggregation.per_animal_statistic]
    return {
        "raw": _(
            "Data: one row per video, i.e. per trial (column 'trial'). Use it for "
            "mixed models in R or GraphPad; never average it as if each row were an animal."
        ),
        "per_animal_day": _(
            "animal_day: one row per animal and day. Each metric is {statistic}; "
            "n_trials counts them; <metric>_delta_last_first is the last trial minus "
            "the first."
        ).format(statistic=statistic),
        "group_day_trial": _(
            "group_day_trial: one row per group, day and trial; statistics over the "
            "animals of that trial (n = animals)."
        ),
        "group_day": _(
            "group_day: one row per group and day, computed from animal_day: one value "
            "per animal, so n is the number of animals, never of trials."
        ),
        "learning_curve": _(
            "learning_curve: one row per group and session (D<day>-T<trial>, in "
            "recording order), mean ± SEM over the animals."
        ),
        "wide": _(
            "wide_by_animal: one row per animal; one column per metric, day and trial "
            "(<metric>_D<day>_T<trial>), the layout of a lab spreadsheet."
        ),
    }


def _notes(
    prepared: _Prepared, aggregation: ReportAggregation, *, has_censoring: bool
) -> list[tuple[str, str]]:
    notes: list[tuple[str, str]] = [
        (
            "n",
            _(
                "n is always the number of distinct animals (group + subject), never "
                "the number of trials or rows."
            ),
        )
    ]
    descriptions = _level_descriptions(aggregation)
    if "raw" in aggregation.levels:
        notes.append(("Data", descriptions["raw"]))
    for level, sheet in LEVEL_SHEETS.items():
        if level in aggregation.levels:
            notes.append((sheet, descriptions[level]))
    if aggregation.per_animal_statistic == "best":
        undirected = [m for m in prepared.metrics if metric_direction(m) is None]
        if undirected:
            notes.append(
                (
                    "best",
                    _(
                        "These metrics have no 'better' direction, so they have no best "
                        "trial and are left empty: {metrics}."
                    ).format(metrics=", ".join(undirected)),
                )
            )
    if has_censoring:
        notes.append(
            (
                "censoring",
                _(
                    "<metric>_n_censored counts the trials whose value is the ceiling of "
                    "the trial (the event did not happen): a lower bound, not a "
                    "measurement. Those values are aggregated as stored."
                ),
            )
        )
    if prepared.anonymous_rows:
        notes.append(
            (
                "identity",
                _(
                    "{count} row(s) have no group or subject: each one is counted as a "
                    "separate animal. Assign their group and subject to aggregate them "
                    "correctly."
                ).format(count=prepared.anonymous_rows),
            )
        )
    if prepared.untrialed:
        notes.append(("untrialed", untrialed_warning(prepared.untrialed)))
    return notes


def untrialed_warning(videos: Sequence[str]) -> str:
    """The warning naming the videos left out of the statistics for lack of a trial."""
    return _(
        "Left out of every statistic because their trial is unknown (first, last and "
        "best need the trial number): {videos}."
    ).format(videos=", ".join(videos))


def aggregation_note_rows(aggregates: TrialAggregates | None) -> list[dict[str, str]]:
    """The notes as rows of the ``Notes`` sheet (``experiment_notes.NOTE_COLUMNS``).

    ``scope`` is :data:`AGGREGATION_NOTE_SCOPE` and ``subject`` names the sheet or
    topic, so a script filtering the researcher's notes by scope never sees them.
    """
    if aggregates is None:
        return []
    return [
        {
            "day": "",
            "group": "",
            "scope": AGGREGATION_NOTE_SCOPE,
            "subject": topic,
            "note": text,
            "updated_at": "",
        }
        for topic, text in aggregates.notes
    ]


def superseded_rule() -> str:
    """The rule of ``trial_policy.latest_per_cell``, for the Notes sheet and the .docx."""
    return _(
        "A trial (group, day, subject, trial) recorded in more than one video keeps "
        "only its MOST RECENT video: the live capture time, else the live session "
        "folder's timestamp, else the file's modification time; a tie goes to the "
        "path that sorts last. The others stay in the Data sheet, marked in "
        "'superseded_by', and enter no statistic."
    )


def _recency_source(source: str | None) -> str:
    names = {
        "ledger": _("live capture time"),
        "session_folder": _("live session folder"),
        "file_time": _("file time"),
    }
    return names.get(source or "", _("no recording time known"))


def superseded_lines(superseded: Sequence[SupersededVideo]) -> list[str]:
    """One sentence per replaced video, naming the video kept in its place."""
    return [
        _(
            "{group} / {subject}, {day}, trial {trial}: {old} was replaced by the more "
            "recent {new} (by {source})."
        ).format(
            group=video.cell[0],
            subject=video.cell[2],
            day=video.cell[1],
            trial=video.cell[3],
            old=PurePath(video.path).name,
            new=PurePath(video.kept_path).name,
            source=_recency_source(video.kept_source),
        )
        for video in superseded
    ]


def superseded_note_rows(superseded: Sequence[SupersededVideo]) -> list[dict[str, str]]:
    """The rule and each replaced video, as ``Notes`` rows; ``[]`` when none was."""
    if not superseded:
        return []
    rows = [
        {
            "day": "",
            "group": "",
            "scope": AGGREGATION_NOTE_SCOPE,
            "subject": SUPERSEDED_COLUMN,
            "note": superseded_rule(),
            "updated_at": "",
        }
    ]
    for video, line in zip(superseded, superseded_lines(superseded), strict=True):
        rows.append(
            {
                "day": video.cell[1],
                "group": video.cell[0],
                "scope": AGGREGATION_NOTE_SCOPE,
                "subject": video.cell[2],
                "note": line,
                "updated_at": "",
            }
        )
    return rows


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def compute_trial_aggregates(
    df: pd.DataFrame,
    aggregation: ReportAggregation,
    *,
    group_col: str = "group_id",
    subject_col: str = "subject",
    day_col: str = "day",
    trial_col: str = TRIAL_COLUMN,
) -> TrialAggregates | None:
    """Every enabled level of ``df`` (one row per trial), or ``None``.

    ``None`` when trials are off (``aggregation.enabled`` is False) or the frame is
    empty: a project without trials gets no new sheet and no new section.
    """
    if not aggregation.enabled or df is None or df.empty:
        return None
    cols = FrameColumns(group=group_col, subject=subject_col, day=day_col, trial=trial_col)
    prepared = _prepare(df, cols)
    sheets: dict[str, pd.DataFrame] = {}
    levels = aggregation.levels
    animal_day = None
    if {"per_animal_day", "group_day"} & levels:
        animal_day = _animal_day(prepared, aggregation, cols)
    if "per_animal_day" in levels and animal_day is not None:
        sheets[LEVEL_SHEETS["per_animal_day"]] = animal_day
    if "group_day_trial" in levels:
        sheets[LEVEL_SHEETS["group_day_trial"]] = _group_day_trial(prepared, aggregation, cols)
    if "group_day" in levels and animal_day is not None:
        sheets[LEVEL_SHEETS["group_day"]] = _group_day(prepared, animal_day, aggregation, cols)
    if "learning_curve" in levels:
        sheets[LEVEL_SHEETS["learning_curve"]] = _learning_curve(prepared, cols)
    if "wide" in levels:
        sheets[LEVEL_SHEETS["wide"]] = _wide(prepared, cols)
    if prepared.anonymous_rows:
        log.warning("trial_aggregates.rows_without_identity", rows=prepared.anonymous_rows)
    has_censoring = any(_n_censored(prepared.frame, m) for m in prepared.censored)
    return TrialAggregates(
        sheets=sheets,
        notes=_notes(prepared, aggregation, has_censoring=has_censoring),
        metrics=prepared.metrics,
        columns=cols,
        untrialed=prepared.untrialed,
    )


def trial_sheets(
    df: pd.DataFrame,
    aggregation: ReportAggregation,
    **columns: str,
) -> dict[str, pd.DataFrame]:
    """Sheet name -> frame of every enabled level; ``{}`` without trials.

    The same shape as ``barnes_aggregates.barnes_sheets``, for a writer that only
    wants the sheets (the block report). ``columns`` are the keyword arguments of
    :func:`compute_trial_aggregates` (``group_col=``, ``subject_col=``, ...).
    """
    aggregates = compute_trial_aggregates(df, aggregation, **columns)
    return {} if aggregates is None else dict(aggregates.sheets)


def collapse_trials(
    df: pd.DataFrame,
    *,
    group_col: str = "group_id",
    subject_col: str = "subject",
    day_col: str = "day",
    trial_col: str = TRIAL_COLUMN,
) -> pd.DataFrame:
    """``df`` with one row per animal and day: the MEAN of its trials.

    Rows a more recent video replaced (``superseded_by``) are left out first, as
    in every level; an unresolved duplicate raises :class:`DuplicateTrialError`.

    What the pre-existing tables (``Descriptive Stats``, the Word "by group"
    statistics and boxplots) read in a trials project, so their counts are animals
    and they keep the meaning they have in a project without trials (one row per
    animal and day). Identity columns keep the first row's value; ``trial`` and
    non-numeric columns are dropped. Rows of unknown identity stay one per row.
    """
    if df.empty:
        return df
    cols = FrameColumns(group=group_col, subject=subject_col, day=day_col, trial=trial_col)
    df, _untrialed = _analysable(df, cols)
    prepared = _prepare(df, cols)
    rows: list[dict[str, Any]] = []
    for (_animal, _day), cell in _cells(prepared.frame, ("_animal", "_day")):
        # ``_prepare`` numbers its rows 0..n-1 in ``df``'s order.
        original = df.iloc[int(cell.index[0])]
        row: dict[str, Any] = {}
        for column in (group_col, subject_col, day_col):
            if column in df.columns:
                row[column] = original[column]
        if group_col in df.columns and not _missing(original[group_col]):
            # The group's label, so "A" and " A " are one group in the by-group tables.
            row[group_col] = cell.iloc[0]["_group"]
        for metric in prepared.metrics:
            row[metric] = animal_value(_trial_pairs(cell, metric), "mean", None)
        rows.append(row)
    return pd.DataFrame(rows)


def per_animal_rows(df: pd.DataFrame, columns: FrameColumns | None = None) -> pd.DataFrame | None:
    """:func:`collapse_trials` of ``df``, or ``None`` when it cannot be computed.

    What the pre-existing tables of a trials project read. It needs no aggregation
    level, so losing the levels never makes those tables count trials as animals;
    on ``None`` the caller keeps the rows and prints :func:`recordings_caveat`
    next to them. The failure is logged with its traceback.
    """
    cols = columns or FrameColumns()
    try:
        return collapse_trials(
            df,
            group_col=cols.group,
            subject_col=cols.subject,
            day_col=cols.day,
            trial_col=cols.trial,
        )
    except (ValueError, TypeError, KeyError):
        log.error("trial_aggregates.collapse_failed", exc_info=True)
        return None


def recordings_caveat() -> str:
    """The caveat of statistics that, in a trials project, count recordings."""
    return _(
        "Caution: this project has trials, but they could not be collapsed into one "
        "value per animal and day. n in these statistics counts recordings (videos), "
        "not animals."
    )


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------


def _fmt(value: object) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):  # type: ignore[call-overload]
            return ""
    except (TypeError, ValueError):
        return str(value)
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e12 else f"{value:.2f}"
    return str(value)


def _word_metrics(aggregates: TrialAggregates) -> list[str]:
    """The metrics the Word section shows: directed ones first, then the priority list."""
    chosen = [m for m in aggregates.metrics if metric_direction(m) is not None]
    chosen += [m for m in _WORD_PRIORITY if m in aggregates.metrics and m not in chosen]
    chosen += [m for m in aggregates.metrics if m.startswith("time_in_") and m not in chosen]
    return chosen[:_WORD_MAX_METRICS]


def _metric_title(metric: str) -> str:
    from zebtrack.analysis.data_transformer import DISPLAY_COLUMN_MAPPING, DataTransformer

    mapped = DISPLAY_COLUMN_MAPPING.get(metric)
    if mapped:
        return mapped
    return DataTransformer()._translate_english_to_display(metric).replace("_", " ")


def _table(document: DocxDocument, headers: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for cell, title in zip(table.rows[0].cells, headers, strict=True):
        cell.text = title
    for values in rows:
        cells = table.add_row().cells
        for cell, value in zip(cells, values, strict=True):
            cell.text = value


def _statistic_header(suffix: str) -> str:
    known: dict[str, Callable[[], str]] = {
        "mean": lambda: _("Mean"),
        "sd": lambda: _("SD"),
        "sem": lambda: _("SEM"),
        "median": lambda: _("Median"),
        "iqr": lambda: _("IQR"),
        "min": lambda: _("Min"),
        "max": lambda: _("Max"),
        "n": lambda: "n",
    }
    if suffix in known:
        return known[suffix]()
    match = re.match(r"^ci(.+)_(low|high)$", suffix)
    if match:
        bound = _("low") if match.group(2) == "low" else _("high")
        return _("CI {level}% {bound}").format(level=match.group(1).replace("_", "."), bound=bound)
    return suffix


def _stats_table(
    document: DocxDocument,
    frame: pd.DataFrame,
    metric: str,
    keys: Sequence[tuple[str, str]],
    aggregation: ReportAggregation,
) -> None:
    suffixes = group_statistic_columns(aggregation.group_statistics, aggregation.ci_level)
    present = [s for s in suffixes if f"{metric}_{s}" in frame.columns]
    censored = f"{metric}_n_censored" in frame.columns
    headers = [title for _column, title in keys] + [_statistic_header(s) for s in present]
    if censored:
        headers.append(_("Censored"))
    rows = []
    for _index, row in frame.iterrows():
        values = [_fmt(row[column]) for column, _title in keys]
        values += [_fmt(row[f"{metric}_{s}"]) for s in present]
        if censored:
            values.append(_fmt(row[f"{metric}_n_censored"]))
        rows.append(values)
    document.add_paragraph(_metric_title(metric), style="Heading 4")
    _table(document, headers, rows)


def _curve_figure(curve: pd.DataFrame, metric: str, cols: FrameColumns) -> Figure | None:
    if f"{metric}_mean" not in curve.columns or curve[f"{metric}_mean"].notna().sum() == 0:
        return None
    figure = Figure(figsize=(7.0, 3.6), layout="constrained")
    axes = figure.add_subplot(1, 1, 1)
    sessions = curve[["session_index", "session"]].drop_duplicates().sort_values("session_index")
    for group, block in curve.groupby(cols.group, sort=False):
        block = block.sort_values("session_index")
        axes.errorbar(
            block["session_index"],
            block[f"{metric}_mean"],
            yerr=block[f"{metric}_sem"].fillna(0.0),
            marker="o",
            capsize=3,
            label=str(group),
        )
    axes.set_xticks(list(sessions["session_index"]))
    axes.set_xticklabels(list(sessions["session"]), rotation=45, ha="right")
    axes.set_xlabel(_("Session (day-trial)"))
    axes.set_ylabel(_metric_title(metric))
    axes.legend(title=_("Group"))
    return figure


def _add_figure(document: DocxDocument, figure: Figure | None) -> None:
    if figure is None:
        return
    buffer = io.BytesIO()
    figure.savefig(buffer, format="png", dpi=200)
    buffer.seek(0)
    document.add_picture(buffer, width=Inches(6.0))


def render_trial_aggregates(
    document: DocxDocument,
    aggregates: TrialAggregates | None,
    aggregation: ReportAggregation,
) -> None:
    """One section per enabled level, after the notes; nothing without trials.

    Word shows the key metrics (those with a direction, then distance, speed,
    entries, tortuosity, time in ROI; at most six); every metric is in the
    spreadsheet's sheet of the same level.
    """
    if aggregates is None:
        return
    cols = aggregates.columns
    metrics = _word_metrics(aggregates)
    document.add_heading(_("Trials: aggregation levels"), level=2)
    for _topic, text in aggregates.notes:
        document.add_paragraph(text)
    if not metrics:
        document.add_paragraph(_("No metric to aggregate."))
        return
    document.add_paragraph(
        _("Word shows the key metrics; every metric is in the spreadsheet, one sheet per level.")
    )
    group_title, subject_title = _("Group"), _("Subject")
    day_title, trial_title = _("Day"), _("Trial")

    animal_day = aggregates.sheets.get(LEVEL_SHEETS["per_animal_day"])
    if animal_day is not None and not animal_day.empty:
        document.add_heading(_("Per animal and day (animal_day)"), level=3)
        headers = [group_title, subject_title, day_title, _("Trials")]
        headers += [_metric_title(m) for m in metrics]
        rows = [
            [_fmt(r[cols.group]), _fmt(r[cols.subject]), _fmt(r[cols.day]), _fmt(r["n_trials"])]
            + [_fmt(r[m]) for m in metrics]
            for _i, r in animal_day.iterrows()
        ]
        _table(document, headers, rows)

    for sheet, title, keys in (
        (
            LEVEL_SHEETS["group_day_trial"],
            _("Group, day and trial (group_day_trial)"),
            [(cols.group, group_title), (cols.day, day_title), (cols.trial, trial_title)],
        ),
        (
            LEVEL_SHEETS["group_day"],
            _("Group and day, from the per-animal values (group_day)"),
            [(cols.group, group_title), (cols.day, day_title)],
        ),
    ):
        frame = aggregates.sheets.get(sheet)
        if frame is None or frame.empty:
            continue
        document.add_heading(title, level=3)
        for metric in metrics:
            _stats_table(document, frame, metric, keys, aggregation)

    curve = aggregates.sheets.get(LEVEL_SHEETS["learning_curve"])
    if curve is not None and not curve.empty:
        document.add_heading(_("Learning curve (learning_curve)"), level=3)
        for metric in metrics:
            _add_figure(document, _curve_figure(curve, metric, cols))

    wide = aggregates.sheets.get(LEVEL_SHEETS["wide"])
    if wide is not None and not wide.empty:
        document.add_heading(_("Per animal, one column per session (wide_by_animal)"), level=3)
        for metric in metrics:
            columns = [c for c in wide.columns if str(c).startswith(f"{metric}_D")]
            shown = columns[:_WORD_MAX_SESSIONS]
            if not shown:
                continue
            document.add_paragraph(_metric_title(metric), style="Heading 4")
            headers = [group_title, subject_title] + [c[len(metric) + 1 :] for c in shown]
            rows = [
                [_fmt(r[cols.group]), _fmt(r[cols.subject])] + [_fmt(r[c]) for c in shown]
                for _i, r in wide.iterrows()
            ]
            _table(document, headers, rows)
