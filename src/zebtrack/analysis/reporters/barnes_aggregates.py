"""Barnes-maze aggregates for the partial, batch and unified reports (#633, TASK-089 S6).

Learning curves (group x day, and group x session ``D1-T1``, ``D1-T2``... in a trials
project), search-strategy distribution (group x day) and the probe comparison (group),
computed from the ``barnes_*`` tidy columns every Barnes summary carries. Nothing here
recomputes a metric: a row is one trial that ``AnalysisService`` already measured.

**n is the number of distinct animals**, never of trials (TASK-089, CONTRACTS §5.4):
an animal's trials in a cell are averaged into ONE value first, and the statistics run
over those values. The animal is ``trial_aggregates.animal_key`` (group + subject, the
cell key of ``trial_policy.latest_per_cell``); a row with no group or subject is its own
animal. A video a more recent one replaced (``superseded_by``, the "most recent
replaces" rule) enters nothing.

Censoring (``docs/reference/metrics.md`` 7.3). A censored latency is the trial ceiling,
a lower bound and not a measurement. Every latency aggregate therefore carries, next to
its mean, ``n`` (animals), ``n_trials``, ``n_censored`` (censored TRIALS),
``n_from_entry`` (trials whose encounter was taken from the burrow entry because no nose
poke was detected; 0 for every other metric) and ``mean_observed`` (the mean over
animals of their uncensored trials only). The plotted
mean counts a censored trial at the ceiling, the usual convention for a Barnes learning
curve, and the figures and tables say how many trials that concerns; a missing latency
(``None``: probe trial, no entry rule) is never a zero and never counts as a trial. An
empty cell stays empty (``NaN``), never ``0``.

Identity. A row without group or subject is its own animal; a row without a trial
number (in a trials project) is left out of the curves by session only. Both are said
in the notes (:func:`aggregate_notes`), as ``trial_aggregates`` says them.

Metrics versions. A summary written by DRerio 8.1 (Barnes metrics version 1) names the
first-hole metrics ``barnes_probe_*`` and measured them in probes only, with "direct"
at up to 3 errors. Such a summary next to a version-2 one is read under the v2 names
(``contract.LEGACY_TIDY_COLUMNS``) and never silently: :func:`metrics_version_note`
says which trials are version 1, which metrics differ and how to update them.

Failures. The Barnes section is an addition to a generic report: a failure here
degrades to a translated "Barnes section unavailable" line (:func:`barnes_sheets`,
:func:`render_barnes_aggregates`) and never costs the generic exports.

Two frames feed this module: the unified report reads the parquet summaries
(``barnes_*`` internal names, ``group_id`` / ``subject`` / ``day``) and the partial
report reads the individual ``.xlsx`` (display names, ``grupo`` / ``animal`` / ``dia``);
:func:`to_internal_columns` maps the second onto the first.
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Callable, Sequence
from typing import Any, Final

import numpy as np
import pandas as pd
import structlog
from docx.document import Document as DocxDocument
from docx.shared import Inches
from matplotlib.figure import Figure

from zebtrack.analysis.data_transformer import (
    BARNES_COLUMN_PREFIX,
    DISPLAY_COLUMN_MAPPING,
)
from zebtrack.analysis.protocols.barnes.contract import LEGACY_TIDY_COLUMNS, METRICS_VERSION
from zebtrack.analysis.reporters.reporter_context import _
from zebtrack.analysis.reporters.trial_aggregates import (
    animal_key,
    drop_superseded,
    session_label,
)
from zebtrack.core.services.trial_policy import (
    SUPERSEDED_COLUMN,
    TRIAL_COLUMN,
    day_key,
    parse_trial,
)

log = structlog.get_logger(__name__)

__all__ = [
    "LEARNING_METRICS",
    "PROBE_METRICS",
    "STRATEGIES",
    "TRIAL_CURVES_SHEET",
    "VERSION_NOTES_SHEET",
    "aggregate_notes",
    "barnes_sheets",
    "barnes_unavailable_text",
    "is_barnes_frame",
    "learning_curves",
    "metrics_version_note",
    "probe_comparison",
    "render_barnes_aggregates",
    "render_barnes_per_animal",
    "strategy_distribution",
    "to_internal_columns",
    "trial_learning_curves",
    "visit_rule_note",
]

#: Search strategies in display order (persistence tokens, never translated as stored).
STRATEGIES: Final[tuple[str, ...]] = ("direct", "serial", "random")

#: Learning-curve metrics: (key, value column, censored column or None).
LEARNING_METRICS: Final[tuple[tuple[str, str, str | None], ...]] = (
    ("encounter_latency_s", "barnes_encounter_latency_s", "barnes_encounter_censored"),
    ("entry_latency_s", "barnes_entry_latency_s", "barnes_entry_censored"),
    ("primary_errors", "barnes_primary_errors", None),
    ("total_errors", "barnes_total_errors", None),
    # Scored in every trial since metrics v2: the lab's "Score Erro" of training.
    ("first_hole_score", "barnes_first_hole_score", None),
    # Over the trial span: the lab's "Distancia".
    ("trial_path_length_cm", "barnes_trial_path_length_cm", None),
)

#: Probe metrics: (key, source column). ``first_hole_distance`` is derived (|offset|).
PROBE_METRICS: Final[tuple[tuple[str, str], ...]] = (
    ("first_hole_score", "barnes_first_hole_score"),
    ("first_hole_distance", "barnes_first_hole_offset"),
    ("first_error_latency_s", "barnes_first_error_latency_s"),
    ("attempts_to_target", "barnes_attempts_to_target"),
    ("target_quadrant_pct", "barnes_target_quadrant_pct"),
)

#: Sheet of the learning curves per session (trials projects only). Persistence token.
TRIAL_CURVES_SHEET: Final = "barnes_trial_curves"
#: Sheet of the notes about the metrics version (only when a version-1 trial is in).
VERSION_NOTES_SHEET: Final = "barnes_notes"
#: Tidy column of ``report["protocol_metrics"]["version"]`` (absent in 8.1 summaries).
VERSION_COLUMN: Final = "barnes_metrics_version"
#: Tidy column of ``report["protocol_metrics"]["visit_rule"]`` (TASK-089 S8; absent or
#: blank in a summary written before the rule existed).
VISIT_RULE_COLUMN: Final = "barnes_visit_rule"
#: The only rule there was before TASK-089 S8: a blank rule on a computed trial.
LEGACY_VISIT_RULE: Final = "bbox_cover"

#: Columns this module adds to a frame (internal, never written out).
_ANIMAL: Final = "_barnes_animal"
_TRIAL: Final = "_barnes_trial"
#: Where the subject is, in order: unified report, partial report, display names.
_SUBJECT_COLUMNS: Final = ("subject", "animal", "Subject")
_SUPERSEDED_DISPLAY: Final = "Superseded by"
_EXPERIMENT_COLUMNS: Final = ("experiment_id", "Experiment ID")
_MAX_LISTED_VIDEOS: Final = 10

_VISITS_DISPLAY_RE = re.compile(r"^Barnes Visits at Distance (\d+)$")

#: Learning metric -> the column saying where its value came from. Only the encounter
#: has one: ``entry`` when no nose poke was detected and the entry stood in for it.
_SOURCE_COLUMNS: Final = {"encounter_latency_s": "barnes_encounter_source"}
_FROM_ENTRY: Final = "entry"

_CURVE_STATS: Final = (
    "n",
    "n_trials",
    "n_censored",
    "n_from_entry",
    "mean",
    "sem",
    "mean_observed",
)
_CURVE_COLUMNS: Final = ("group", "day", "metric", *_CURVE_STATS)
_TRIAL_CURVE_COLUMNS: Final = (
    "group",
    "session",
    "session_index",
    "day",
    "trial",
    "metric",
    *_CURVE_STATS,
)


# ---------------------------------------------------------------------------
# Frame helpers
# ---------------------------------------------------------------------------


def to_internal_columns(df: pd.DataFrame) -> pd.DataFrame:
    """``df`` with the Barnes DISPLAY column names mapped back to the internal ones.

    The individual ``.xlsx`` (what the partial report reads) carries display names
    (``Barnes Primary Errors``); the parquet summary (what the unified report reads)
    carries the internal ones (``barnes_primary_errors``). A frame already in internal
    names comes back unchanged.
    """
    inverse = {
        display: internal
        for internal, display in DISPLAY_COLUMN_MAPPING.items()
        if internal.startswith(BARNES_COLUMN_PREFIX)
    }
    rename: dict[str, str] = {}
    for column in df.columns:
        if column in inverse:
            rename[column] = inverse[column]
            continue
        match = _VISITS_DISPLAY_RE.match(str(column))
        if match is not None:
            rename[column] = f"barnes_visits_d{int(match.group(1)):02d}"
    return df.rename(columns=rename) if rename else df


def is_barnes_frame(df: pd.DataFrame) -> bool:
    """Whether the frame belongs to a Barnes project (has the ``barnes_status`` column).

    A Barnes project's summaries ALWAYS have the ``barnes_*`` columns (CONTRACTS
    section 8) and a generic project's never do, so the column is the discriminator
    for readers that only have the aggregated frame.
    """
    return "barnes_status" in to_internal_columns(df).columns


def _bool_series(series: pd.Series) -> pd.Series:
    """A True/False series where anything else (NaN, None, strings) is False."""
    return series.map(lambda v: v is True or v == 1 or str(v).lower() == "true").astype(bool)


def _numeric(df: pd.DataFrame, column: str) -> pd.Series:
    if column not in df.columns:
        return pd.Series(np.nan, index=df.index, dtype=float)
    return pd.to_numeric(df[column], errors="coerce")


def _day_key(value: Any) -> tuple[float, str]:
    """Natural sort key of a day label: ``Dia_2`` before ``Dia_10``."""
    text = str(value)
    match = re.search(r"\d+", text)
    return (float(match.group()) if match else math.inf, text)


def _sem(values: pd.Series) -> float:
    """Standard error of the mean; ``NaN`` with fewer than two values (never 0)."""
    values = values.dropna()
    if len(values) < 2:
        return float("nan")
    return float(values.std(ddof=1) / math.sqrt(len(values)))


def _mean(values: pd.Series) -> float:
    values = values.dropna()
    return float(values.mean()) if len(values) else float("nan")


def _label_groups(df: pd.DataFrame, group_col: str) -> pd.DataFrame:
    """``df`` with a null group shown as an explicit "(no group)" bucket.

    A trial whose group is null (an unassigned animal) must neither vanish nor kill
    the whole report: ``groupby(dropna=False)`` would hand back ``nan`` keys that no
    ordering lookup can match. The bucket is named, never dropped silently.
    """
    if group_col not in df.columns:
        return df
    missing = df[group_col].isna()
    if not missing.any():
        return df
    log.warning("barnes_aggregates.null_group", rows=int(missing.sum()))
    labelled = df.copy()
    labelled[group_col] = labelled[group_col].astype(object).where(~missing, _("(no group)"))
    return labelled


def _without_superseded(df: pd.DataFrame) -> pd.DataFrame:
    """``df`` without the videos a more recent one replaced (internal or display name)."""
    if _SUPERSEDED_DISPLAY in df.columns and SUPERSEDED_COLUMN not in df.columns:
        df = df.rename(columns={_SUPERSEDED_DISPLAY: SUPERSEDED_COLUMN})
    return drop_superseded(df)


def _with_v2_names(df: pd.DataFrame) -> pd.DataFrame:
    """``df`` with 8.1's ``barnes_probe_*`` columns read under their v2 names.

    A version-1 value only fills a cell the v2 column leaves empty, so a v2 trial
    always keeps its own value. :func:`metrics_version_note` says that it happened.
    """
    legacy = [old for old in LEGACY_TIDY_COLUMNS if old in df.columns]
    if not legacy:
        return df
    merged = df.copy()
    for old in legacy:
        new = LEGACY_TIDY_COLUMNS[old]
        merged[new] = (
            merged[old]
            if new not in merged.columns
            else merged[new].where(merged[new].notna(), merged[old])
        )
    return merged.drop(columns=legacy)


def _subject_column(df: pd.DataFrame, subject_col: str | None) -> str | None:
    candidates = (subject_col,) if subject_col is not None else _SUBJECT_COLUMNS
    return next((column for column in candidates if column in df.columns), None)


def _prepared(
    df: pd.DataFrame, *, group_col: str, subject_col: str | None, trial_col: str
) -> pd.DataFrame:
    """The rows every aggregate reads, keyed by animal and trial.

    Display names mapped back, replaced videos dropped, 8.1 names read as v2, and two
    columns added: the animal (``trial_aggregates.animal_key``; a row without group or
    subject is its own animal, never merged) and the trial number (``None`` when the
    frame has none, a project without trials).
    """
    frame = _with_v2_names(_without_superseded(to_internal_columns(df)))
    count = len(frame)
    subject = _subject_column(frame, subject_col)
    groups = list(frame[group_col]) if group_col in frame.columns else [None] * count
    subjects = list(frame[subject]) if subject is not None else [None] * count
    animals = [
        animal_key(group, value) or repr(("#row", position))
        for position, (group, value) in enumerate(zip(groups, subjects, strict=True))
    ]
    trials = (
        [parse_trial(value) for value in frame[trial_col]]
        if trial_col in frame.columns
        else [None] * count
    )
    return frame.assign(
        **{
            _ANIMAL: pd.Series(animals, index=frame.index, dtype=object),
            _TRIAL: pd.Series(trials, index=frame.index, dtype=object),
        }
    )


def _ok_trials(frame: pd.DataFrame, trial_type: str | None) -> pd.DataFrame:
    """The prepared trials of ``trial_type`` whose Barnes metrics were computed."""
    if "barnes_status" not in frame.columns:
        return frame.iloc[0:0]
    mask = frame["barnes_status"].astype("string") == "ok"
    if trial_type is not None and "barnes_trial_type" in frame.columns:
        mask &= frame["barnes_trial_type"].astype("string") == trial_type
    return frame.loc[mask.fillna(False)]


def _groups(
    df: pd.DataFrame, group_col: str, day_col: str | None
) -> list[tuple[Any, Any, pd.DataFrame]]:
    """``(group, day, rows)`` per block, groups in first-seen order, days naturally sorted."""
    if day_col is None or day_col not in df.columns:
        return [(g, None, rows) for g, rows in df.groupby(group_col, sort=False, dropna=False)]
    blocks = [
        (g, d, rows) for (g, d), rows in df.groupby([group_col, day_col], sort=False, dropna=False)
    ]
    order = {g: i for i, g in enumerate(dict.fromkeys(df[group_col]))}
    return sorted(blocks, key=lambda b: (order[b[0]], _day_key(b[1])))


def _animal_values(block: pd.DataFrame, values: pd.Series) -> pd.Series:
    """One value per animal of ``block``: the mean of its trials that have one."""
    return values.groupby(block[_ANIMAL], sort=False).mean().dropna()


def _curve_stats(
    block: pd.DataFrame, key: str, column: str, censored_column: str | None
) -> dict[str, Any]:
    """``n`` animals, ``n_trials``, ``n_censored`` and ``n_from_entry`` trials, mean/SEM
    over animals, observed mean."""
    values = _numeric(block, column)
    censored = (
        _bool_series(block[censored_column])
        if censored_column is not None and censored_column in block.columns
        else pd.Series(False, index=block.index)
    )
    source_column = _SOURCE_COLUMNS.get(key)
    from_entry = (
        (block[source_column].astype("string") == _FROM_ENTRY).fillna(False).astype(bool)
        if source_column is not None and source_column in block.columns
        else pd.Series(False, index=block.index)
    )
    present = values.notna()
    per_animal = _animal_values(block, values)
    return {
        "n": len(per_animal),
        "n_trials": int(present.sum()),
        "n_censored": int((censored & present).sum()),
        "n_from_entry": int((from_entry & present).sum()),
        "mean": _mean(per_animal),
        "sem": _sem(per_animal),
        "mean_observed": _mean(_animal_values(block, values.where(~censored))),
    }


# ---------------------------------------------------------------------------
# Aggregates
# ---------------------------------------------------------------------------


def _training(
    df: pd.DataFrame, group_col: str, subject_col: str | None, trial_col: str
) -> pd.DataFrame:
    prepared = _prepared(df, group_col=group_col, subject_col=subject_col, trial_col=trial_col)
    return _label_groups(_ok_trials(prepared, "training"), group_col)


def learning_curves(
    df: pd.DataFrame,
    *,
    group_col: str = "group_id",
    day_col: str | None = "day",
    subject_col: str | None = None,
    trial_col: str = TRIAL_COLUMN,
) -> pd.DataFrame:
    """Training-trial learning curves: one row per (group, day, metric).

    ``n`` counts the ANIMALS that have a value (each animal's trials of the day are
    averaged first; a missing latency is not a trial), ``n_trials`` the trials,
    ``n_censored`` the trials whose latency is the ceiling, ``mean`` / ``sem`` run over
    the animals with the values as stored (a censored latency counts at the ceiling)
    and ``mean_observed`` over the animals' uncensored trials only. An error count has
    ``n_censored == 0``. ``subject_col`` ``None`` finds ``subject`` or ``animal``.
    """
    training = _training(df, group_col, subject_col, trial_col)
    rows: list[dict[str, Any]] = []
    if group_col in training.columns:
        for group, day, block in _groups(training, group_col, day_col):
            for key, column, censored_column in LEARNING_METRICS:
                rows.append(
                    {
                        "group": group,
                        "day": day,
                        "metric": key,
                        **_curve_stats(block, key, column, censored_column),
                    }
                )
    return pd.DataFrame(rows, columns=list(_CURVE_COLUMNS))


def _session_key(day: Any, trial: int) -> tuple[tuple[float, str], int]:
    return (_day_key("" if day is None else day), trial)


def trial_learning_curves(
    df: pd.DataFrame,
    *,
    group_col: str = "group_id",
    day_col: str | None = "day",
    subject_col: str | None = None,
    trial_col: str = TRIAL_COLUMN,
) -> pd.DataFrame:
    """Training learning curves per SESSION (``D1-T1``, ``D1-T2``, ...): one row per
    (group, session, metric), with the statistics of :func:`learning_curves`.

    The trial dimension of a trials project (TASK-089): the lab runs several trials a
    day and learns within the day too. ``session_index`` is the session's place in
    recording order over the whole report. Empty without trial numbers (a project
    without trials); a row without a trial number is left out of these curves only.

    A cell is keyed by the NORMALISED day (``trial_policy.day_key``: ``1``, ``"Dia_01"``
    and ``"Day01"`` are one day, as ``session_label`` writes them), so two spellings of
    one day are one session and never two rows with one label. ``day`` shows the
    first spelling seen.
    """
    training = _training(df, group_col, subject_col, trial_col)
    if group_col not in training.columns or not training[_TRIAL].notna().any():
        return pd.DataFrame(columns=list(_TRIAL_CURVE_COLUMNS))
    days = (
        [None if pd.isna(d) else d for d in training[day_col]]
        if day_col is not None and day_col in training.columns
        else [None] * len(training)
    )
    cells: dict[tuple[Any, str | None, int], list[int]] = {}
    shown_day: dict[str | None, Any] = {}
    for position, (group, day, trial) in enumerate(
        zip(training[group_col], days, training[_TRIAL], strict=True)
    ):
        if trial is not None:
            key_day = None if day is None else day_key(day)
            shown_day.setdefault(key_day, day)
            cells.setdefault((group, key_day, trial), []).append(position)
    sessions = sorted(
        {(key_day, trial) for _g, key_day, trial in cells},
        key=lambda s: _session_key(s[0], s[1]),
    )
    index = {session: number for number, session in enumerate(sessions, start=1)}
    group_order = {g: i for i, g in enumerate(dict.fromkeys(training[group_col]))}
    rows: list[dict[str, Any]] = []
    for group, key_day, trial in sorted(
        cells, key=lambda c: (group_order[c[0]], index[(c[1], c[2])])
    ):
        block = training.iloc[cells[(group, key_day, trial)]]
        day = shown_day[key_day]
        for key, column, censored_column in LEARNING_METRICS:
            rows.append(
                {
                    "group": group,
                    "session": session_label(day, trial),
                    "session_index": index[(key_day, trial)],
                    "day": day,
                    "trial": trial,
                    "metric": key,
                    **_curve_stats(block, key, column, censored_column),
                }
            )
    return pd.DataFrame(rows, columns=list(_TRIAL_CURVE_COLUMNS))


def strategy_distribution(
    df: pd.DataFrame,
    *,
    group_col: str = "group_id",
    day_col: str | None = "day",
    subject_col: str | None = None,
    trial_col: str = TRIAL_COLUMN,
) -> pd.DataFrame:
    """Search strategy per (group, day) over training trials that have one.

    Columns ``group, day, strategy, n_strategy_trials, n_trials, n_animals, fraction``:
    a strategy is a property of a TRIAL, so this is a frequency table of TRIALS, the one
    table of this module whose counts are not animals. ``n_strategy_trials`` is the
    number of trials of that strategy, ``n_trials`` the trials with a strategy in the
    block (a trial with no strategy is not in the denominator; the 8.1 meaning of the
    column, which 8.1 scripts divide by), ``fraction`` is
    ``n_strategy_trials / n_trials`` and ``n_animals`` says how many animals the block's
    trials come from. (8.1 named the per-strategy count ``n``.)
    """
    training = _training(df, group_col, subject_col, trial_col)
    columns = [
        "group",
        "day",
        "strategy",
        "n_strategy_trials",
        "n_trials",
        "n_animals",
        "fraction",
    ]
    rows: list[dict[str, Any]] = []
    if group_col in training.columns and "barnes_strategy" in training.columns:
        for group, day, block in _groups(training, group_col, day_col):
            strategies = block["barnes_strategy"].astype("string").dropna()
            total = len(strategies)
            if not total:
                continue
            animals = int(block.loc[strategies.index, _ANIMAL].nunique())
            for strategy in STRATEGIES:
                n = int((strategies == strategy).sum())
                rows.append(
                    {
                        "group": group,
                        "day": day,
                        "strategy": strategy,
                        "n_strategy_trials": n,
                        "n_trials": total,
                        "n_animals": animals,
                        "fraction": n / total,
                    }
                )
    return pd.DataFrame(rows, columns=columns)


def probe_comparison(
    df: pd.DataFrame,
    *,
    group_col: str = "group_id",
    subject_col: str | None = None,
    trial_col: str = TRIAL_COLUMN,
) -> pd.DataFrame:
    """Probe-trial metrics per group: ``group, metric, n, mean, sem``; n = animals.

    ``first_hole_distance`` is ``|offset|`` of the first hole visited. An animal with
    several probes counts once, with the mean of its probes. A metric that is ``None``
    for a trial (no error before the target, target never reached) is not counted for
    that trial, so ``n`` can be smaller than the number of animals.
    """
    prepared = _prepared(df, group_col=group_col, subject_col=subject_col, trial_col=trial_col)
    probes = _label_groups(_ok_trials(prepared, "probe"), group_col)
    rows: list[dict[str, Any]] = []
    if group_col in probes.columns:
        for group, block in probes.groupby(group_col, sort=False, dropna=False):
            for key, column in PROBE_METRICS:
                values = _numeric(block, column)
                if key == "first_hole_distance":
                    values = values.abs()
                per_animal = _animal_values(block, values)
                rows.append(
                    {
                        "group": group,
                        "metric": key,
                        "n": len(per_animal),
                        "mean": _mean(per_animal),
                        "sem": _sem(per_animal),
                    }
                )
    return pd.DataFrame(rows, columns=["group", "metric", "n", "mean", "sem"])


def _present(value: Any) -> bool:
    return value is not None and not pd.isna(value) and str(value).strip() != ""


def _video_label(row: pd.Series, columns: Sequence[str | None], trial_col: str) -> str | None:
    """A video by its identity, ``group / day / subject / T<trial>``; ``None`` without one.

    Never the experiment id alone: a longitudinal project records the same subject
    every day under the same id.
    """
    parts = [str(row[c]) for c in columns if c is not None and c in row.index and _present(row[c])]
    if not parts:
        return None
    trial = parse_trial(row[trial_col]) if trial_col in row.index else None
    if trial is not None:
        parts.append(f"T{trial}")
    return " / ".join(parts)


def metrics_version_note(
    df: pd.DataFrame,
    *,
    group_col: str = "group_id",
    day_col: str | None = "day",
    subject_col: str | None = None,
    trial_col: str = TRIAL_COLUMN,
) -> str | None:
    """The warning for a report holding Barnes trials of an older metrics version, or ``None``.

    Version 1 (DRerio 8.1) is any computed trial whose summary has no
    ``barnes_metrics_version`` (8.1 wrote none) or one below 2; version 2 lacks the
    entry at a recording cut (metrics v3). Pooling either with the current version is
    never silent: the note names every metric whose older value differs or is missing,
    the videos (by group / day / subject / trial; the experiment id only when the frame
    has no identity) and how to update them.
    """
    frame = _without_superseded(to_internal_columns(df))
    if "barnes_status" not in frame.columns:
        return None
    ok = (frame["barnes_status"].astype("string") == "ok").fillna(False).astype(bool)
    version = _numeric(frame, VERSION_COLUMN)
    old = ok & ~(version >= METRICS_VERSION).fillna(False).astype(bool)
    if not old.any():
        return None
    version_one = old & ~(version >= 2).fillna(False).astype(bool)
    has_v1, has_v2 = bool(version_one.any()), bool((old & ~version_one).any())
    identity = (group_col, day_col, _subject_column(frame, subject_col))
    experiment = next((c for c in _EXPERIMENT_COLUMNS if c in frame.columns), None)
    videos: list[str] = []
    for _index, row in frame.loc[old].iterrows():
        label = _video_label(row, identity, trial_col)
        if label is None and experiment is not None and _present(row[experiment]):
            label = str(row[experiment])
        if label is not None:
            videos.append(label)
    log.warning("barnes_aggregates.metrics_version_old", old=int(old.sum()), total=int(ok.sum()))
    n_old, n_ok = int(old.sum()), int(ok.sum())
    parts = [_which_versions_text(n_old, n_ok, has_v1=has_v1, has_v2=has_v2)]
    if has_v1:
        parts.append(
            _(
                "These metrics of a version-1 trial differ from version {version} or are "
                "missing: the encounter latency and the distance to the encounter (when the "
                "nose poke was not detected, version 1 censored the latency at the ceiling "
                "and left the distance empty; now the burrow entry stands in for the poke, "
                "and both are empty only when the rat was already in the escape hole at the "
                "start); the primary errors (counted up to that encounter); the search "
                "strategy ('direct' allowed 3 errors, now 2); the time in the target "
                "quadrant (measured over the analysis window, now over the trial span); the "
                "first hole, its score, the first-error latency and the attempts to the "
                "target (probe trials only in version 1); and the trial span, the distance "
                "over it, the time outside the target quadrant and the undetected time, "
                "which version 1 does not have, so their n is smaller."
            ).format(version=METRICS_VERSION)
        )
    parts.append(
        _(
            "In a trial of an older version, a recording that stopped before the ceiling "
            "with the rat still at the escape hole is censored at the ceiling; version "
            "{version} counts it as an entry, dated at the rat's arrival at the hole "
            "(entry source 'recording_cut'), so its entry latency, trial span, and the "
            "distance and quadrant times over the span differ."
        ).format(version=METRICS_VERSION)
    )
    if videos:
        listed = ", ".join(videos[:_MAX_LISTED_VIDEOS])
        if len(videos) > _MAX_LISTED_VIDEOS:
            listed += f" (+{len(videos) - _MAX_LISTED_VIDEOS})"
        parts.append(
            _("Regenerate the individual reports of these videos to update them: {videos}.").format(
                videos=listed
            )
        )
    elif has_v1 and not has_v2:
        parts.append(
            _(
                "Regenerate the individual reports of the version-1 videos to update them; "
                "this report cannot name them (their summaries have no group, day, subject "
                "or experiment id)."
            )
        )
    else:
        parts.append(
            _(
                "Regenerate the individual reports of the older-version videos to update "
                "them; this report cannot name them (their summaries have no group, day, "
                "subject or experiment id)."
            )
        )
    return " ".join(parts)


def _which_versions_text(n_old: int, n_ok: int, *, has_v1: bool, has_v2: bool) -> str:
    """The note's first sentence: how many trials are older, and of which version."""
    some = n_old < n_ok
    if has_v1 and not has_v2:
        if some:
            return _(
                "{old} of {total} Barnes trials in this report were measured with version 1 "
                "of the Barnes metrics (DRerio 8.1), the others with version {version}."
            ).format(old=n_old, total=n_ok, version=METRICS_VERSION)
        return _(
            "The Barnes trials of this report were measured with version 1 of the Barnes "
            "metrics (DRerio 8.1); this version computes version {version}."
        ).format(version=METRICS_VERSION)
    if has_v2 and not has_v1:
        if some:
            return _(
                "{old} of {total} Barnes trials in this report were measured with version 2 "
                "of the Barnes metrics, the others with version {version}."
            ).format(old=n_old, total=n_ok, version=METRICS_VERSION)
        return _(
            "The Barnes trials of this report were measured with version 2 of the Barnes "
            "metrics; this version computes version {version}."
        ).format(version=METRICS_VERSION)
    if some:
        return _(
            "{old} of {total} Barnes trials in this report were measured with versions 1 "
            "(DRerio 8.1) and 2 of the Barnes metrics, the others with version {version}."
        ).format(old=n_old, total=n_ok, version=METRICS_VERSION)
    return _(
        "The Barnes trials of this report were measured with versions 1 (DRerio 8.1) and 2 "
        "of the Barnes metrics; this version computes version {version}."
    ).format(version=METRICS_VERSION)


def visit_rule_note(df: pd.DataFrame) -> str | None:
    """The warning for a report pooling Barnes trials of different visit rules, or ``None``.

    The rule (``bbox_cover`` / ``head_point``, TASK-089 S8) decides the hole visits, so
    the errors, the first hole and the strategy of trials measured with different rules
    are not comparable. A computed trial (status ``ok``) with no rule, or a blank one,
    was measured before the rule existed: ``bbox_cover``, the only rule there was.
    """
    frame = _without_superseded(to_internal_columns(df))
    if "barnes_status" not in frame.columns:
        return None
    ok = (frame["barnes_status"].astype("string") == "ok").fillna(False).astype(bool)
    if VISIT_RULE_COLUMN in frame.columns:
        rules = frame[VISIT_RULE_COLUMN].map(
            lambda value: str(value).strip() if _present(value) else LEGACY_VISIT_RULE
        )
    else:
        rules = pd.Series(LEGACY_VISIT_RULE, index=frame.index, dtype=object)
    counts = rules[ok].value_counts()
    if len(counts) < 2:
        return None
    log.warning("barnes_aggregates.visit_rules_mixed", rules=counts.to_dict())
    listed = ", ".join(f"{rule} ({int(count)})" for rule, count in sorted(counts.items()))
    return _(
        "The Barnes trials of this report were measured with different visit rules: "
        "{rules}. The rule decides which hole visits count, so the errors, the first "
        "hole, its score and the search strategy of trials measured with different "
        "rules are not comparable. Regenerate the individual reports with one rule "
        "before comparing them."
    ).format(rules=listed)


def aggregate_notes(
    df: pd.DataFrame,
    *,
    group_col: str = "group_id",
    day_col: str | None = "day",
    subject_col: str | None = None,
    trial_col: str = TRIAL_COLUMN,
) -> list[tuple[str, str]]:
    """``(topic, translated note)`` of the Barnes aggregates; ``[]`` when there is none.

    ``identity``: computed trials without group or subject, each counted as its own
    animal (the note ``trial_aggregates`` writes). ``untrialed``: in a trials project,
    computed trials without a trial number, left out of the curves by session and kept
    in the curves by day. ``metrics_version``: :func:`metrics_version_note`.
    ``visit_rule``: :func:`visit_rule_note`.
    """
    prepared = _prepared(df, group_col=group_col, subject_col=subject_col, trial_col=trial_col)
    computed = _ok_trials(prepared, None)
    notes: list[tuple[str, str]] = []
    anonymous = sum(1 for animal in computed[_ANIMAL] if str(animal).startswith("('#row'"))
    if anonymous:
        notes.append(
            (
                "identity",
                _(
                    "{count} row(s) have no group or subject: each one is counted as a "
                    "separate animal. Assign their group and subject to aggregate them "
                    "correctly."
                ).format(count=anonymous),
            )
        )
    if trial_col in computed.columns:
        identity = (group_col, day_col, _subject_column(computed, subject_col))
        experiment = next((c for c in _EXPERIMENT_COLUMNS if c in computed.columns), None)
        untrialed = [
            _video_label(row, identity, trial_col)
            or (str(row[experiment]) if experiment is not None else "N/A")
            for _index, row in computed.loc[computed[_TRIAL].isna()].iterrows()
        ]
        if untrialed:
            log.warning("barnes_aggregates.untrialed_rows", videos=untrialed)
            notes.append(
                (
                    "untrialed",
                    _(
                        "These trials have no trial number, so they are left out of the "
                        "learning curves by session; the learning curves by day include "
                        "them: {videos}."
                    ).format(videos=", ".join(untrialed[:_MAX_LISTED_VIDEOS])),
                )
            )
    note = metrics_version_note(
        df, group_col=group_col, day_col=day_col, subject_col=subject_col, trial_col=trial_col
    )
    if note is not None:
        notes.append(("metrics_version", note))
    rule_note = visit_rule_note(df)
    if rule_note is not None:
        notes.append(("visit_rule", rule_note))
    return notes


def barnes_unavailable_text(error: BaseException) -> str:
    """The line that stands for a Barnes section that could not be computed."""
    return _(
        "Barnes section unavailable: the Barnes aggregates could not be computed "
        "({error}). The rest of this report is complete; the log has the details."
    ).format(error=type(error).__name__)


def barnes_sheets(
    df: pd.DataFrame,
    *,
    group_col: str = "group_id",
    day_col: str | None = "day",
    subject_col: str | None = None,
    trial_col: str = TRIAL_COLUMN,
) -> dict[str, pd.DataFrame]:
    """The aggregate tables as workbook sheets (empty ones are left out).

    Sheet names are English persistence tokens: third-party scripts open the workbook
    by name, so they never change with the interface language. ``barnes_trial_curves``
    exists only with trial numbers, ``barnes_notes`` only with a note
    (:func:`aggregate_notes`). A failure leaves ``barnes_notes`` alone, with the
    "unavailable" line: the generic sheets are still written.
    """
    if not is_barnes_frame(df):
        return {}
    columns: dict[str, Any] = {
        "group_col": group_col,
        "subject_col": subject_col,
        "trial_col": trial_col,
    }
    try:
        tables = {
            "barnes_learning_curves": learning_curves(df, day_col=day_col, **columns),
            TRIAL_CURVES_SHEET: trial_learning_curves(df, day_col=day_col, **columns),
            "barnes_strategy": strategy_distribution(df, day_col=day_col, **columns),
            "barnes_probe": probe_comparison(df, **columns),
        }
        notes = aggregate_notes(df, day_col=day_col, **columns)
    # except Exception justified: a Barnes-only failure must cost the Barnes sheets,
    # never the workbook's generic sheets (logged with its traceback, said in a sheet).
    except Exception as error:
        log.error("barnes_aggregates.sheets_failed", error=str(error), exc_info=True)
        return {
            VERSION_NOTES_SHEET: pd.DataFrame(
                [{"topic": "unavailable", "note": barnes_unavailable_text(error)}]
            )
        }
    if notes:
        tables[VERSION_NOTES_SHEET] = pd.DataFrame(
            [{"topic": topic, "note": text} for topic, text in notes]
        )
    return {name: table for name, table in tables.items() if not table.empty}


# ---------------------------------------------------------------------------
# Figures (object-oriented matplotlib: no pyplot state, safe in any thread)
# ---------------------------------------------------------------------------


def _metric_title(key: str) -> str:
    titles: dict[str, Callable[[], str]] = {
        "encounter_latency_s": lambda: _("Encounter latency (s)"),
        "entry_latency_s": lambda: _("Entry latency (s)"),
        "primary_errors": lambda: _("Primary errors"),
        "total_errors": lambda: _("Total errors"),
        "first_hole_score": lambda: _("First hole score"),
        "first_hole_distance": lambda: _("First hole distance"),
        "first_error_latency_s": lambda: _("First error latency (s)"),
        "attempts_to_target": lambda: _("Attempts to target"),
        "target_quadrant_pct": lambda: _("Target quadrant time (%)"),
        "trial_path_length_cm": lambda: _("Distance over the trial span (cm)"),
    }
    return titles[key]() if key in titles else key


def _axis_points(curves: pd.DataFrame) -> tuple[str, list[Any], list[str]]:
    """``(column, ordered values, tick labels)`` of the x axis of a curve table.

    Sessions (``D1-T1``...) in recording order for a per-trial table, days in natural
    order otherwise.
    """
    if "session" in curves.columns:
        ordered = curves.drop_duplicates("session").sort_values("session_index")
        sessions = list(ordered["session"])
        return "session", sessions, [str(s) for s in sessions]
    days = sorted(set(curves["day"]), key=_day_key)
    return "day", days, [str(d) for d in days]


def learning_curve_figure(curves: pd.DataFrame) -> Figure | None:
    """Mean +/- SEM over animals, one line per group, one panel per metric.

    The x axis is the day (a :func:`learning_curves` table) or the session (a
    :func:`trial_learning_curves` table). A point with censored trials is drawn
    hollow and labelled ``k/n`` (censored of the trials): its mean counts those
    trials at the ceiling and is a lower bound. ``None`` when there is nothing to draw.

    A block without a day (an undated video: ``<NA>`` in the unified report's
    nullable-integer ``day``) has no place on a day axis. It stays in the tables
    and is left off the figure; drawn, it would sit at day index 0.
    """
    if "session" not in curves.columns and "day" in curves.columns:
        curves = curves[curves["day"].notna()]
    if curves.empty:
        return None
    axis, points, labels = _axis_points(curves)
    columns = 2
    panels = math.ceil(len(LEARNING_METRICS) / columns)
    figure = Figure(figsize=(9.0, 3.2 * panels + 0.5), layout="constrained")
    axes = figure.subplots(panels, columns).ravel()
    groups = list(dict.fromkeys(curves["group"]))
    for ax, (key, _column, _censored) in zip(axes, LEARNING_METRICS, strict=True):
        ax.set_title(_metric_title(key), fontsize=10)
        for index, group in enumerate(groups):
            rows = curves[(curves["metric"] == key) & (curves["group"] == group)]
            rows = rows.sort_values(axis, key=lambda s: s.map(points.index))
            x = [points.index(value) for value in rows[axis]]
            colour = f"C{index % 10}"
            ax.plot(x, rows["mean"], color=colour, marker="o", label=str(group))
            # An error bar only where the SEM is defined: with one animal it is not
            # zero, it does not exist, and a zero-length bar would claim it is.
            defined = rows["sem"].notna().to_numpy()
            if defined.any():
                ax.errorbar(
                    [xi for xi, ok in zip(x, defined, strict=True) if ok],
                    rows["mean"][defined],
                    yerr=rows["sem"][defined],
                    fmt="none",
                    ecolor=colour,
                    capsize=3,
                )
            for xi, (_idx, row) in zip(x, rows.iterrows(), strict=True):
                if row["n_censored"] > 0 and not math.isnan(row["mean"]):
                    ax.plot(xi, row["mean"], "o", mfc="white", mec=colour, ms=9, zorder=3)
                    ax.annotate(
                        f"{int(row['n_censored'])}/{int(row['n_trials'])}",
                        (xi, row["mean"]),
                        textcoords="offset points",
                        xytext=(0, 8),
                        ha="center",
                        fontsize=7,
                    )
        if points:
            ax.set_xticks(range(len(points)), labels, fontsize=8)
        ax.set_ylim(bottom=0)
        ax.grid(alpha=0.3)
    axes[0].legend(fontsize=8, title=_("Group"), title_fontsize=8)
    figure.suptitle(
        _("Learning curves (mean ± SEM over animals; hollow = censored trials, k/n)"),
        fontsize=11,
    )
    return figure


def strategy_figure(distribution: pd.DataFrame) -> Figure | None:
    """Stacked bars of the strategy fractions, one bar per (group, day)."""
    if distribution.empty:
        return None
    labels: list[str] = []
    blocks: list[pd.DataFrame] = []
    for (group, day), block in distribution.groupby(["group", "day"], sort=False, dropna=False):
        labels.append(f"{group}\n{day}" if day is not None and not pd.isna(day) else str(group))
        blocks.append(block)
    figure = Figure(figsize=(max(5.5, 0.9 * len(labels) + 2.5), 4.5), layout="constrained")
    ax = figure.subplots()
    colours = {"direct": "#2e7d32", "serial": "#f9a825", "random": "#c62828"}
    bottoms = np.zeros(len(blocks))
    for strategy in STRATEGIES:
        heights = np.array(
            [float(b.loc[b["strategy"] == strategy, "fraction"].sum()) for b in blocks]
        )
        ax.bar(
            range(len(blocks)),
            heights,
            bottom=bottoms,
            color=colours[strategy],
            label=_strategy_title(strategy),
        )
        bottoms += heights
    for index, block in enumerate(blocks):
        ax.annotate(
            _("trials: {trials}\nanimals: {animals}").format(
                trials=int(block["n_trials"].iloc[0]),
                animals=int(block["n_animals"].iloc[0]),
            ),
            (index, 1.0),
            textcoords="offset points",
            xytext=(0, 3),
            ha="center",
            fontsize=8,
        )
    ax.set_xticks(range(len(labels)), labels, fontsize=8)
    ax.set_ylim(0, 1.18)
    ax.set_ylabel(_("Fraction of trials"))
    ax.set_title(_("Search strategy by group and day"), fontsize=11)
    ax.legend(fontsize=8, loc="upper left", bbox_to_anchor=(1.01, 1.0))
    return figure


def _strategy_title(strategy: str) -> str:
    titles: dict[str, Callable[[], str]] = {
        "direct": lambda: _("Direct"),
        "serial": lambda: _("Serial"),
        "random": lambda: _("Random"),
    }
    return titles[strategy]()


def probe_figure(probe: pd.DataFrame) -> Figure | None:
    """Mean +/- SEM per group for the first-hole score and the target-quadrant time."""
    if probe.empty:
        return None
    figure = Figure(figsize=(8.0, 3.8), layout="constrained")
    axes = figure.subplots(1, 2)
    groups = list(dict.fromkeys(probe["group"]))
    for ax, key in zip(axes, ("first_hole_score", "target_quadrant_pct"), strict=True):
        rows = probe[probe["metric"] == key].set_index("group").reindex(groups)
        # A group with no value has no bar (NaN height), not a zero-height one.
        ax.bar(
            range(len(groups)),
            rows["mean"],
            color=[f"C{i % 10}" for i in range(len(groups))],
        )
        defined = rows["sem"].notna().to_numpy()
        if defined.any():
            ax.errorbar(
                [i for i, ok in enumerate(defined) if ok],
                rows["mean"][defined],
                yerr=rows["sem"][defined],
                fmt="none",
                ecolor="black",
                capsize=4,
            )
        for index, group in enumerate(groups):
            n = rows.loc[group, "n"]
            ax.annotate(
                f"n={0 if pd.isna(n) else int(n)}",
                (index, 0),
                textcoords="offset points",
                xytext=(0, 3),
                ha="center",
                fontsize=8,
            )
        ax.set_xticks(range(len(groups)), [str(g) for g in groups], fontsize=8)
        ax.set_title(_metric_title(key), fontsize=10)
        ax.grid(axis="y", alpha=0.3)
    figure.suptitle(_("Probe trial by group (mean ± SEM)"), fontsize=11)
    return figure


# ---------------------------------------------------------------------------
# Word rendering (shared by the unified and the partial report)
# ---------------------------------------------------------------------------


def _mean_sem(mean: Any, sem: Any, *, digits: int = 2) -> str:
    """``mean ± sem``; an empty mean is N/A and an undefined SEM is left out."""
    if mean is None or pd.isna(mean):
        return _("N/A")
    text = f"{float(mean):.{digits}f}"
    if sem is None or pd.isna(sem):
        return text
    return f"{text} ± {float(sem):.{digits}f}"


def _curve_cell(row: pd.Series, *, latency: bool) -> str:
    text = _mean_sem(row["mean"], row["sem"])
    if latency and row["n_censored"] > 0:
        text += " " + _("[{censored}/{n} censored]").format(
            censored=int(row["n_censored"]), n=int(row["n_trials"])
        )
    if row.get("n_from_entry", 0) > 0:
        text += " " + _("[encounter from the entry: {count}/{n}]").format(
            count=int(row["n_from_entry"]), n=int(row["n_trials"])
        )
    return text


def _add_figure(document: DocxDocument, figure: Figure | None, width: float = 6.0) -> None:
    if figure is None:
        return
    buffer = io.BytesIO()
    figure.savefig(buffer, format="png", dpi=200)
    buffer.seek(0)
    document.add_picture(buffer, width=Inches(width))


def _same(a: Any, b: Any) -> bool:
    """``a`` and ``b`` are the same label, two missing ones included. Never ``a == b``
    alone: with ``<NA>`` on either side that is NA, not a boolean."""
    if pd.isna(a) or pd.isna(b):
        return bool(pd.isna(a) and pd.isna(b))
    return bool(a == b)


def _day_text(day: Any) -> str:
    return "" if day is None or pd.isna(day) else str(day)


def _render_curve_table(document: DocxDocument, curves: pd.DataFrame) -> None:
    """One row per block (group and day, or group and session), one column per metric.

    ``Animals`` is the number of animals of the block (the largest ``n`` of its
    metrics: a metric missing for some animals has a smaller one).
    """
    axis = "session" if "session" in curves.columns else "day"
    blocks = curves[["group", axis]].drop_duplicates()
    axis_title = _("Session") if axis == "session" else _("Day")
    headers = [_("Group"), axis_title, _("Animals")] + [
        _metric_title(key) for key, _column, _censored in LEARNING_METRICS
    ]
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for cell, title in zip(table.rows[0].cells, headers, strict=True):
        cell.text = title
    for _index, block in blocks.iterrows():
        rows = curves[
            (curves["group"] == block["group"])
            & curves[axis].map(lambda value, wanted=block[axis]: _same(value, wanted)).astype(bool)
        ]
        cells = table.add_row().cells
        cells[0].text = str(block["group"])
        cells[1].text = _day_text(block[axis])
        cells[2].text = str(int(rows["n"].max())) if len(rows) else "0"
        for position, (key, _column, censored_column) in enumerate(LEARNING_METRICS, start=3):
            match = rows[rows["metric"] == key]
            cells[position].text = (
                _curve_cell(match.iloc[0], latency=censored_column is not None)
                if len(match)
                else _("N/A")
            )


def _render_strategy_table(document: DocxDocument, distribution: pd.DataFrame) -> None:
    headers = [_("Group"), _("Day"), _("Trials"), _("Animals")] + [
        _strategy_title(s) for s in STRATEGIES
    ]
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for cell, title in zip(table.rows[0].cells, headers, strict=True):
        cell.text = title
    for (group, day), block in distribution.groupby(["group", "day"], sort=False, dropna=False):
        cells = table.add_row().cells
        cells[0].text = str(group)
        cells[1].text = _day_text(day)
        cells[3].text = str(int(block["n_animals"].iloc[0]))
        cells[2].text = str(int(block["n_trials"].iloc[0]))
        for position, strategy in enumerate(STRATEGIES, start=4):
            row = block[block["strategy"] == strategy].iloc[0]
            share = 100.0 * float(row["fraction"])
            cells[position].text = f"{int(row['n_strategy_trials'])} ({share:.0f}%)"


def _render_probe_table(document: DocxDocument, probe: pd.DataFrame) -> None:
    keys = [key for key, _column in PROBE_METRICS]
    headers = [_("Group")] + [_metric_title(key) for key in keys]
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for cell, title in zip(table.rows[0].cells, headers, strict=True):
        cell.text = title
    for group in dict.fromkeys(probe["group"]):
        cells = table.add_row().cells
        cells[0].text = str(group)
        for position, key in enumerate(keys, start=1):
            rows = probe[(probe["group"] == group) & (probe["metric"] == key)]
            if rows.empty:
                cells[position].text = _("N/A")
                continue
            row = rows.iloc[0]
            cells[position].text = (
                f"{_mean_sem(row['mean'], row['sem'])} (n={int(row['n'])})"
                if row["n"]
                else _("N/A")
            )


def render_barnes_aggregates(
    document: DocxDocument,
    df: pd.DataFrame,
    *,
    group_col: str = "group_id",
    day_col: str | None = "day",
    subject_col: str | None = None,
    trial_col: str = TRIAL_COLUMN,
    with_figures: bool = True,
) -> bool:
    """Append the Barnes aggregates to ``document``; ``False`` when ``df`` is not Barnes.

    Nothing is written for a generic frame. For a Barnes frame the section is always
    written (a Barnes project with no computed trial says so), so a reader never has to
    guess whether the aggregates were skipped. Its notes come first
    (:func:`aggregate_notes`). A failure leaves the heading and the "unavailable"
    line: the rest of the document is still written.
    """
    if not is_barnes_frame(df):
        return False
    document.add_heading(_("Barnes Maze Results"), level=2)
    try:
        _render_barnes_body(
            document,
            df,
            group_col=group_col,
            day_col=day_col,
            subject_col=subject_col,
            trial_col=trial_col,
            with_figures=with_figures,
        )
    # except Exception justified: a Barnes-only failure must cost the Barnes section,
    # never the generic report around it (logged with its traceback, said in place).
    except Exception as error:
        log.error("barnes_aggregates.section_failed", error=str(error), exc_info=True)
        document.add_paragraph(barnes_unavailable_text(error))
    return True


def _render_barnes_body(
    document: DocxDocument,
    df: pd.DataFrame,
    *,
    group_col: str,
    day_col: str | None,
    subject_col: str | None,
    trial_col: str,
    with_figures: bool,
) -> None:
    columns: dict[str, Any] = {
        "group_col": group_col,
        "subject_col": subject_col,
        "trial_col": trial_col,
    }
    # Every table first: a failure then writes nothing half-way.
    notes = aggregate_notes(df, day_col=day_col, **columns)
    curves = learning_curves(df, day_col=day_col, **columns)
    trial_curves = trial_learning_curves(df, day_col=day_col, **columns)
    strategies = strategy_distribution(df, day_col=day_col, **columns)
    probes = probe_comparison(df, **columns)
    for _topic, text in notes:
        document.add_paragraph(text)
    if curves.empty and strategies.empty and probes.empty:
        document.add_paragraph(_("No Barnes trial with computed metrics is in this report."))
        return

    if not curves.empty:
        document.add_heading(_("Learning curves"), level=3)
        document.add_paragraph(
            _(
                "Training trials, mean ± SEM per group and day over the animals (n = "
                "animals: each animal's trials are averaged first). A censored latency "
                "(the event did not happen before the end of the trial) is counted at "
                "the trial ceiling: it is a lower bound, not a measurement. The number "
                "of censored trials is shown next to each latency."
            )
        )
        _render_curve_table(document, curves)
        if with_figures and curves["day"].nunique(dropna=True) > 1:
            _add_figure(document, learning_curve_figure(curves))
    if not trial_curves.empty:
        document.add_heading(_("Learning curves by trial"), level=3)
        document.add_paragraph(
            _(
                "Training trials, mean ± SEM per group and session (D<day>-T<trial>, in "
                "recording order) over the animals."
            )
        )
        _render_curve_table(document, trial_curves)
        if with_figures and trial_curves["session"].nunique() > 1:
            _add_figure(document, learning_curve_figure(trial_curves))
    if not strategies.empty:
        document.add_heading(_("Search strategy"), level=3)
        document.add_paragraph(
            _(
                "Training trials with a strategy, per group and day. Unlike the curves, "
                "these counts are TRIALS (a strategy belongs to a trial); the Animals "
                "column says how many animals they come from."
            )
        )
        _render_strategy_table(document, strategies)
        if with_figures:
            _add_figure(document, strategy_figure(strategies), width=5.5)
    if not probes.empty:
        document.add_heading(_("Probe trial"), level=3)
        _render_probe_table(document, probes)
        if with_figures:
            _add_figure(document, probe_figure(probes), width=5.5)


def render_barnes_per_animal(
    document: DocxDocument,
    df: pd.DataFrame,
    *,
    animal_col: str = "animal",
    trial_col: str = TRIAL_COLUMN,
) -> bool:
    """One row per trial of each animal with its headline Barnes metrics (partial report).

    ``False`` for a generic frame (nothing written). A censored latency is written as
    ``>= value`` and a missing one as N/A: neither is ever shown as ``0``. The strategy
    says whether a researcher corrected it. A replaced video is not listed. The trial
    number column exists only in a trials project.
    """
    if not is_barnes_frame(df):
        return False
    frame = _with_v2_names(_without_superseded(to_internal_columns(df)))
    document.add_heading(_("Barnes Maze Results per Animal"), level=2)
    if animal_col not in frame.columns or frame.empty:
        document.add_paragraph(_("No Barnes trial with computed metrics is in this report."))
        return True

    with_trial = trial_col in frame.columns
    headers: list[str] = [_("Animal")]
    if with_trial:
        headers.append(_("Trial"))
    headers += [
        _("Trial type"),
        _("Encounter latency (s)"),
        _("Entry latency (s)"),
        _("Primary errors"),
        _("Total errors"),
        _("First hole score"),
        _("Search strategy"),
    ]
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for cell, title in zip(table.rows[0].cells, headers, strict=True):
        cell.text = title
    for _index, row in frame.iterrows():
        cells = table.add_row().cells
        cells[0].text = str(row[animal_col])
        values = cells[1:]
        if with_trial:
            trial = parse_trial(row[trial_col])
            values[0].text = _("N/A") if trial is None else str(trial)
            values = values[1:]
        if str(row.get("barnes_status")) != "ok":
            values[0].text = _("Status: {status}").format(status=row.get("barnes_status"))
            for cell in values[1:]:
                cell.text = _("N/A")
            continue
        _fill_animal_row(values, row)
    return True


def _fill_animal_row(cells: Sequence[Any], row: pd.Series) -> None:
    cells[0].text = _trial_text(row.get("barnes_trial_type"))
    cells[1].text = _latency_cell(
        row.get("barnes_encounter_latency_s"), row.get("barnes_encounter_censored")
    )
    cells[2].text = _latency_cell(
        row.get("barnes_entry_latency_s"), row.get("barnes_entry_censored")
    )
    cells[3].text = _count_cell(row.get("barnes_primary_errors"))
    cells[4].text = _count_cell(row.get("barnes_total_errors"))
    cells[5].text = _count_cell(row.get("barnes_first_hole_score"))
    cells[6].text = _strategy_cell(row.get("barnes_strategy"), row.get("barnes_strategy_source"))


def _trial_text(trial_type: Any) -> str:
    if trial_type == "probe":
        return _("Probe")
    if trial_type == "training":
        return _("Training")
    return _("N/A")


def _latency_cell(value: Any, censored: Any) -> str:
    if value is None or pd.isna(value):
        return _("N/A")
    if censored is True or str(censored).lower() == "true":
        return _("≥ {value:.2f} s (censored)").format(value=float(value))
    return f"{float(value):.2f}"


def _count_cell(value: Any) -> str:
    return _("N/A") if value is None or pd.isna(value) else str(int(value))


def _strategy_cell(strategy: Any, source: Any) -> str:
    if strategy is None or pd.isna(strategy):
        return _("N/A")
    label = _strategy_title(str(strategy)) if str(strategy) in STRATEGIES else str(strategy)
    return _("{strategy} (corrected)").format(strategy=label) if source == "manual" else label
