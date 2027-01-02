"""Validate and calibrate the Barnes-maze metrics against the lab's manual scoring (#633).

The lab scores each trial by hand and keeps the numbers in spreadsheets (latencies of
encounter and entry, search strategy, probe). This tool puts the app's numbers next to
them and says how well they agree, so the provisional ``BarnesParams`` thresholds can be
calibrated on evidence instead of guessed. Full guide: ``docs/tasks/v8.1/barnes/VALIDATION.md``.

Modes (``python scripts/barnes_validation.py <mode> --help``)::

    init-mapping  Write a documented example mapping file (the layout of the lab's sheets).
    validate      Compare the lab sheets with the app's unified report (``--unified``).
    recompute     Re-run ONLY the analysis on existing results (``--results-root``), with
                  optional BarnesParams overrides (``--set key=value``); with a mapping,
                  validate the result. Never runs detection and never writes into the
                  results: the analysis runs on private copies of the trajectories.
    calibrate     Grid-search the thresholds on a calibration subset, report the agreement
                  on a held-out subset, and print a suggested ``protocol_params.barnes``
                  block. Never overwrites the project's settings. ``--cv loso`` adds a
                  leave-one-animal-out cross-validation inside the calibration set.
    import-annotations   Check a manual annotation (events and body points) against the results
                  it describes; the held-out animals of ``--split-file`` are never read.
    compare-annotations  Lab, annotator and tool on the annotated videos, and what the box does
                  while the rat is still (#651).

Conventions that hold in every report:

* **App minus lab**: every difference is ``app - lab``.
* **Censored values are not observations.** A latency of 240 s means "did not happen within
  the ceiling" (the lab's rule for rats that do not enter or are placed by hand; the app's
  ``*_censored`` flag). Agreement statistics are computed on pairs where BOTH sides observed
  the event; the censoring agreement is reported on its own, and a second, clearly labelled
  "ceiling-imputed" view keeps the censored pairs at the ceiling so the effect is visible.
* **Strategy is compared with the app's automatic result** (``barnes_strategy_auto``), never
  with the manually corrected one: a correction made by looking at the lab's answer would
  leak it into the comparison.
* Rows are matched by group/day/subject (or by a video path of two or more components),
  never by an ambiguous basename; rows with no counterpart are listed on both sides.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import sys
import tempfile
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from datetime import time as dt_time
from itertools import product
from pathlib import Path
from typing import Any, Final, Protocol

import numpy as np
import pandas as pd
import structlog
import yaml
from scipy import stats as sp_stats

logger = structlog.get_logger()

# =============================================================================
# Constants
# =============================================================================

#: Protocol ceiling (s): the lab scores "did not enter / placed by hand" as this.
DEFAULT_CENSOR_AT_S: Final = 240.0
_CENSOR_TOLERANCE_S: Final = 1e-6

SHEET_NAMES: Final = ("latencies", "strategy", "probe", "spatial")

#: Canonical columns a lab sheet may map, per sheet. ``video``/``group``/``day``/``subject``
#: identify the row; ``start_time_s`` is the manual START.
SHEET_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "latencies": (
        "video",
        "group",
        "day",
        "subject",
        "trial",
        "start_time_s",
        "encounter_latency_s",
        "entry_latency_s",
        "encounter_censored",
        "entry_censored",
        "primary_errors",
        "total_errors",
    ),
    "strategy": ("video", "group", "day", "subject", "trial", "start_time_s", "strategy"),
    "probe": (
        "video",
        "group",
        "day",
        "subject",
        "trial",
        "start_time_s",
        "first_hole_score",
        "first_error_latency_s",
        "attempts",
    ),
    #: Where the rat spent the trial: time in / outside the target quadrant, path length.
    "spatial": (
        "video",
        "group",
        "day",
        "subject",
        "trial",
        "start_time_s",
        "target_quadrant_time_s",
        "outside_quadrant_time_s",
        "path_length_cm",
    ),
}
_IDENTITY_FIELDS: Final = ("video", "group", "day", "subject", "trial")
_KEY_FIELDS: Final = ("group", "day", "subject", "trial")
_TIME_FIELDS: Final = (
    "start_time_s",
    "encounter_latency_s",
    "entry_latency_s",
    "first_error_latency_s",
    "target_quadrant_time_s",
    "outside_quadrant_time_s",
)
_COUNT_FIELDS: Final = ("primary_errors", "total_errors", "first_hole_score", "attempts")
#: Names an older mapping may still use for a lab field: read as the canonical one.
_LAB_FIELD_ALIASES: Final = {"probe_score": "first_hole_score"}
#: Plain numbers (a distance in cm), read with the decimal comma tolerated.
_NUMBER_FIELDS: Final = ("path_length_cm",)
_FLAG_FIELDS: Final = ("encounter_censored", "entry_censored")

#: Metric fields (not identity) each sheet needs at least one of.
_METRIC_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    name: tuple(f for f in fields if f not in _IDENTITY_FIELDS and f != "start_time_s")
    for name, fields in SHEET_FIELDS.items()
}

STRATEGY_LABELS: Final = ("direct", "serial", "random")
_DEFAULT_STRATEGY_MAP: Final[dict[str, str]] = {
    "direct": "direct",
    "direta": "direct",
    "direto": "direct",
    "serial": "serial",
    "seriada": "serial",
    "serializada": "serial",
    "random": "random",
    "aleatoria": "random",
    "aleatorio": "random",
    "randomica": "random",
    "randomico": "random",
}
_TRUE_TOKENS: Final = frozenset({"1", "true", "sim", "s", "yes", "y", "x", "verdadeiro"})
_FALSE_TOKENS: Final = frozenset({"0", "false", "nao", "n", "no", "falso"})

#: Canonical app columns, in order.
APP_COLUMNS: Final = (
    "group",
    "day",
    "subject",
    "trial",
    "experiment_id",
    "video_path",
    "status",
    "trial_type",
    "t_start_s",
    "encounter_latency_s",
    "encounter_censored",
    "entry_latency_s",
    "entry_censored",
    "primary_errors",
    "total_errors",
    "strategy_auto",
    "strategy",
    "first_hole_score",
    "first_error_latency_s",
    "attempts_to_target",
    "target_quadrant_time_s",
    "outside_quadrant_time_s",
    "path_length_cm",
    # TASK-089 S8: the rule that decided the visits (``bbox_cover`` / ``head_point``).
    "visit_rule",
    # S8 review: the share of a head_point trial judged by the body centre (blank otherwise).
    "head_point_fallback_fraction",
)
_APP_NUMERIC: Final = (
    "t_start_s",
    "encounter_latency_s",
    "entry_latency_s",
    "primary_errors",
    "total_errors",
    "first_hole_score",
    "first_error_latency_s",
    "attempts_to_target",
    "target_quadrant_time_s",
    "outside_quadrant_time_s",
    "path_length_cm",
    "head_point_fallback_fraction",
)
_APP_FLAGS: Final = ("encounter_censored", "entry_censored")
#: Who a row is (kept when a recompute fills in the metrics).
IDENTITY_APP_COLUMNS: Final = ("group", "day", "subject", "trial", "experiment_id", "video_path")

#: Where each canonical app column lives in the app's unified summary (``.parquet`` has the
#: raw names; override any of them with ``app.columns`` in the mapping file).
UNIFIED_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "group": ("group", "group_id"),
    "day": ("day",),
    "subject": ("subject",),
    "trial": ("trial",),
    "experiment_id": ("experiment_id",),
    "video_path": ("video_path",),
    "status": ("barnes_status",),
    "trial_type": ("barnes_trial_type",),
    "t_start_s": ("window_start_s",),
    "encounter_latency_s": ("barnes_encounter_latency_s",),
    "encounter_censored": ("barnes_encounter_censored",),
    "entry_latency_s": ("barnes_entry_latency_s",),
    "entry_censored": ("barnes_entry_censored",),
    "primary_errors": ("barnes_primary_errors",),
    "total_errors": ("barnes_total_errors",),
    "strategy_auto": ("barnes_strategy_auto",),
    "strategy": ("barnes_strategy",),
    # The v2 names (CONTRACTS trials §6) first, then the 8.1 ones: a report written by either
    # version reads. They are computed in every trial from v2 on, in probe trials only before.
    "first_hole_score": ("barnes_first_hole_score", "barnes_probe_first_hole_score"),
    "first_error_latency_s": (
        "barnes_first_error_latency_s",
        "barnes_probe_first_error_latency_s",
    ),
    "attempts_to_target": ("barnes_attempts_to_target", "barnes_probe_attempts_to_target"),
    "target_quadrant_time_s": ("barnes_target_quadrant_time_s",),
    # Only a v2 report has it: against an older one the column is listed as missing.
    "outside_quadrant_time_s": ("barnes_outside_quadrant_time_s",),
    # v2: the whole trial. Before: START -> entry only (a different quantity, said in the notes).
    "path_length_cm": ("barnes_trial_path_length_cm", "barnes_entry_path_cm"),
    # TASK-089 S8. A report without the column predates the rule: its visits are bbox_cover.
    "visit_rule": ("barnes_visit_rule",),
    "head_point_fallback_fraction": ("barnes_head_point_fallback_fraction",),
}
#: The only visit rule an app version without ``barnes_visit_rule`` knew.
LEGACY_VISIT_RULE: Final = "bbox_cover"
#: Metric keys of ``report["protocol_metrics"]``: the v2 name first, the 8.1 one as a fallback.
_METRIC_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "first_hole_score": ("first_hole_score", "probe_first_hole_score"),
    "first_error_latency_s": ("first_error_latency_s", "probe_first_error_latency_s"),
    "attempts_to_target": ("attempts_to_target", "probe_attempts_to_target"),
    "path_length_cm": ("trial_path_length_cm", "entry_path_length_cm"),
    "target_quadrant_time_s": ("target_quadrant_time_s",),
    "outside_quadrant_time_s": ("outside_quadrant_time_s",),
    "head_point_fallback_fraction": ("head_point_fallback_fraction",),
}

_ID_PREFIX_RE: Final = re.compile(
    r"^(?:grupo|group|dia|day|sujeito|subject|animal|rato|rat|tentativa|trial)[\s_\-]*",
    re.IGNORECASE,
)
_FOLDER_RE: Final[dict[str, re.Pattern[str]]] = {
    "group": re.compile(r"^(?:grupo|group)[\s_\-]*(.+)$", re.IGNORECASE),
    "day": re.compile(r"^(?:dia|day)[\s_\-]*(.+)$", re.IGNORECASE),
    "subject": re.compile(r"^(?:sujeito|subject)[\s_\-]*(.+)$", re.IGNORECASE),
}
#: The trial folder the app writes (CONTRACTS section 3): ``Tentativa_N``, unpadded - a padded
#: ``Tentativa_01`` is read too. Anything else (``Trials_pilot``, ``Tentativa_x``) is not one.
_TRIAL_FOLDER_RE: Final = re.compile(r"^(?:tentativa|trial)_(\d+)$", re.IGNORECASE)
#: A trial number written into an experiment id or a video path (``..._Trial_2``, ``Tentativa 3``).
_TRIAL_NAME_RE: Final = re.compile(r"(?:trial|tentativa)[\s_\-]*(\d+)", re.IGNORECASE)
#: ``..._t2``: how a live session of a project with trials is named (``day1_g_s_t2``).
_TRIAL_SUFFIX_RE: Final = re.compile(r"[_\-]t(\d+)$", re.IGNORECASE)
_NAME_GROUPS: Final = ("group", "day", "subject", "trial")
_TRAJECTORY_PREFIX: Final = "3_CoordMovimento_"
_ARENA_PREFIX: Final = "1_ProcessingArea_"
_ROIS_PREFIX: Final = "2_AreasOfInterest_"

# =============================================================================
# Small utilities
# =============================================================================


class ValidationInputError(ValueError):
    """The mapping file, a sheet or an app file cannot be used (CLI exit code 2)."""


def fold(text: Any) -> str:
    """Lower-case, accent-free, single-spaced form of ``text`` (for tolerant comparisons)."""
    decomposed = unicodedata.normalize("NFKD", str(text))
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(plain.casefold().split())


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def normalize_token(value: Any) -> str | None:
    """Canonical form of a group/day/subject value so lab and app spellings meet.

    ``"Dia_1"``, ``"dia 1"``, ``1``, ``1.0`` and ``"01"`` all become ``"1"``;
    ``"Grupo_CBD"`` and ``"cbd"`` become ``"cbd"``. ``None`` for blank values.
    """
    if _is_missing(value):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = fold(value)
    text = _ID_PREFIX_RE.sub("", text).strip(" _-")
    text = re.sub(r"[\s_\-]+", "_", text)
    if not text:
        return None
    if text.isdigit():
        return str(int(text))
    return text


def path_parts(value: Any) -> tuple[str, ...]:
    """Folded components of a path, the last one without its extension.

    Windows and POSIX separators are both honoured, so a path copied from the lab's
    spreadsheet compares equal to the app's.
    """
    if _is_missing(value):
        return ()
    text = str(value).strip().replace("\\", "/")
    parts = [fold(p) for p in text.split("/") if p.strip() and p.strip() != "."]
    if not parts:
        return ()
    last = parts[-1]
    dot = last.rfind(".")
    if dot > 0 and len(last) - dot <= 5:
        parts[-1] = last[:dot]
    return tuple(p for p in parts if not re.fullmatch(r"[a-z]:", p))


def parse_seconds(value: Any) -> float:
    """A time in seconds from a spreadsheet cell; ``nan`` when it is not a time.

    Accepts numbers (seconds), ``"83,5"``, ``"1:23.5"`` / ``"0:01:23"`` (clock form) and
    the time/duration objects Excel cells arrive as. A trailing ``s`` is ignored.
    """
    if _is_missing(value) or isinstance(value, bool):
        return math.nan
    if isinstance(value, int | float | np.integer | np.floating):
        number = float(value)
        return number if math.isfinite(number) else math.nan
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, datetime):
        value = value.time()
    if isinstance(value, dt_time):
        return value.hour * 3600.0 + value.minute * 60.0 + value.second + value.microsecond / 1e6
    text = str(value).strip().lower().rstrip("s").strip().replace(",", ".")
    if not text:
        return math.nan
    try:
        if ":" in text:
            seconds = 0.0
            for chunk in text.split(":"):
                seconds = seconds * 60.0 + float(chunk)
            return seconds
        return float(text)
    except ValueError:
        return math.nan


def parse_number(value: Any) -> float:
    """A plain number from a spreadsheet cell (``915.2``, ``915,2``); ``nan`` when it is not one."""
    if _is_missing(value) or isinstance(value, bool):
        return math.nan
    if isinstance(value, int | float | np.integer | np.floating):
        number = float(value)
        return number if math.isfinite(number) else math.nan
    try:
        number = float(str(value).strip().replace(",", "."))
    except ValueError:
        return math.nan
    return number if math.isfinite(number) else math.nan


def parse_flag(value: Any) -> bool | None:
    """``True``/``False`` for a yes/no cell, ``None`` when blank or unrecognised."""
    if _is_missing(value):
        return None
    if isinstance(value, bool | np.bool_):
        return bool(value)
    if isinstance(value, int | float | np.integer | np.floating):
        return bool(value) if value in (0, 1) else None
    token = fold(value)
    if token in _TRUE_TOKENS:
        return True
    if token in _FALSE_TOKENS:
        return False
    return None


def jsonable(value: Any) -> Any:
    """``value`` with numpy/pandas scalars unwrapped and non-finite floats as ``None``."""
    if isinstance(value, Mapping):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return [jsonable(v) for v in value.tolist()]
    if isinstance(value, np.bool_ | bool):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, float | np.floating):
        number = float(value)
        return number if math.isfinite(number) else None
    return value


# =============================================================================
# Statistics (pure)
# =============================================================================

_NAN: Final = math.nan

#: Anything numpy can turn into a float vector.
Numbers = Sequence[float] | np.ndarray


@dataclass(frozen=True)
class BlandAltman:
    """Bland-Altman agreement of two measurements of the same quantity.

    Differences are ``app - lab``. ``bias`` is their mean; the 95 % limits of agreement are
    ``bias ± 1.96 · sd_diff`` (Bland & Altman 1986), where ``sd_diff`` is the sample
    standard deviation (ddof = 1). ``bias_ci_*`` is the t-based 95 % interval of the bias.
    """

    n: int
    bias: float
    sd_diff: float
    loa_lower: float
    loa_upper: float
    bias_ci_lower: float
    bias_ci_upper: float
    mean_abs_diff: float


@dataclass(frozen=True)
class IccResult:
    """ICC(2,1): two-way random effects, absolute agreement, single measurement.

    Shrout & Fleiss (1979) case 2 / McGraw & Wong (1996) "A,1", with the two "raters"
    being the lab and the app. With ``n`` pairs and ``k = 2`` raters::

        MSR = between-pairs mean square   MSC = between-raters mean square
        MSE = residual mean square
        ICC(2,1) = (MSR - MSE) / (MSR + (k - 1) MSE + k (MSC - MSE) / n)

    The 95 % interval uses the F approximation of McGraw & Wong. Absolute agreement means a
    constant offset between lab and app LOWERS the ICC (unlike consistency forms).
    """

    n: int
    icc: float
    ci_lower: float
    ci_upper: float


def bland_altman(app: Numbers, lab: Numbers) -> BlandAltman:
    """Bland-Altman statistics of paired ``app`` and ``lab`` values (NaN pairs dropped)."""
    a, b = _paired(app, lab)
    n = len(a)
    if n == 0:
        return BlandAltman(0, _NAN, _NAN, _NAN, _NAN, _NAN, _NAN, _NAN)
    diff = a - b
    bias = float(diff.mean())
    mad = float(np.abs(diff).mean())
    if n < 2:
        return BlandAltman(n, bias, _NAN, _NAN, _NAN, _NAN, _NAN, mad)
    sd = float(diff.std(ddof=1))
    half = float(sp_stats.t.ppf(0.975, n - 1)) * sd / math.sqrt(n)
    return BlandAltman(
        n=n,
        bias=bias,
        sd_diff=sd,
        loa_lower=bias - 1.96 * sd,
        loa_upper=bias + 1.96 * sd,
        bias_ci_lower=bias - half,
        bias_ci_upper=bias + half,
        mean_abs_diff=mad,
    )


def icc_2_1(app: Numbers, lab: Numbers) -> IccResult:
    """ICC(2,1) of paired measurements (see :class:`IccResult`); NaN when undefined."""
    a, b = _paired(app, lab)
    return icc_2_1_matrix(np.column_stack([a, b]) if len(a) else np.empty((0, 2)))


def icc_2_1_matrix(data: np.ndarray) -> IccResult:
    """ICC(2,1) of an ``n x k`` matrix (rows = targets, columns = raters).

    The general form behind :func:`icc_2_1` (k = 2); exposed so the formula can be checked
    against the published Shrout & Fleiss example (k = 4).
    """
    n, k = data.shape
    if n < 3 or k < 2:
        return IccResult(n, _NAN, _NAN, _NAN)
    grand = data.mean()
    ss_rows = k * float(((data.mean(axis=1) - grand) ** 2).sum())
    ss_cols = n * float(((data.mean(axis=0) - grand) ** 2).sum())
    ss_err = float(((data - grand) ** 2).sum()) - ss_rows - ss_cols
    ms_rows = ss_rows / (n - 1)
    ms_cols = ss_cols / (k - 1)
    ms_err = ss_err / ((n - 1) * (k - 1))
    denominator = ms_rows + (k - 1) * ms_err + k * (ms_cols - ms_err) / n
    if denominator <= 0 or not math.isfinite(denominator):
        return IccResult(n, _NAN, _NAN, _NAN)
    icc = (ms_rows - ms_err) / denominator
    if ms_err <= 1e-12:
        return IccResult(n, float(icc), _NAN, _NAN)
    # McGraw & Wong (1996), ICC(A,1): Satterthwaite degrees of freedom, then F limits.
    if icc >= 1.0:
        return IccResult(n, float(icc), _NAN, _NAN)
    a = k * icc / (n * (1.0 - icc))
    b = 1.0 + k * icc * (n - 1) / (n * (1.0 - icc))
    v_den = (a * ms_cols) ** 2 / (k - 1) + (b * ms_err) ** 2 / ((n - 1) * (k - 1))
    if v_den <= 0:
        return IccResult(n, float(icc), _NAN, _NAN)
    v = (a * ms_cols + b * ms_err) ** 2 / v_den
    f_lower_tail = float(sp_stats.f.ppf(0.975, n - 1, v))
    f_upper_tail = float(sp_stats.f.ppf(0.975, v, n - 1))
    pooled = k * ms_cols + (k * n - k - n) * ms_err
    lower = n * (ms_rows - f_lower_tail * ms_err) / (f_lower_tail * pooled + n * ms_rows)
    upper = n * (f_upper_tail * ms_rows - ms_err) / (pooled + n * f_upper_tail * ms_rows)
    return IccResult(n, float(icc), float(lower), float(upper))


def spearman(app: Numbers, lab: Numbers) -> tuple[float, float]:
    """Spearman rank correlation and p-value; ``(nan, nan)`` when undefined (n < 3, constant)."""
    a, b = _paired(app, lab)
    if len(a) < 3 or np.ptp(a) == 0 or np.ptp(b) == 0:
        return _NAN, _NAN
    result = sp_stats.spearmanr(a, b)
    return float(result.statistic), float(result.pvalue)


@dataclass(frozen=True)
class KappaResult:
    """Cohen's kappa of two categorical ratings.

    ``kappa = (p_o - p_e) / (1 - p_e)`` with the observed agreement ``p_o`` and the agreement
    expected from the two raters' marginals ``p_e``. ``ci_*`` use the large-sample standard
    error ``sqrt(p_o (1 - p_o) / (n (1 - p_e)^2))``. ``kappa`` is NaN when ``p_e == 1``
    (both raters used one single label: agreement cannot be told from chance).
    ``matrix[i][j]`` counts rows the LAB called ``labels[i]`` and the APP called ``labels[j]``.
    """

    n: int
    labels: tuple[str, ...]
    matrix: tuple[tuple[int, ...], ...]
    observed_agreement: float
    kappa: float
    ci_lower: float
    ci_upper: float


def cohen_kappa(
    app: Sequence[str], lab: Sequence[str], labels: Sequence[str] = STRATEGY_LABELS
) -> KappaResult:
    """Cohen's kappa and the confusion matrix (rows = lab, columns = app)."""
    names = tuple(labels)
    index = {name: i for i, name in enumerate(names)}
    matrix = np.zeros((len(names), len(names)), dtype=int)
    for app_label, lab_label in zip(app, lab, strict=True):
        if app_label in index and lab_label in index:
            matrix[index[lab_label], index[app_label]] += 1
    n = int(matrix.sum())
    table = tuple(tuple(int(v) for v in row) for row in matrix)
    if n == 0:
        return KappaResult(0, names, table, _NAN, _NAN, _NAN, _NAN)
    observed = float(np.trace(matrix)) / n
    expected = float((matrix.sum(axis=1) * matrix.sum(axis=0)).sum()) / (n * n)
    if math.isclose(expected, 1.0):
        return KappaResult(n, names, table, observed, _NAN, _NAN, _NAN)
    kappa = (observed - expected) / (1.0 - expected)
    se = math.sqrt(max(observed * (1.0 - observed), 0.0) / (n * (1.0 - expected) ** 2))
    return KappaResult(n, names, table, observed, kappa, kappa - 1.96 * se, kappa + 1.96 * se)


def exact_agreement(app: Numbers, lab: Numbers) -> float:
    """Share of pairs whose two values are equal (NaN pairs dropped); NaN with no pair."""
    a, b = _paired(app, lab)
    if len(a) == 0:
        return _NAN
    return float((np.isclose(a, b)).mean())


@dataclass(frozen=True)
class OffsetDistribution:
    """Distribution of ``app START - manual START`` (s); negative = the app starts earlier."""

    n: int
    mean: float
    median: float
    sd: float
    minimum: float
    maximum: float
    p5: float
    p95: float
    within_0_5_s: float
    within_1_s: float
    within_2_s: float


def start_offset_distribution(app_start: Numbers, manual_start: Numbers) -> OffsetDistribution:
    """Distribution of the START offset; the ``within_*`` fields are shares of ``|offset|``."""
    a, b = _paired(app_start, manual_start)
    if len(a) == 0:
        return OffsetDistribution(0, *([_NAN] * 10))
    diff = a - b
    abs_diff = np.abs(diff)
    return OffsetDistribution(
        n=len(diff),
        mean=float(diff.mean()),
        median=float(np.median(diff)),
        sd=float(diff.std(ddof=1)) if len(diff) > 1 else _NAN,
        minimum=float(diff.min()),
        maximum=float(diff.max()),
        p5=float(np.percentile(diff, 5)),
        p95=float(np.percentile(diff, 95)),
        within_0_5_s=float((abs_diff <= 0.5).mean()),
        within_1_s=float((abs_diff <= 1.0).mean()),
        within_2_s=float((abs_diff <= 2.0).mean()),
    )


def _paired(app: Numbers, lab: Numbers) -> tuple[np.ndarray, np.ndarray]:
    a = np.asarray(app, dtype=float)
    b = np.asarray(lab, dtype=float)
    if a.shape != b.shape:
        raise ValueError(f"paired series differ in length: {a.shape} vs {b.shape}")
    keep = np.isfinite(a) & np.isfinite(b)
    return a[keep], b[keep]


# --- comparison blocks (what the reports are built from) ---------------------


def agreement_block(app: Numbers, lab: Numbers) -> dict[str, Any]:
    """Bland-Altman + ICC(2,1) + Spearman of two continuous series, as a plain dict."""
    ba = bland_altman(app, lab)
    icc = icc_2_1(app, lab)
    rho, p_value = spearman(app, lab)
    return {
        "n": ba.n,
        "bland_altman": asdict(ba),
        "icc_2_1": asdict(icc),
        "spearman_rho": rho,
        "spearman_p": p_value,
        "mad": ba.mean_abs_diff,
    }


def count_block(app: Numbers, lab: Numbers) -> dict[str, Any]:
    """Agreement of two integer counts: exact rate, ±1 rate, MAD, bias, Spearman.

    ``app_missing`` counts the pairs the lab measured and the app did not (a blank app
    value): they are out of every statistic, so a calibration must see them separately.
    """
    app_values = np.asarray(app, dtype=float)
    lab_values = np.asarray(lab, dtype=float)
    a, b = _paired(app_values, lab_values)
    n = len(a)
    rho, p_value = spearman(a, b)
    return {
        "n": n,
        "app_missing": int((np.isfinite(lab_values) & ~np.isfinite(app_values)).sum()),
        "exact_agreement": exact_agreement(a, b),
        "within_1": float((np.abs(a - b) <= 1).mean()) if n else _NAN,
        "mad": float(np.abs(a - b).mean()) if n else _NAN,
        "bias": float((a - b).mean()) if n else _NAN,
        "spearman_rho": rho,
        "spearman_p": p_value,
    }


def censoring_block(app_censored: Sequence[bool], lab_censored: Sequence[bool]) -> dict[str, Any]:
    """Agreement of the two censoring flags (``True`` = the event did not happen in time).

    ``lab_only`` counts pairs the lab calls censored and the app observed; ``app_only`` the
    reverse. The kappa is NaN when one side is constant.
    """
    app_flags = ["censored" if c else "observed" for c in app_censored]
    lab_flags = ["censored" if c else "observed" for c in lab_censored]
    kappa = cohen_kappa(app_flags, lab_flags, labels=("observed", "censored"))
    (obs_obs, obs_cen), (cen_obs, cen_cen) = kappa.matrix
    return {
        "n": kappa.n,
        "both_observed": obs_obs,
        "both_censored": cen_cen,
        "lab_only_censored": cen_obs,
        "app_only_censored": obs_cen,
        "agreement": kappa.observed_agreement,
        "kappa": kappa.kappa,
    }


def _as_flags(series: pd.Series) -> np.ndarray:
    """A boolean vector from a True/False/None series (blank counts as ``False``)."""
    return np.array([False if _is_missing(v) else bool(v) for v in series], dtype=bool)


def latency_comparison(
    app: pd.Series,
    app_censored: pd.Series,
    lab: pd.Series,
    lab_censored: pd.Series,
    *,
    lab_ceiling: float = DEFAULT_CENSOR_AT_S,
) -> dict[str, Any]:
    """Compare a latency measured by the app with the lab's, censoring handled explicitly.

    Returns ``counts`` (how many pairs and why some are out), ``observed`` (statistics on
    pairs both sides observed — the figure to quote), ``censoring`` (agreement of the two
    flags) and ``ceiling_imputed``: every compared pair with the lab set to ``lab_ceiling``
    wherever the lab row is flagged censored (whatever the cell holds, blank included) and the
    app at its own value (the app writes its ceiling into a censored latency). These are NOT
    observations; the view only shows what the ceiling does to the statistics.
    """
    app_values = pd.to_numeric(app, errors="coerce").to_numpy(dtype=float)
    lab_values = pd.to_numeric(lab, errors="coerce").to_numpy(dtype=float)
    app_cens = _as_flags(app_censored)
    lab_cens = _as_flags(lab_censored)
    lab_known = np.isfinite(lab_values) | lab_cens
    app_known = np.isfinite(app_values)
    both = lab_known & app_known
    observed = both & ~app_cens & ~lab_cens & np.isfinite(lab_values)
    counts = {
        "pairs": len(app_values),
        "lab_missing": int((~lab_known).sum()),
        "app_missing": int((lab_known & ~app_known).sum()),
        "compared": int(both.sum()),
        "both_observed": int(observed.sum()),
    }
    return {
        "counts": counts,
        "observed": agreement_block(app_values[observed], lab_values[observed]),
        "censoring": censoring_block(app_cens[both], lab_cens[both]),
        "ceiling_imputed": agreement_block(
            app_values[both], np.where(lab_cens[both], lab_ceiling, lab_values[both])
        ),
    }


# =============================================================================
# Mapping file and lab sheets
# =============================================================================

EXAMPLE_MAPPING: Final = """\
# Mapping of the lab's exported spreadsheets for scripts/barnes_validation.py.
# Paths are relative to THIS file. Every column value is the header text of the sheet
# (case, accents and surrounding spaces are tolerated). Leave a field out if the lab
# does not record it. Docs: docs/tasks/v8.1/barnes/VALIDATION.md

# How lab rows are matched with the app's results. A row that has a video path (two or more
# components) is matched by that path ONLY (no path match = unmatched, never a fallback to the
# key); a row without one is matched by the key below. A bare file name is NEVER enough on its
# own (the same name repeats across days) unless you turn allow_unique_basename on and the
# name is unique on both sides.
match:
  # Add `trial` when the lab runs several trials per subject per day (working memory: 3/day,
  # reference memory: 2/day) and map a `trial` column in every sheet.
  keys: [group, day, subject]
  use_video_path: true
  allow_unique_basename: false
  # Optional: lab spelling -> app spelling, per field (after normalisation: "Dia 1" == "1").
  aliases:
    group: {controle: ctrl}

sheets:
  latencies:
    file: latencias.xlsx
    sheet: Plan1            # xlsx only; default: the first sheet
    header_row: 1           # 1-based row with the column titles
    censor_at_s: 240        # a lab latency >= this is "did not happen" (censored)
    columns:
      group: Grupo
      day: Dia
      subject: Animal
      video: Video          # optional: a path with two or more components
      start_time_s: "Inicio (s)"       # the manual START (seconds or m:ss)
      encounter_latency_s: "Latencia encontro (s)"
      entry_latency_s: "Latencia entrada (s)"
      encounter_censored: "Nao encontrou"   # optional yes/no column
      entry_censored: "Nao entrou"          # optional yes/no column
      primary_errors: "Erros primarios"     # optional
      total_errors: "Erros totais"          # optional
  strategy:
    file: estrategia.xlsx
    columns:
      group: Grupo
      day: Dia
      subject: Animal
      strategy: Estrategia
    # lab label -> direct | serial | random (the Portuguese/English defaults are built in)
    label_map:
      direta: direct
      seriada: serial
      aleatoria: random
  probe:
    file: probe.xlsx
    columns:
      group: Grupo
      day: Dia
      subject: Animal
      first_hole_score: "Score 1o buraco"      # the lab's "Score Erro (1-10)"
      first_error_latency_s: "Latencia 1o erro (s)"
      attempts: "Tentativas"

# Optional: header names of the app's unified summary, only when they differ from the
# parquet's (the .xlsx/.csv exports use display names such as "Experiment ID").
app:
  columns: {}
"""


@dataclass(frozen=True)
class SheetSpec:
    """How to read one lab sheet."""

    name: str
    file: Path
    sheet: str | int | None
    header_row: int
    columns: Mapping[str, str]
    censor_at_s: float
    label_map: Mapping[str, str]
    encoding: str | None = None
    delimiter: str | None = None


@dataclass(frozen=True)
class MatchSpec:
    """How lab rows are matched with the app's rows."""

    keys: tuple[str, ...] = ("group", "day", "subject")
    use_video_path: bool = True
    allow_unique_basename: bool = False
    aliases: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    #: Regex with the named groups group/day/subject/trial, searched in the app video's file
    #: stem to fill the fields the app's folders and columns leave blank (``GC1-1`` -> GC, 1, 1).
    name_pattern: str | None = None
    #: Values for the fields the name does not carry (``{"day": "1"}`` for a ``Dia1`` folder).
    app_defaults: Mapping[str, str] = field(default_factory=dict)
    #: Number videos that share a group/day/subject by experiment-id order (a guess; off).
    trial_from_order: bool = False


@dataclass(frozen=True)
class ValidationMapping:
    """The parsed mapping file."""

    sheets: Mapping[str, SheetSpec]
    match: MatchSpec
    app_columns: Mapping[str, str]


def load_mapping(path: str | Path) -> ValidationMapping:
    """Parse and validate a mapping file (YAML or JSON).

    Raises:
        ValidationInputError: unreadable file, unknown sheet/field, or a sheet with no
            identity column / no metric column.
    """
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
        raw = json.loads(text) if target.suffix.lower() == ".json" else yaml.safe_load(text)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ValidationInputError(f"cannot read the mapping file {target}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise ValidationInputError("the mapping file must be a YAML/JSON object")

    sheets_raw = raw.get("sheets")
    if not isinstance(sheets_raw, Mapping) or not sheets_raw:
        raise ValidationInputError("the mapping needs a non-empty 'sheets' section")
    sheets: dict[str, SheetSpec] = {}
    for name, block in sheets_raw.items():
        if name not in SHEET_NAMES:
            raise ValidationInputError(f"unknown sheet '{name}'; expected one of {SHEET_NAMES}")
        sheets[name] = _parse_sheet(name, block, base=target.parent)

    match_raw = raw.get("match") or {}
    if not isinstance(match_raw, Mapping):
        raise ValidationInputError("'match' must be an object")
    keys = tuple(str(k) for k in match_raw.get("keys", ("group", "day", "subject")))
    bad_keys = [k for k in keys if k not in _KEY_FIELDS]
    if bad_keys:
        raise ValidationInputError(
            f"match.keys may only use group/day/subject/trial, got {bad_keys}"
        )
    aliases_raw = match_raw.get("aliases") or {}
    if not isinstance(aliases_raw, Mapping):
        raise ValidationInputError("match.aliases must be an object")
    aliases: dict[str, dict[str, str]] = {}
    for field_name, table in aliases_raw.items():
        if field_name not in _KEY_FIELDS or not isinstance(table, Mapping):
            raise ValidationInputError(
                f"match.aliases.{field_name} is not a group/day/subject/trial map"
            )
        aliases[field_name] = {
            (normalize_token(k) or ""): (normalize_token(v) or "") for k, v in table.items()
        }
    name_pattern, app_defaults = _parse_name_identity(match_raw)
    app_raw = raw.get("app") or {}
    if not isinstance(app_raw, Mapping):
        raise ValidationInputError("'app' must be an object")
    app_columns = {str(k): str(v) for k, v in (app_raw.get("columns") or {}).items()}
    unknown_app = [k for k in app_columns if k not in UNIFIED_COLUMNS]
    if unknown_app:
        raise ValidationInputError(f"app.columns has unknown fields {unknown_app}")
    return ValidationMapping(
        sheets=sheets,
        match=MatchSpec(
            keys=keys,
            use_video_path=bool(match_raw.get("use_video_path", True)),
            allow_unique_basename=bool(match_raw.get("allow_unique_basename", False)),
            aliases=aliases,
            name_pattern=name_pattern,
            app_defaults=app_defaults,
            trial_from_order=bool(match_raw.get("trial_from_order", False)),
        ),
        app_columns=app_columns,
    )


def _parse_name_identity(match_raw: Mapping[str, Any]) -> tuple[str | None, dict[str, str]]:
    """``match.name_pattern`` and ``match.app_defaults``, validated."""
    pattern = match_raw.get("name_pattern")
    if pattern in (None, ""):
        pattern = None
    else:
        try:
            compiled = re.compile(str(pattern))
        except re.error as exc:
            raise ValidationInputError(f"match.name_pattern is not a regex: {exc}") from exc
        if not set(compiled.groupindex) & set(_NAME_GROUPS):
            raise ValidationInputError(
                f"match.name_pattern needs at least one named group of {list(_NAME_GROUPS)}"
            )
    defaults_raw = match_raw.get("app_defaults") or {}
    if not isinstance(defaults_raw, Mapping) or any(k not in _NAME_GROUPS for k in defaults_raw):
        raise ValidationInputError(
            f"match.app_defaults must map {list(_NAME_GROUPS)} to values, got {defaults_raw!r}"
        )
    return (str(pattern) if pattern else None), {str(k): str(v) for k, v in defaults_raw.items()}


def derive_identity(
    app: pd.DataFrame, spec: MatchSpec | None, *, label: str
) -> tuple[pd.DataFrame, list[str]]:
    """The app rows' group/day/subject/trial: folders and columns, then the name, then the rest.

    The one call every reader of app rows makes (the unified file, the results folders), so the
    two ways of obtaining them number trials by the same rules (:func:`derive_trials`).
    """
    spec = spec or MatchSpec()
    named, name_notes = fill_identity_from_name(
        app, spec.name_pattern, spec.app_defaults, label=label
    )
    out, trial_notes = derive_trials(named, label=label, trial_from_order=spec.trial_from_order)
    return out, [*name_notes, *trial_notes]


def _parse_sheet(name: str, block: Any, *, base: Path) -> SheetSpec:
    if not isinstance(block, Mapping):
        raise ValidationInputError(f"sheets.{name} must be an object")
    file_value = block.get("file")
    if not file_value:
        raise ValidationInputError(f"sheets.{name}.file is required")
    columns_raw = block.get("columns")
    if not isinstance(columns_raw, Mapping) or not columns_raw:
        raise ValidationInputError(f"sheets.{name}.columns is required")
    columns_raw = {_LAB_FIELD_ALIASES.get(str(k), str(k)): v for k, v in columns_raw.items()}
    allowed = SHEET_FIELDS[name]
    unknown = [k for k in columns_raw if k not in allowed]
    if unknown:
        raise ValidationInputError(
            f"sheets.{name}.columns has unknown fields {unknown}; allowed: {list(allowed)}"
        )
    if not any(f in columns_raw for f in _IDENTITY_FIELDS):
        raise ValidationInputError(
            f"sheets.{name}.columns needs at least one of {list(_IDENTITY_FIELDS)} to identify rows"
        )
    if not any(f in columns_raw for f in _METRIC_FIELDS[name]):
        raise ValidationInputError(
            f"sheets.{name}.columns needs at least one of {list(_METRIC_FIELDS[name])}"
        )
    label_map = dict(_DEFAULT_STRATEGY_MAP)
    for lab_label, canonical in (block.get("label_map") or {}).items():
        if canonical not in STRATEGY_LABELS:
            raise ValidationInputError(
                f"sheets.{name}.label_map maps '{lab_label}' to '{canonical}'; "
                f"use one of {STRATEGY_LABELS}"
            )
        label_map[fold(lab_label)] = str(canonical)
    header_number = parse_number(block.get("header_row", 1))
    if not header_number >= 1:  # also true for what is not a number
        raise ValidationInputError(f"sheets.{name}.header_row is 1-based")
    header_row = int(header_number)
    sheet_value = block.get("sheet")
    return SheetSpec(
        name=name,
        file=(base / str(file_value)).resolve(),
        sheet=sheet_value
        if isinstance(sheet_value, int)
        else (str(sheet_value) if sheet_value else None),
        header_row=header_row,
        columns={str(k): str(v) for k, v in columns_raw.items()},
        censor_at_s=float(block.get("censor_at_s", DEFAULT_CENSOR_AT_S)),
        label_map=label_map,
        encoding=block.get("encoding"),
        delimiter=block.get("delimiter"),
    )


def read_table(
    path: Path,
    *,
    sheet: str | int | None,
    header_row: int,
    encoding: str | None,
    delimiter: str | None,
) -> pd.DataFrame:
    """Read an ``.xlsx``/``.xls``/``.csv``/``.tsv``/``.parquet`` file as text-preserving cells."""
    if not path.is_file():
        raise ValidationInputError(f"file not found: {path}")
    suffix = path.suffix.lower()
    try:
        if suffix in (".xlsx", ".xlsm", ".xls"):
            return pd.read_excel(
                path, sheet_name=sheet if sheet is not None else 0, header=header_row - 1
            )
        if suffix == ".parquet":
            return pd.read_parquet(path)
        if suffix in (".csv", ".tsv", ".txt"):
            return pd.read_csv(
                path,
                sep=delimiter or ("\t" if suffix == ".tsv" else None),
                engine="python",
                encoding=encoding or "utf-8-sig",
                header=header_row - 1,
            )
    except (OSError, ValueError, KeyError) as exc:
        raise ValidationInputError(f"cannot read {path}: {exc}") from exc
    raise ValidationInputError(f"unsupported file type '{suffix}' for {path} (use .xlsx or .csv)")


def _resolve_header(frame: pd.DataFrame, wanted: str, *, where: str) -> str:
    """The real header of ``frame`` that ``wanted`` names (exact, then folded)."""
    headers = [str(c) for c in frame.columns]
    if wanted in headers:
        return wanted
    folded = {fold(h): h for h in headers}
    if fold(wanted) in folded:
        return folded[fold(wanted)]
    raise ValidationInputError(
        f"{where}: column '{wanted}' not found; the sheet has {headers}. "
        "Check the mapping file (and header_row)."
    )


def read_lab_sheet(spec: SheetSpec) -> tuple[pd.DataFrame, list[str]]:
    """Read one lab sheet into canonical columns.

    Returns ``(table, notes)``. The table has ``source_row`` (the sheet's row number, for
    finding the row again), the identity fields, parsed metric fields and, for latencies,
    ``*_censored`` flags (the lab's rule: value >= ``censor_at_s``, or the optional yes/no
    column). ``notes`` lists cells that could not be read (rows kept, value blank).
    """
    frame = read_table(
        spec.file,
        sheet=spec.sheet,
        header_row=spec.header_row,
        encoding=spec.encoding,
        delimiter=spec.delimiter,
    )
    notes: list[str] = []
    out = pd.DataFrame(index=frame.index)
    out["source_row"] = frame.index + spec.header_row + 1

    def tell_unreadable(wanted: str, unreadable: pd.Series, what: str) -> None:
        for row in out.loc[unreadable, "source_row"]:
            notes.append(f"{spec.name} row {row}: '{wanted}' is not a {what}; left blank")

    out.attrs["censor_at_s"] = spec.censor_at_s
    for canonical, wanted in spec.columns.items():
        header = _resolve_header(frame, wanted, where=f"sheets.{spec.name}")
        column = frame[header]
        if canonical in _TIME_FIELDS:
            parsed = column.map(parse_seconds)
            tell_unreadable(wanted, column.notna() & parsed.isna(), "time")
            out[canonical] = parsed.astype(float)
        elif canonical in (*_COUNT_FIELDS, *_NUMBER_FIELDS):
            numbers = column.map(parse_number).astype(float)
            tell_unreadable(wanted, column.notna() & numbers.isna(), "number")
            out[canonical] = numbers
        elif canonical in _FLAG_FIELDS:
            flags = column.map(parse_flag)
            tell_unreadable(wanted, column.notna() & flags.isna(), "yes or no")
            out[canonical] = flags
        elif canonical == "strategy":
            out["strategy_raw"] = column
            out["strategy"] = column.map(lambda v: _strategy_label(v, spec.label_map))
            for row, raw, mapped in zip(out["source_row"], column, out["strategy"], strict=True):
                if not _is_missing(raw) and mapped is None:
                    notes.append(f"{spec.name} row {row}: strategy '{raw}' is not in the label map")
        else:
            out[canonical] = column
    for latency, flag in (
        ("encounter_latency_s", "encounter_censored"),
        ("entry_latency_s", "entry_censored"),
    ):
        if latency in out.columns:
            ceiling_hit = out[latency] >= spec.censor_at_s - _CENSOR_TOLERANCE_S
            explicit = out[flag] if flag in out.columns else pd.Series(None, index=out.index)
            out[flag] = [bool(h) or (e is True) for h, e in zip(ceiling_hit, explicit, strict=True)]
    return out, notes


def _strategy_label(value: Any, label_map: Mapping[str, str]) -> str | None:
    if _is_missing(value):
        return None
    return label_map.get(fold(value))


# =============================================================================
# The lab's WIDE sheet (one row per animal, one block of columns per day and trial)
# =============================================================================

#: Header rules of the lab's wide sheet: canonical field -> regex searched in the header, folded
#: and reduced to letters, digits and single spaces (accents, case and spacing do not matter).
#: The FIRST rule that matches a header wins, so "Latência (Entrada)" is the entry latency before
#: the bare "Latência" rule can take it. Override per field with ``--column-map``.
WIDE_COLUMN_RULES: Final[tuple[tuple[str, str], ...]] = (
    # Words, not order: any title that says "entrada" is the entry, whatever else it says.
    ("entry_latency_s", r"\b(?:entrada|entry)\b"),
    ("encounter_latency_s", r"\b(?:nose|poke|encontro|encounter)\b"),
    ("strategy", r"\b(?:estrategia|strategy)\b"),
    ("target_quadrant_time_s", r"\b(?:quadrante|quadrant)\b.*\b(?:toca|target|alvo)\b"),
    ("outside_quadrant_time_s", r"\b(?:quadrante|quadrant)\b.*\b(?:fora|outside)\b"),
    ("first_hole_score", r"\bscore\b"),
    ("path_length_cm", r"\b(?:distancia|distance)\b"),
)
WIDE_FIELDS: Final = tuple(name for name, _ in WIDE_COLUMN_RULES)
#: A bare "Latencia" says nothing about WHICH latency: it is the encounter only when the block
#: has no other candidate for it (the lab's later blocks title the encounter just "Latencia").
_BARE_LATENCY_RE: Final = re.compile(r"\b(?:latencia|latency)\b")
#: A block label: ``Dia 1 -Treino 2``, ``Day 1 - Trial 2``, ``Dia 3 Tentativa 1``.
_BLOCK_LABEL_RE: Final = re.compile(
    r"\b(?:dia|day)\s*(\d+)\b.*?\b(?:treino|tentativa|trial|training)\s*(\d+)\b"
)
#: ``GC-1`` -> group GC, subject 1 (the group may be absent: ``--group`` then supplies it).
DEFAULT_ANIMAL_PATTERN: Final = r"^\s*(?P<group>[A-Za-z]*)[\s_\-]*(?P<subject>\d+)\s*$"
DEFAULT_VIDEO_TEMPLATE: Final = "{group}{subject}-{trial}.mp4"
_ANIMAL_HEADERS: Final = frozenset({"animal", "rato", "rat", "subject", "sujeito"})
_BLOCK_SEARCH_ROWS: Final = 30
#: Entry latency vs the two quadrant times: how far (s) a row may be from "Toca + Fora = entry".
_QUADRANT_SUM_TOLERANCE_S: Final = 0.5


def _plain_header(value: Any) -> str:
    """A header as the rules see it: folded, letters and digits only, single spaces."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", fold(value)).split())


@dataclass(frozen=True)
class WideSpec:
    """How to read the lab's wide sheet (every position and rule can be overridden)."""

    file: Path
    sheet: str | int | None = None
    #: 1-based rows; ``None`` = find them (block labels in the first rows, then the next two).
    block_row: int | None = None
    header_row: int | None = None
    first_data_row: int | None = None
    #: Header text or column letter of the animal; ``None`` = the column titled "Animal".
    animal_column: str | None = None
    animal_pattern: str = DEFAULT_ANIMAL_PATTERN
    group: str | None = None
    days: tuple[int, ...] | None = None
    video_template: str = DEFAULT_VIDEO_TEMPLATE
    video_dir: Path | None = None
    #: Extra header rules, tried BEFORE :data:`WIDE_COLUMN_RULES`: (field, regex).
    column_rules: tuple[tuple[str, str], ...] = ()
    encoding: str | None = None
    delimiter: str | None = None


@dataclass
class WideImport:
    """The long table and what could not be mapped (counts and addresses, never values)."""

    table: pd.DataFrame
    notes: list[str] = field(default_factory=list)
    unmapped_headers: list[str] = field(default_factory=list)
    unreadable_cells: list[str] = field(default_factory=list)
    unreadable_animals: list[str] = field(default_factory=list)
    #: Trials whose Toca + Fora is not the entry latency (by sheet row, never by value).
    quadrant_mismatches: list[str] = field(default_factory=list)
    mapped: dict[str, list[str]] = field(default_factory=dict)
    blocks: list[tuple[int, int]] = field(default_factory=list)
    empty_blocks: int = 0
    skipped_rows: int = 0


def read_grid(
    path: Path, *, sheet: str | int | None, encoding: str | None, delimiter: str | None
) -> pd.DataFrame:
    """The sheet as a headerless grid of cells (merged cells arrive blank but the first)."""
    if not path.is_file():
        raise ValidationInputError(f"file not found: {path}")
    suffix = path.suffix.lower()
    try:
        if suffix in (".xlsx", ".xlsm", ".xls"):
            return pd.read_excel(path, sheet_name=sheet if sheet is not None else 0, header=None)
        if suffix in (".csv", ".tsv", ".txt"):
            return pd.read_csv(
                path,
                sep=delimiter or ("\t" if suffix == ".tsv" else None),
                engine="python",
                encoding=encoding or "utf-8-sig",
                header=None,
            )
    except (OSError, ValueError, KeyError) as exc:
        raise ValidationInputError(f"cannot read {path}: {exc}") from exc
    raise ValidationInputError(f"unsupported file type '{suffix}' for {path} (use .xlsx or .csv)")


def _column_letter(index: int) -> str:
    """Excel's letter of a 0-based column index (0 -> A, 26 -> AA)."""
    letters = ""
    number = index + 1
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


def _column_index(letters: str) -> int:
    """0-based index of an Excel column letter (``B`` -> 1)."""
    total = 0
    for char in letters.upper():
        total = total * 26 + (ord(char) - ord("A") + 1)
    return total - 1


def _block_of(value: Any) -> tuple[int, int] | None:
    """``(day, trial)`` of a block label cell, ``None`` when the cell is not one."""
    if _is_missing(value):
        return None
    found = _BLOCK_LABEL_RE.search(_plain_header(value))
    return (int(found.group(1)), int(found.group(2))) if found else None


def _find_block_row(grid: pd.DataFrame, wanted: int | None) -> int:
    """0-based index of the row that holds the block labels."""
    if wanted is not None:
        if not 1 <= wanted <= len(grid):
            raise ValidationInputError(
                f"--block-row {wanted} is outside the sheet ({len(grid)} rows)"
            )
        return wanted - 1
    for row in range(min(len(grid), _BLOCK_SEARCH_ROWS)):
        if any(_block_of(v) for v in grid.iloc[row].tolist()):
            return row
    raise ValidationInputError(
        f"no block labels like 'Dia 1 - Treino 1' in the first {_BLOCK_SEARCH_ROWS} rows; "
        "pass --block-row (and --header-row) to say where they are"
    )


def _animal_column(grid: pd.DataFrame, spec: WideSpec, rows: Sequence[int]) -> int:
    """0-based column of the animal: the letter or title given, else the column titled Animal."""
    if spec.animal_column:
        wanted = spec.animal_column.strip()
        if re.fullmatch(r"[A-Za-z]{1,3}", wanted) and _column_index(wanted) < grid.shape[1]:
            return _column_index(wanted)
        for row in rows:
            for col, value in enumerate(grid.iloc[row].tolist()):
                if not _is_missing(value) and _plain_header(value) == _plain_header(wanted):
                    return col
        raise ValidationInputError(
            f"--animal-column '{spec.animal_column}' is neither a column letter nor a title in "
            f"rows {[r + 1 for r in rows]}"
        )
    for row in rows:
        for col, value in enumerate(grid.iloc[row].tolist()):
            if not _is_missing(value) and _plain_header(value) in _ANIMAL_HEADERS:
                return col
    raise ValidationInputError(
        "no column titled 'Animal' next to the block labels; pass --animal-column "
        "(a column letter or the title)"
    )


def _wide_rules(spec: WideSpec) -> list[tuple[str, re.Pattern[str]]]:
    rules: list[tuple[str, re.Pattern[str]]] = []
    for name, pattern in (*spec.column_rules, *WIDE_COLUMN_RULES):
        name = _LAB_FIELD_ALIASES.get(name, name)
        if name not in WIDE_FIELDS:
            raise ValidationInputError(
                f"unknown field '{name}' in the column map; use {WIDE_FIELDS}"
            )
        try:
            rules.append((name, re.compile(pattern)))
        except re.error as exc:
            raise ValidationInputError(f"column map: '{pattern}' is not a regex: {exc}") from exc
    return rules


def _cell(value: Any, field_name: str) -> Any:
    """The parsed value of a wide-sheet cell (``nan`` / ``None`` when blank or unreadable)."""
    if field_name == "strategy":
        return None if _is_missing(value) or not str(value).strip() else str(value).strip()
    if field_name in _TIME_FIELDS:
        return parse_seconds(value)
    return parse_number(value)


def video_name(template: str, **parts: Any) -> str:
    """The file name of a trial from the lab's naming (``{group}{subject}-{trial}.mp4``)."""
    try:
        return template.format(**parts)
    except (KeyError, IndexError, ValueError) as exc:
        raise ValidationInputError(
            f"--video-template '{template}' uses {exc}; the fields are group, day, subject, trial"
        ) from exc


def _map_wide_columns(
    grid: pd.DataFrame,
    header_row: int,
    column_block: Mapping[int, tuple[int, int]],
    rules: Sequence[tuple[str, re.Pattern[str]]],
    result: WideImport,
) -> dict[tuple[int, int], dict[str, int]]:
    """The field of every titled column, per block: first rule wins, a bare latency last.

    What no rule takes, and a second column for a field already taken in the block, is listed
    in ``result.unmapped_headers`` by cell address.
    """
    fields_of: dict[tuple[int, int], dict[str, int]] = {}
    bare: list[tuple[int, tuple[int, int], str]] = []
    for col, block in column_block.items():
        title = grid.iat[header_row, col]
        if _is_missing(title) or not str(title).strip():
            continue
        plain = _plain_header(title)
        matched = next((name for name, regex in rules if regex.search(plain)), None)
        where = f"{_column_letter(col)}{header_row + 1} (day {block[0]}, trial {block[1]})"
        if matched is None and _BARE_LATENCY_RE.search(plain):
            bare.append((col, block, where))
            continue
        if matched is None:
            result.unmapped_headers.append(f"{where}: '{str(title).strip()}'")
            continue
        slot = fields_of.setdefault(block, {})
        if matched in slot:
            result.unmapped_headers.append(
                f"{where}: '{str(title).strip()}' is a second '{matched}' in the block (ignored)"
            )
            continue
        slot[matched] = col
        result.mapped.setdefault(matched, []).append(_column_letter(col))
    for col, block, where in bare:
        slot = fields_of.setdefault(block, {})
        title_text = str(grid.iat[header_row, col]).strip()
        if "encounter_latency_s" in slot:
            result.unmapped_headers.append(
                f"{where}: '{title_text}' is a bare latency and the block already has an "
                "encounter latency (ignored)"
            )
            continue
        slot["encounter_latency_s"] = col
        result.mapped.setdefault("encounter_latency_s", []).append(_column_letter(col))
    for letters in result.mapped.values():
        letters.sort(key=_column_index)
    return fields_of


def read_wide_sheet(spec: WideSpec) -> WideImport:
    """Read the lab's wide sheet into a long table: one row per (group, animal, day, trial).

    The sheet has a row per animal and, left to right, one block of columns per day and trial
    (a merged cell above each block says ``Dia 1 -Treino 2``; the row below titles the columns).
    The block labels give the day and the trial; each column title is matched to a field by
    :data:`WIDE_COLUMN_RULES` (or the rules of ``spec.column_rules``); the animal cell
    (``GC-1``) gives the group and the subject; the video is named from ``spec.video_template``.
    A block whose cells are all blank is skipped (and counted); a cell that is not a number or a
    time is left blank and listed by address. Nothing is guessed: what could not be mapped is in
    the result.

    Raises:
        ValidationInputError: no block labels, no animal column, a bad rule or template.
    """
    grid = read_grid(spec.file, sheet=spec.sheet, encoding=spec.encoding, delimiter=spec.delimiter)
    block_row = _find_block_row(grid, spec.block_row)
    header_row = (spec.header_row - 1) if spec.header_row else block_row + 1
    first_data = (spec.first_data_row - 1) if spec.first_data_row else header_row + 1
    if header_row >= len(grid):
        raise ValidationInputError("the sheet has no column titles below the block labels")
    animal_col = _animal_column(grid, spec, [header_row, block_row])
    try:
        animal_re = re.compile(spec.animal_pattern)
    except re.error as exc:
        raise ValidationInputError(f"--animal-pattern is not a regex: {exc}") from exc
    if "subject" not in animal_re.groupindex:
        raise ValidationInputError("--animal-pattern needs a named group 'subject' (and 'group')")
    rules = _wide_rules(spec)
    result = WideImport(table=pd.DataFrame())

    # Block of every column: a label spans the columns to its right until the next label.
    column_block: dict[int, tuple[int, int]] = {}
    current: tuple[int, int] | None = None
    for col, value in enumerate(grid.iloc[block_row].tolist()):
        label = _block_of(value)
        if label is not None:
            current = label
        elif not _is_missing(value) and str(value).strip():
            current = None
        if current is not None:
            column_block[col] = current
    fields_of = _map_wide_columns(grid, header_row, column_block, rules, result)
    blocks = sorted(b for b in fields_of if spec.days is None or b[0] in spec.days)
    result.blocks = blocks
    if not blocks:
        raise ValidationInputError("no day/trial block with a mapped column was found")

    rows: list[dict[str, Any]] = []
    for r in range(first_data, len(grid)):
        raw_animal = grid.iat[r, animal_col]
        if _is_missing(raw_animal) or not str(raw_animal).strip():
            result.skipped_rows += 1
            continue
        found = animal_re.match(str(raw_animal))
        group = (found.group("group") if found and "group" in animal_re.groupindex else "") or (
            spec.group or ""
        )
        if found is None or not found.group("subject") or not group:
            result.unreadable_animals.append(
                f"{_column_letter(animal_col)}{r + 1}: the animal cell does not give a group and a "
                "subject (use --group and/or --animal-pattern)"
            )
            continue
        subject = normalize_token(found.group("subject")) or ""
        for day, trial in blocks:
            values: dict[str, Any] = {}
            for field_name, col in fields_of[(day, trial)].items():
                raw = grid.iat[r, col]
                parsed = _cell(raw, field_name)
                blank = parsed is None or (isinstance(parsed, float) and math.isnan(parsed))
                if blank and not _is_missing(raw) and str(raw).strip():
                    result.unreadable_cells.append(
                        f"{_column_letter(col)}{r + 1} ({field_name}): not a "
                        f"{'text' if field_name == 'strategy' else 'number or time'}"
                    )
                values[field_name] = parsed
            if all(v is None or (isinstance(v, float) and math.isnan(v)) for v in values.values()):
                result.empty_blocks += 1
                continue
            rows.append(
                {
                    "group": group,
                    "day": day,
                    "subject": subject,
                    "trial": trial,
                    "video": video_name(
                        spec.video_template, group=group, day=day, subject=subject, trial=trial
                    ),
                    **values,
                    "source_row": r + 1,
                }
            )
    columns = ["group", "day", "subject", "trial", "video", *WIDE_FIELDS, "source_row"]
    table = pd.DataFrame(rows, columns=columns)
    result.table = table
    result.notes = _wide_notes(table, spec, result)
    return result


def _wide_notes(table: pd.DataFrame, spec: WideSpec, result: WideImport) -> list[str]:
    """What the import found, as counts: nothing here repeats a value of the sheet."""
    notes = [
        f"{len(table)} trial row(s) from {len({(r.group, r.subject) for r in table.itertuples()})} "
        f"animal(s) in {len(result.blocks)} day/trial block(s); "
        f"{result.empty_blocks} blank block(s) skipped, {result.skipped_rows} blank row(s)."
    ]
    if result.unmapped_headers:
        notes.append(f"{len(result.unmapped_headers)} column(s) matched no field (listed below).")
    if result.unreadable_cells:
        notes.append(f"{len(result.unreadable_cells)} cell(s) could not be read (listed below).")
    if result.unreadable_animals:
        notes.append(f"{len(result.unreadable_animals)} animal cell(s) could not be read.")
    for name, letters in result.mapped.items():
        notes.append(f"{name}: {len(letters)} column(s) ({', '.join(letters[:6])}...)")
    entry = table.get("entry_latency_s")
    if entry is not None and {"target_quadrant_time_s", "outside_quadrant_time_s"} <= set(
        table.columns
    ):
        both = table[
            ["entry_latency_s", "target_quadrant_time_s", "outside_quadrant_time_s"]
        ].dropna()
        if len(both):
            close = (
                (
                    both["target_quadrant_time_s"]
                    + both["outside_quadrant_time_s"]
                    - both["entry_latency_s"]
                )
                .abs()
                .le(_QUADRANT_SUM_TOLERANCE_S)
            )
            result.quadrant_mismatches = [
                f"row {int(table.loc[i, 'source_row'])} "
                f"(day {table.loc[i, 'day']}, trial {table.loc[i, 'trial']})"
                for i in both.index[~close]
            ]
            notes.append(
                f"Quadrant times: 'Toca + Fora' equals the entry latency (within "
                f"{_QUADRANT_SUM_TOLERANCE_S:g} s) in {int(close.sum())} of {len(both)} trial(s) "
                "that have the three."
            )
    if {"encounter_latency_s", "entry_latency_s"} <= set(table.columns):
        both = table[["encounter_latency_s", "entry_latency_s"]].dropna()
        late = int((both["entry_latency_s"] < both["encounter_latency_s"]).sum())
        if late:
            notes.append(f"{late} trial(s) have an entry before the encounter (check the sheet).")
    if spec.video_dir is not None:
        missing = [v for v in table["video"] if not (spec.video_dir / str(v)).is_file()]
        notes.append(
            f"Videos in {spec.video_dir}: {len(table) - len(missing)} of {len(table)} trial row(s) "
            f"have their file; missing: {sorted(set(missing))[:30]}"
        )
    return notes


def _template_pattern(template: str) -> str | None:
    """A ``name_pattern`` regex for a video template (``GC1-1`` for ``{group}{subject}-{trial}``).

    Group is letters, the others digits - the lab's naming; edit the mapping when it differs.
    """
    stem = re.sub(r"\.\w{2,4}$", "", template)
    parts = re.split(r"(\{\w+\})", stem)
    shapes = {"group": "[A-Za-z]+", "day": r"\d+", "subject": r"\d+", "trial": r"\d+"}
    pattern = ""
    for part in parts:
        token = re.fullmatch(r"\{(\w+)\}", part)
        if token is None:
            pattern += re.escape(part)
        elif token.group(1) in shapes:
            pattern += f"(?P<{token.group(1)}>{shapes[token.group(1)]})"
        else:
            return None
    return f"^{pattern}$" if "(?P<" in pattern else None


def wide_mapping(
    wide: WideImport, spec: WideSpec, *, long_file: str, censor_at_s: float
) -> dict[str, Any]:
    """The mapping file (as a dict) that reads ``long_file`` back through ``load_mapping``."""
    table = wide.table
    days = sorted({int(d) for d in table["day"]}) if len(table) else []
    identity = {"group": "group", "day": "day", "subject": "subject", "trial": "trial"}

    def sheet(columns: Sequence[str], **extra: Any) -> dict[str, Any]:
        present = [c for c in columns if c in table.columns and table[c].notna().any()]
        return {
            "file": long_file,
            "columns": {**identity, "video": "video", **{c: c for c in present}},
            **extra,
        }

    sheets: dict[str, Any] = {}
    layout = {
        "latencies": ("encounter_latency_s", "entry_latency_s"),
        "strategy": ("strategy",),
        "probe": ("first_hole_score",),
        "spatial": ("target_quadrant_time_s", "outside_quadrant_time_s", "path_length_cm"),
    }
    for name, columns in layout.items():
        if any(c in table.columns and table[c].notna().any() for c in columns):
            sheets[name] = sheet(
                columns, **({"censor_at_s": censor_at_s} if name == "latencies" else {})
            )
    single_day = len(days) == 1
    match: dict[str, Any] = {
        "keys": ["group", "subject", "trial"]
        if single_day
        else ["group", "day", "subject", "trial"],
        "use_video_path": True,
        # Day-1 file names repeat nowhere; with several days the name does not say which day.
        "allow_unique_basename": single_day,
    }
    pattern = _template_pattern(spec.video_template)
    if pattern:
        match["name_pattern"] = pattern
    if single_day:
        match["app_defaults"] = {"day": str(days[0])}
    return {"match": match, "sheets": sheets}


def write_wide_import(
    out_dir: str | Path, wide: WideImport, spec: WideSpec, *, censor_at_s: float
) -> dict[str, Path]:
    """Write ``lab_long.csv``, ``lab_mapping.yaml`` and ``import_report.md`` into ``out_dir``."""
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    long_path = folder / "lab_long.csv"
    wide.table.to_csv(long_path, index=False, encoding="utf-8-sig")
    mapping_path = folder / "lab_mapping.yaml"
    mapping_path.write_text(
        "# Written by 'barnes_validation.py import-wide'. Paths are relative to this file.\n"
        "# Use it as --mapping for validate / recompute / calibrate; edit match.* if the app's\n"
        "# results are named differently from the videos.\n"
        + yaml.safe_dump(
            wide_mapping(wide, spec, long_file=long_path.name, censor_at_s=censor_at_s),
            sort_keys=False,
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    lines = [
        "# Import of the lab's wide sheet",
        "",
        f"Source: `{spec.file.name}`; ceiling written into the mapping: {censor_at_s:g} s. "
        "Only counts and cell addresses are listed - no value of the sheet is repeated here.",
        "",
        "## What was read",
        "",
        *[f"- {n}" for n in wide.notes],
        "",
    ]
    for title, items in (
        ("Columns that matched no field", wide.unmapped_headers),
        ("Cells that could not be read", wide.unreadable_cells),
        ("Animal cells that could not be read", wide.unreadable_animals),
        ("Rows where Toca + Fora differs from the entry latency", wide.quadrant_mismatches),
    ):
        lines += [f"## {title} ({len(items)})", ""]
        lines += [f"- {item}" for item in items[:100]] or ["- none"]
        if len(items) > 100:
            lines.append(f"- ... and {len(items) - 100} more")
        lines.append("")
    report_path = folder / "import_report.md"
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return {"long": long_path, "mapping": mapping_path, "report": report_path}


# =============================================================================
# App results
# =============================================================================


_RUN_STAMP_RE: Final = re.compile(r"(\d{8}_\d{6}(?:_\d+)?)\.parquet$")


def newest_unified_file(folder: Path) -> Path:
    """The most recent ``unified*_summary_*.parquet`` below ``folder``.

    "Most recent" is the run timestamp the app writes into the name
    (``..._20261126_101530_123456.parquet``), then the file's modification time; sorting by
    NAME would rank ``unified_summary_*`` above every ``unified_partial_summary_*`` however old.
    """
    candidates = list(folder.rglob("unified*_summary_*.parquet"))
    if not candidates:
        raise ValidationInputError(f"no unified*_summary_*.parquet under {folder}")

    def age_key(path: Path) -> tuple[str, float]:
        match = _RUN_STAMP_RE.search(path.name)
        return (match.group(1) if match else "", path.stat().st_mtime)

    return max(candidates, key=age_key)


def _video_stem(row: Mapping[str, Any]) -> str:
    """The file stem of an app row's video, else its experiment id (``""`` when neither)."""
    parts = path_parts(row.get("video_path"))
    if parts:
        return parts[-1]
    experiment = row.get("experiment_id")
    return "" if _is_missing(experiment) else str(experiment)


def fill_identity_from_name(
    app: pd.DataFrame,
    pattern: str | None,
    defaults: Mapping[str, str] | None = None,
    *,
    label: str = "app",
) -> tuple[pd.DataFrame, list[str]]:
    """Fill BLANK group/day/subject/trial of the app rows from the video's file name.

    ``pattern`` is a regex with the named groups ``group``/``day``/``subject``/``trial``,
    searched (case-insensitively) in the video's file stem, else in the experiment id. A folder
    the app wrote (``Grupo_*/Dia_*/Sujeito_*/Tentativa_*``) or a column of the unified file always
    wins: only a blank field is filled. ``defaults`` fill the fields the name does not carry (the
    day, for videos kept in a ``Dia1`` folder) and only on rows whose name matched.
    """
    if not pattern:
        return app, []
    regex = re.compile(pattern, re.IGNORECASE)
    out = app.copy()
    filled = 0
    unmatched = 0
    for index in out.index:
        text = _video_stem(out.loc[index])
        found = regex.search(text) if text else None
        if found is None:
            unmatched += 1
            continue
        values = {
            name: normalize_token(found.group(name))
            for name in _NAME_GROUPS
            if name in regex.groupindex and found.group(name) is not None
        }
        for name, default in (defaults or {}).items():
            values.setdefault(name, normalize_token(default))
        touched = False
        for name, value in values.items():
            if value is not None and normalize_token(out.at[index, name]) is None:
                out.at[index, name] = value
                touched = True
        filled += int(touched)
    notes = [
        f"{label}: group/day/subject/trial taken from the video name (match.name_pattern) on "
        f"{filled} row(s); {unmatched} row(s) whose name does not fit it."
    ]
    return out, notes


def derive_trials(
    app: pd.DataFrame, *, label: str = "app", trial_from_order: bool = False
) -> tuple[pd.DataFrame, list[str]]:
    """Fill the ``trial`` column of the app rows, and say how each value was obtained.

    A lab working-memory protocol runs several trials per subject per day, so group/day/subject
    is not a row key. The app does not always know the trial number; in this order:

    1. an explicit ``trial`` value (a column of the unified file, a ``Tentativa_N`` folder, or the
       video name through ``match.name_pattern``);
    2. a number written in the experiment id or video path (``..._Trial_2``, ``Tentativa 3``,
       a live session's ``_t2`` suffix);
    3. only with ``trial_from_order``: the ORDER of the rows inside their group/day/subject
       (sorted by experiment id, then video path), numbered from 1 - and only where no row of
       that group/day/subject has a trial yet and the group/day/subject repeats.

    Order is OFF by default: a trial is a property of the recording, and numbering by the order
    of the ids pairs the wrong rows as soon as ids stop sorting like the sessions (live ids of a
    project with trials share ``day{d}_{g}_{s}``). The returned notes count every source, so the
    report states how much of the match leans on each.
    """
    out = app.copy()
    trials: list[str | None] = []
    sources: list[str] = []
    for _, row in out.iterrows():
        explicit = normalize_token(row.get("trial"))
        if explicit is not None:
            trials.append(explicit)
            sources.append("column")
            continue
        text = f"{row.get('experiment_id') or ''} {row.get('video_path') or ''}"
        named = _TRIAL_NAME_RE.search(text)
        suffix = _TRIAL_SUFFIX_RE.search(_video_stem(row))
        found = named or suffix
        trials.append(normalize_token(found.group(1)) if found else None)
        sources.append("name" if found else "")
    positions: dict[tuple[str | None, ...], list[int]] = {}
    for position, (_, row) in enumerate(out.iterrows()):
        key = tuple(normalize_token(row.get(k)) for k in ("group", "day", "subject"))
        if None not in key:
            positions.setdefault(key, []).append(position)
    repeated = 0
    for members in positions.values():
        if len(members) < 2 or any(trials[i] is not None for i in members):
            continue
        if not trial_from_order:
            repeated += len(members)
            continue
        ordered = sorted(
            members,
            key=lambda i: (
                str(out.iloc[i].get("experiment_id")),
                str(out.iloc[i].get("video_path")),
            ),
        )
        for number, position in enumerate(ordered, start=1):
            trials[position] = str(number)
            sources[position] = "order"
    out["trial"] = trials
    counts = {name: sources.count(name) for name in ("column", "name", "order")}
    notes: list[str] = []
    if counts["name"] or counts["order"]:
        notes.append(
            f"{label} trial numbers: {counts['column']} from a column, {counts['name']} from the "
            f"experiment id / video path, {counts['order']} assigned by order within "
            "group/day/subject (a guess at the lab's numbering: check it), "
            f"{len(trials) - sum(counts.values())} without a trial."
        )
    if repeated:
        notes.append(
            f"{label}: {repeated} video(s) share a group/day/subject and carry no trial number, "
            "so they cannot be told apart and match nothing when 'trial' is a match key. Name the "
            "trial in the video or folder (match.name_pattern, a Tentativa_N folder, a trial "
            "column) - or set match.trial_from_order to number them by experiment id, a guess."
        )
    return out, notes


def derive_censoring(
    app: pd.DataFrame, *, ceiling_s: float, label: str
) -> tuple[pd.DataFrame, list[str]]:
    """Flag latencies the app left without a ``*_censored`` value as censored when at the ceiling.

    The app's own flag is the truth. When the column is missing (an older report) or blank for a
    row that has a latency, the flag is DERIVED as ``latency >= ceiling_s`` so a 240 s ceiling
    value never reaches the "observed" statistics; the notes count what was derived.
    """
    out = app.copy()
    notes: list[str] = []
    for event in ("encounter", "entry"):
        latency, flag = f"{event}_latency_s", f"{event}_censored"
        derived = 0
        values = []
        for value, existing in zip(out[latency], out[flag], strict=True):
            if existing is None and math.isfinite(value):
                values.append(bool(value >= ceiling_s - _CENSOR_TOLERANCE_S))
                derived += 1
            else:
                values.append(existing)
        out[flag] = pd.Series(values, index=out.index, dtype=object)
        if derived:
            notes.append(
                f"{label}: {derived} {event} latenc{'y' if derived == 1 else 'ies'} had no "
                f"censoring flag; derived as latency >= {ceiling_s:g} s."
            )
    return out, notes


def apply_ceiling(
    app: pd.DataFrame, ceiling_s: float, *, rows: Iterable[int] | None = None
) -> tuple[pd.DataFrame, dict[str, dict[str, int]]]:
    """Censor the app's latencies at the lab's ceiling, the way the lab's own are.

    The lab scores "did not happen within ``ceiling_s``" as the ceiling (180 s on the lab's
    sheet, 240 s in the protocol), and the app may run with another ``max_trial_s``: a latency
    the app measured at 200 s is, by the lab's rule, a rat that had not encountered the hole
    yet. So, on a COPY, every app latency at or above the ceiling is flagged censored (an app
    flag that is already ``True`` is never lowered) and values above it are set to the ceiling.
    Applied on both sides before anything is compared; the counts (restricted to ``rows`` when
    given) say how many values the ceiling changed.
    """
    out = app.copy()
    counted = set(out.index) if rows is None else set(rows)
    counts: dict[str, dict[str, int]] = {}
    for event in ("encounter", "entry"):
        latency, flag = f"{event}_latency_s", f"{event}_censored"
        values = pd.to_numeric(out[latency], errors="coerce").to_numpy(dtype=float)
        at_ceiling = np.isfinite(values) & (values >= ceiling_s - _CENSOR_TOLERANCE_S)
        flags = [bool(f) if not _is_missing(f) else None for f in out[flag]]
        newly = [bool(hit) and f is not True for hit, f in zip(at_ceiling, flags, strict=True)]
        above = [bool(hit) and v > ceiling_s for hit, v in zip(at_ceiling, values, strict=True)]
        out[flag] = pd.Series(
            [True if hit else f for hit, f in zip(at_ceiling, flags, strict=True)],
            index=out.index,
            dtype=object,
        )
        out[latency] = np.where(at_ceiling, np.minimum(values, ceiling_s), values)
        positions = [i for i, label in enumerate(out.index) if label in counted]
        counts[event] = {
            "newly_censored": sum(newly[i] for i in positions),
            "clamped_to_ceiling": sum(above[i] for i in positions),
        }
    return out, counts


def read_unified(
    path: str | Path,
    overrides: Mapping[str, str] | None = None,
    *,
    max_trial_s: float = DEFAULT_CENSOR_AT_S,
    match: MatchSpec | None = None,
) -> tuple[pd.DataFrame, list[str]]:
    """Read the app's unified summary into :data:`APP_COLUMNS`.

    ``path`` is a ``unified*_summary_*.parquet`` (raw column names), or a folder: the NEWEST
    such file below it (:func:`newest_unified_file`); the file used is always named in
    ``notes``, with a warning when it is a partial (selected videos only) report. A missing
    column becomes blank and is listed in ``notes`` (for example the ``barnes_*`` columns
    before the reports stage exists in the app version); a missing or blank censoring flag
    is derived from the latency (:func:`derive_censoring`) and the trial numbers are derived
    when absent (:func:`derive_trials`), both stated in the notes.
    """
    target = Path(path)
    notes: list[str] = []
    if target.is_dir():
        target = newest_unified_file(target)
    notes.append(f"Unified file used: {target}")
    if "partial" in target.name:
        notes.append(
            "WARNING: this is a PARTIAL unified report (only the videos that were selected); "
            "every other lab row will show as unmatched."
        )
    frame = read_table(target, sheet=None, header_row=1, encoding=None, delimiter=None)
    names = {
        **{k: v for k, v in UNIFIED_COLUMNS.items()},
        **{k: (v,) for k, v in (overrides or {}).items()},
    }
    out = pd.DataFrame(index=frame.index)
    for canonical in APP_COLUMNS:
        present = [h for h in names[canonical] if h in frame.columns]
        if not present and canonical == "visit_rule":
            # Not a missing measurement: before TASK-089 S8 every visit was bbox_cover.
            out[canonical] = LEGACY_VISIT_RULE
            notes.append(
                f"{target.name}: no {names[canonical]} column (an app version before the visit "
                f"rule): every visit was measured with {LEGACY_VISIT_RULE}"
            )
            continue
        if not present:
            out[canonical] = np.nan if canonical in _APP_NUMERIC else None
            notes.append(f"{target.name}: column {names[canonical]} not found ({canonical} blank)")
            continue
        # The v2 name first; a row where it is empty takes the 8.1 name's value (a report that
        # mixes summaries written by both versions has each metric in one column or the other).
        values = frame[present[0]].copy()
        for header in present[1:]:
            empty = values.map(_is_missing)
            usable = empty & ~frame[header].map(_is_missing)
            if usable.any():
                values = values.where(~usable, frame[header])
                notes.append(_fallback_note(target.name, canonical, header, int(usable.sum())))
        out[canonical] = values
        if canonical == "path_length_cm" and present[0] != names[canonical][0]:
            notes.append(
                _fallback_note(target.name, canonical, present[0], int(values.notna().sum()))
            )
    app = coerce_app_frame(out)
    blank_rule = (app["status"] == "ok") & app["visit_rule"].isna()
    if blank_rule.any():
        # A computed trial with a blank rule was measured before TASK-089 S8 (its summary
        # predates the column): bbox_cover, the only rule there was.
        app.loc[blank_rule, "visit_rule"] = LEGACY_VISIT_RULE
        notes.append(
            f"{target.name}: {int(blank_rule.sum())} computed row(s) have a blank visit rule "
            f"(summaries written before the rule existed): read as {LEGACY_VISIT_RULE}"
        )
    app, trial_notes = derive_identity(app, match, label=target.name)
    app, censor_notes = derive_censoring(app, ceiling_s=max_trial_s, label=target.name)
    return app, [*notes, *trial_notes, *censor_notes]


def _fallback_note(file_name: str, canonical: str, header: str, rows: int) -> str:
    """How many rows of ``canonical`` came from the 8.1 column ``header`` instead of the v2 one."""
    if canonical == "path_length_cm":
        return (
            f"{file_name}: {canonical}: {rows} row(s) have only '{header}' (START -> entry), not "
            "the whole trial's path; a v2 report has barnes_trial_path_length_cm."
        )
    return (
        f"{file_name}: {canonical}: {rows} row(s) filled from '{header}' "
        "(the 8.1 name; the v2 column was empty there)."
    )


def coerce_app_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Types of the canonical app columns: floats for numbers, True/False/None for flags."""
    out = frame.copy()
    for column in _APP_NUMERIC:
        out[column] = pd.to_numeric(out[column], errors="coerce").astype(float)
    for column in _APP_FLAGS:
        out[column] = out[column].map(parse_flag).astype(object)
    for column in ("status", "trial_type", "strategy_auto", "strategy", "visit_rule"):
        out[column] = out[column].map(lambda v: None if _is_missing(v) else str(v))
    return out.reset_index(drop=True)


#: How :func:`visit_rule_notes` lists the rows whose rule nobody recorded.
UNKNOWN_VISIT_RULE: Final = "unknown"


def visit_rule_notes(app: pd.DataFrame, indexes: Iterable[int] | None = None) -> list[str]:
    """Which visit rule measured the app rows (TASK-089 S8); a WARNING when they mix rules.

    A comparison that pools ``bbox_cover`` and ``head_point`` rows measures neither rule, so the
    report says so instead of averaging them silently. A row that may carry metrics (status
    ``ok`` or unknown) with no rule is counted as ``unknown`` and warned about: nothing says
    which rule measured it. A row the app could not compute has no rule to report.
    """
    rows = app if indexes is None else app.loc[[i for i in indexes if i in app.index]]
    if "visit_rule" not in rows.columns or rows.empty:
        return []
    status = rows["status"] if "status" in rows.columns else pd.Series(None, index=rows.index)
    measured = status.map(lambda v: _is_missing(v) or str(v) == "ok").astype(bool)
    rules = rows.loc[measured, "visit_rule"].map(
        lambda v: UNKNOWN_VISIT_RULE if _is_missing(v) else str(v)
    )
    counts = rules.value_counts().sort_index()
    if counts.empty:
        return []
    listed = ", ".join(f"{rule} ({n})" for rule, n in counts.items())
    notes = []
    unknown = int(counts.get(UNKNOWN_VISIT_RULE, 0))
    if unknown:
        notes.append(
            f"WARNING: {unknown} app row(s) have no visit rule, so the rule that measured them "
            f"is unknown ({listed}). Recompute them, or read a report that records the rule."
        )
    known = counts.drop(UNKNOWN_VISIT_RULE, errors="ignore")
    if len(known) > 1:
        notes.append(
            f"WARNING: the app rows mix visit rules: {listed}. Compare one rule at a time "
            "(recompute with --set visit_rule=...)."
        )
    elif not unknown:
        notes.append(f"Visit rule of the app rows: {listed}.")
    return notes


def fallback_notes(app: pd.DataFrame, indexes: Iterable[int] | None = None) -> list[str]:
    """How much of the ``head_point`` rows was judged by the body centre (S8 review).

    Those frames may miss or add pokes, so a calibration that rewards ``head_point`` on rows
    with a large share has to be read with it. Nothing when no row has the share.
    """
    from zebtrack.analysis.protocols.barnes.head_point import FALLBACK_WARN_FRACTION

    rows = app if indexes is None else app.loc[[i for i in indexes if i in app.index]]
    if "head_point_fallback_fraction" not in rows.columns:
        return []
    shares = pd.to_numeric(rows["head_point_fallback_fraction"], errors="coerce").dropna()
    if shares.empty:
        return []
    above = int((shares > FALLBACK_WARN_FRACTION).sum())
    return [
        f"head_point centre fallback over {len(shares)} row(s): median {shares.median():.0%}, "
        f"max {shares.max():.0%}; {above} row(s) above {FALLBACK_WARN_FRACTION:.0%} (those "
        "frames may miss or add nose pokes; see app_head_point_fallback_fraction in the "
        "pairs)."
    ]


def metrics_row(
    metrics: Mapping[str, Any], *, window_start_s: float | None = None
) -> dict[str, Any]:
    """One canonical app row from a ``report["protocol_metrics"]`` dict.

    A status other than ``ok`` leaves every metric blank (the status is kept, so the report
    can say WHY the app has no value).
    """
    row: dict[str, Any] = {column: None for column in APP_COLUMNS}
    start = math.nan if window_start_s is None else float(window_start_s)
    if metrics.get("status") != "ok":
        row["status"] = f"{metrics.get('status')}:{metrics.get('reason')}"
        for column in _APP_NUMERIC:
            row[column] = math.nan
        row["t_start_s"] = start
        return row
    row.update(
        status="ok",
        trial_type=metrics.get("trial_type"),
        t_start_s=start,
        encounter_latency_s=metrics.get("encounter_latency_s"),
        encounter_censored=metrics.get("encounter_censored"),
        entry_latency_s=metrics.get("entry_latency_s"),
        entry_censored=metrics.get("entry_censored"),
        primary_errors=metrics.get("primary_errors"),
        total_errors=metrics.get("total_errors"),
        strategy_auto=metrics.get("strategy_auto"),
        strategy=metrics.get("strategy"),
        # metrics without the key predate TASK-089 S8: bbox_cover was the only rule
        visit_rule=metrics.get("visit_rule", LEGACY_VISIT_RULE),
        **{column: _metric(metrics, column) for column in _METRIC_KEYS},
    )
    return row


def _metric(metrics: Mapping[str, Any], column: str) -> Any:
    """The value of canonical app ``column`` in a ``protocol_metrics`` dict, v2 name first.

    A v2 key that exists but is blank (``None``) is the answer: the 8.1 fallback is only
    consulted when the v2 key is absent, so a newer run never reads an older name's value.
    """
    for key in _METRIC_KEYS[column]:
        if key in metrics:
            return metrics[key]
    return None


# =============================================================================
# Matching
# =============================================================================


@dataclass
class MatchResult:
    """Outcome of matching one lab sheet with the app rows (indexes are DataFrame labels)."""

    pairs: list[tuple[int, int]] = field(default_factory=list)
    lab_unmatched: list[int] = field(default_factory=list)
    app_unmatched: list[int] = field(default_factory=list)
    ambiguous: list[dict[str, Any]] = field(default_factory=list)
    rules: dict[int, str] = field(default_factory=dict)
    reasons: dict[int, str] = field(default_factory=dict)


def _key_of(
    row: Mapping[str, Any], keys: Sequence[str], aliases: Mapping[str, Mapping[str, str]]
) -> tuple[str, ...] | None:
    values: list[str] = []
    for key in keys:
        token = normalize_token(row.get(key))
        if token is None:
            return None
        values.append(aliases.get(key, {}).get(token, token))
    return tuple(values)


def match_rows(lab: pd.DataFrame, app: pd.DataFrame, spec: MatchSpec) -> MatchResult:
    """Match lab rows with app rows, in this order, first rule with a candidate wins:

    1. **video path** — the lab row has a path of two or more components and an app row shares
       the longest trailing run of components (at least two; so ``Dia_2/CECT_4/CECT_4.mp4`` is
       not confused with day 1). A lab row WITH such a path never falls through to the key:
       without a path match it is reported as unmatched;
    2. **key** — the normalised ``match.keys`` tuple (group/day/subject, plus ``trial`` when
       the lab runs several trials per day);
    3. **unique basename** — only with ``allow_unique_basename`` and a name that occurs once
       on the lab side and once on the app side.

    A rule with several candidates, or two lab rows claiming one app row, is reported in
    ``ambiguous`` and matched to nothing. Unmatched rows of both sides are listed.
    """
    keys = [k for k in spec.keys if k in lab.columns]
    app_keys = {i: _key_of(app.loc[i], keys, spec.aliases) for i in app.index}
    app_paths = {i: path_parts(app.at[i, "video_path"]) for i in app.index}
    app_stems = {
        i: (path_parts(app.at[i, "video_path"]) or path_parts(app.at[i, "experiment_id"]) or ("",))[
            -1
        ]
        for i in app.index
    }
    lab_stems = {
        i: (path_parts(lab.at[i, "video"]) or ("",))[-1] if "video" in lab.columns else ""
        for i in lab.index
    }
    result = MatchResult()
    claims: dict[int, list[int]] = {}

    for li in lab.index:
        row = lab.loc[li]
        candidates: list[int] = []
        rule = ""
        lab_path = path_parts(row.get("video")) if "video" in lab.columns else ()
        if spec.use_video_path and len(lab_path) >= 2:
            candidates = _closest_paths(lab_path, app_paths)
            rule = "video_path"
            if not candidates:
                # A lab row that names its video must match THAT video: falling back to the
                # key could pair it with another trial of the same animal, silently.
                result.lab_unmatched.append(li)
                result.reasons[li] = (
                    "the row has a video path and no app video shares two or more path "
                    "components with it (to match it by group/day/subject instead, drop the "
                    "video column from the mapping or set use_video_path: false)"
                )
                continue
        if not candidates and keys:
            lab_key = _key_of(row, keys, spec.aliases)
            if lab_key is not None:
                candidates = [ai for ai, ak in app_keys.items() if ak == lab_key]
                rule = "key"
        if not candidates and spec.allow_unique_basename and lab_stems[li]:
            same_lab = [k for k, s in lab_stems.items() if s == lab_stems[li]]
            same_app = [ai for ai, s in app_stems.items() if s == lab_stems[li]]
            if len(same_lab) == 1 and len(same_app) == 1:
                candidates, rule = same_app, "basename"
            elif same_app:
                result.ambiguous.append(
                    {
                        "lab": li,
                        "rule": "basename",
                        "candidates": same_app,
                        "reason": "the file name is not unique",
                    }
                )
                continue
        if len(candidates) == 1:
            claims.setdefault(candidates[0], []).append(li)
            result.rules[li] = rule
        elif len(candidates) > 1:
            result.ambiguous.append(
                {
                    "lab": li,
                    "rule": rule,
                    "candidates": candidates,
                    "reason": "several app rows fit",
                }
            )
        else:
            result.lab_unmatched.append(li)

    for ai, lab_rows in claims.items():
        if len(lab_rows) == 1:
            result.pairs.append((lab_rows[0], ai))
        else:
            for li in lab_rows:
                result.ambiguous.append(
                    {
                        "lab": li,
                        "rule": result.rules.get(li, ""),
                        "candidates": [ai],
                        "reason": "several lab rows claim the same app row",
                    }
                )
    paired_app = {ai for _li, ai in result.pairs}
    result.app_unmatched = [ai for ai in app.index if ai not in paired_app]
    result.pairs.sort()
    return result


def _closest_paths(
    lab_path: tuple[str, ...], app_paths: Mapping[int, tuple[str, ...]]
) -> list[int]:
    """App rows whose path shares the LONGEST trailing run of components with ``lab_path``.

    At least two components must agree (a bare file name repeats across days), and only the
    rows at the maximum count: ``Dia_2/CECT_4/CECT_4`` beats ``Dia_1/CECT_4/CECT_4`` (three
    shared components against two); a tie stays a tie, so it is reported as ambiguous.
    """
    best = 0
    found: list[int] = []
    for index, parts in app_paths.items():
        shared = 0
        for a, b in zip(reversed(lab_path), reversed(parts), strict=False):
            if a != b:
                break
            shared += 1
        if shared < 2 or shared < best:
            continue
        if shared > best:
            best, found = shared, []
        found.append(index)
    return found


def build_pair_table(
    lab: pd.DataFrame, app: pd.DataFrame, pairs: Sequence[tuple[int, int]]
) -> pd.DataFrame:
    """Matched rows side by side: ``lab_*`` and ``app_*`` columns plus the row identity."""
    if not pairs:
        return pd.DataFrame(columns=["lab_index", "app_index"])
    lab_rows = [li for li, _ in pairs]
    app_rows = [ai for _, ai in pairs]
    left = lab.loc[lab_rows].add_prefix("lab_").reset_index(drop=True)
    right = app.loc[app_rows].add_prefix("app_").reset_index(drop=True)
    table = pd.concat([left, right], axis=1)
    table.insert(0, "app_index", app_rows)
    table.insert(0, "lab_index", lab_rows)
    return table


def match_summary(lab: pd.DataFrame, app: pd.DataFrame, result: MatchResult) -> dict[str, Any]:
    """Counts and the unmatched/ambiguous rows of one sheet, ready for the report."""

    def lab_view(i: int) -> dict[str, Any]:
        row = lab.loc[i]
        return {
            "sheet_row": int(row["source_row"]),
            **{k: _plain(row.get(k)) for k in _IDENTITY_FIELDS if k in lab.columns},
        }

    def app_view(i: int) -> dict[str, Any]:
        row = app.loc[i]
        return {
            k: _plain(row.get(k))
            for k in ("group", "day", "subject", "trial", "experiment_id", "video_path")
        }

    return {
        "lab_rows": len(lab),
        "app_rows": len(app),
        "matched": len(result.pairs),
        "by_rule": {
            rule: sum(1 for r in result.rules.values() if r == rule)
            for rule in sorted(set(result.rules.values()))
        },
        "lab_unmatched": [
            {**lab_view(i), **({"reason": result.reasons[i]} if i in result.reasons else {})}
            for i in result.lab_unmatched
        ],
        "app_unmatched": [app_view(i) for i in result.app_unmatched],
        "ambiguous": [
            {
                **lab_view(item["lab"]),
                "rule": item["rule"],
                "reason": item["reason"],
                "candidates": [app_view(c) for c in item["candidates"]],
            }
            for item in result.ambiguous
        ],
    }


def _plain(value: Any) -> Any:
    return None if _is_missing(value) else jsonable(value)


# =============================================================================
# Comparison of one sheet
# =============================================================================


def compare_sheet(
    name: str, pairs: pd.DataFrame, *, lab_ceiling: float = DEFAULT_CENSOR_AT_S
) -> dict[str, Any]:
    """Statistics of one lab sheet's matched pairs (see the module docstring for the rules)."""
    block: dict[str, Any] = {"pairs": len(pairs)}
    if pairs.empty:
        return block

    def col(prefix: str, field_name: str) -> pd.Series:
        return pairs[f"{prefix}_{field_name}"]

    def has(prefix: str, field_name: str) -> bool:
        return f"{prefix}_{field_name}" in pairs.columns

    if name == "latencies":
        for event in ("encounter", "entry"):
            lat = f"{event}_latency_s"
            if has("lab", lat):
                block[event] = latency_comparison(
                    col("app", lat),
                    col("app", f"{event}_censored"),
                    col("lab", lat),
                    col("lab", f"{event}_censored"),
                    lab_ceiling=lab_ceiling,
                )
        for errors in ("primary_errors", "total_errors"):
            if has("lab", errors):
                block[errors] = count_block(
                    col("app", errors).to_numpy(dtype=float),
                    col("lab", errors).to_numpy(dtype=float),
                )
    elif name == "strategy":
        if has("lab", "strategy"):
            block["strategy"] = _strategy_block(pairs)
    elif name == "probe":
        if has("lab", "first_hole_score"):
            block["score"] = count_block(
                col("app", "first_hole_score").to_numpy(dtype=float),
                col("lab", "first_hole_score").to_numpy(dtype=float),
            )
        if has("lab", "attempts"):
            block["attempts"] = count_block(
                col("app", "attempts_to_target").to_numpy(dtype=float),
                col("lab", "attempts").to_numpy(dtype=float),
            )
        if has("lab", "first_error_latency_s"):
            block["first_error_latency"] = _first_error_block(pairs)
    elif name == "spatial":
        for lab_field in ("target_quadrant_time_s", "outside_quadrant_time_s", "path_length_cm"):
            if has("lab", lab_field):
                block[lab_field] = agreement_block(
                    col("app", lab_field).to_numpy(dtype=float),
                    col("lab", lab_field).to_numpy(dtype=float),
                )
    if has("lab", "start_time_s"):
        block["start_offset"] = asdict(
            start_offset_distribution(
                col("app", "t_start_s").to_numpy(dtype=float),
                col("lab", "start_time_s").to_numpy(dtype=float),
            )
        )
    return block


def _strategy_block(pairs: pd.DataFrame) -> dict[str, Any]:
    lab = pairs["lab_strategy"]
    app = pairs["app_strategy_auto"]
    usable = lab.notna() & app.notna()
    kappa = cohen_kappa(app[usable].tolist(), lab[usable].tolist())
    return {
        "counts": {
            "pairs": len(pairs),
            "lab_missing": int(lab.isna().sum()),
            "app_missing": int((lab.notna() & app.isna()).sum()),
            "compared": int(usable.sum()),
        },
        "kappa": asdict(kappa),
    }


def _first_error_block(pairs: pd.DataFrame) -> dict[str, Any]:
    lab = pd.to_numeric(pairs["lab_first_error_latency_s"], errors="coerce")
    app = pd.to_numeric(pairs["app_first_error_latency_s"], errors="coerce")
    return {
        "missing": {
            "both_present": int((lab.notna() & app.notna()).sum()),
            "both_blank": int((lab.isna() & app.isna()).sum()),
            "lab_only": int((lab.notna() & app.isna()).sum()),
            "app_only": int((lab.isna() & app.notna()).sum()),
        },
        "agreement": agreement_block(app.to_numpy(dtype=float), lab.to_numpy(dtype=float)),
    }


# =============================================================================
# Validation run (lab sheets x app table)
# =============================================================================


@dataclass
class ValidationResult:
    """Everything a run produced: a JSON-able summary plus the row-level tables."""

    summary: dict[str, Any]
    pair_tables: dict[str, pd.DataFrame]
    notes: list[str] = field(default_factory=list)


def load_lab_tables(mapping: ValidationMapping) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Read every mapped lab sheet; ``notes`` collects cells that could not be read."""
    tables: dict[str, pd.DataFrame] = {}
    notes: list[str] = []
    for name, spec in mapping.sheets.items():
        tables[name], sheet_notes = read_lab_sheet(spec)
        notes.extend(sheet_notes)
    return tables, notes


_LAB_NOTE_RE: Final = re.compile(r"(\w+) row (\d+): ")


def lab_notes_without(
    notes: Sequence[str],
    lab_tables: Mapping[str, pd.DataFrame],
    matches: Mapping[str, MatchResult],
    held: Iterable[int],
    split: Mapping[str, Any],
    spec: MatchSpec,
) -> list[str]:
    """``notes`` of :func:`load_lab_tables` without the sheet rows of held-out animals.

    The sheets are read whole, before anything knows which animals are held back, so a cell
    that could not be read would point at a held-out animal's row in the report. A row is told
    only when it is known to be another animal's: it matched an app row that is not ``held``,
    or (a trial with no results) its group and subject are in the calibration or test set of
    ``split``, the ``split.json`` data. A row that names a validation animal, or whose animal
    cannot be read, is never told.
    """
    sets = split["sets"]
    guarded = {_animal_key(item, -1) for item in sets["validation"]}
    open_animals = {_animal_key(item, -1) for s in ("calibration", "test") for item in sets[s]}
    out_of_bounds = set(held)
    told: set[tuple[str, int]] = set()
    for name, result in matches.items():
        table = lab_tables[name]
        app_row = dict(result.pairs)
        unsure = {a["lab"] for a in result.ambiguous if out_of_bounds.intersection(a["candidates"])}
        for li in table.index:
            if _is_animal_of(table.loc[li], guarded, spec) or li in unsure:
                continue
            if li in app_row:
                known = app_row[li] not in out_of_bounds
            else:
                known = _is_animal_of(table.loc[li], open_animals, spec)
            if known:
                told.add((name, int(table.at[li, "source_row"])))
    kept = []
    for note in notes:
        found = _LAB_NOTE_RE.match(note)
        if found is None or (found.group(1), int(found.group(2))) in told:
            kept.append(note)
    return kept


def _is_animal_of(
    row: Mapping[str, Any], animals: Iterable[tuple[str, str]], spec: MatchSpec
) -> bool:
    """Whether a lab row's (group, subject) is one of ``animals``; a blank group fits any."""
    group, subject = (
        spec.aliases.get(key, {}).get(token, token) if token is not None else None
        for key, token in ((k, normalize_token(row.get(k))) for k in ("group", "subject"))
    )
    return any(s == subject and (not g or not group or g == group) for g, s in animals)


def match_all(
    lab_tables: Mapping[str, pd.DataFrame], app: pd.DataFrame, spec: MatchSpec
) -> dict[str, MatchResult]:
    """Match each lab sheet independently with the app rows."""
    return {name: match_rows(table, app, spec) for name, table in lab_tables.items()}


def evaluate(
    lab_tables: Mapping[str, pd.DataFrame],
    app: pd.DataFrame,
    matches: Mapping[str, MatchResult],
    *,
    only_app_rows: Iterable[int] | None = None,
) -> ValidationResult:
    """Compare every matched sheet; ``only_app_rows`` restricts to a subset of app rows."""
    keep = None if only_app_rows is None else set(only_app_rows)
    summary: dict[str, Any] = {}
    pair_tables: dict[str, pd.DataFrame] = {}
    for name, table in lab_tables.items():
        result = matches[name]
        pairs = [(li, ai) for li, ai in result.pairs if keep is None or ai in keep]
        ceiling = float(table.attrs.get("censor_at_s", DEFAULT_CENSOR_AT_S))
        censored_app, ceiling_counts = (
            apply_ceiling(app, ceiling, rows=[ai for _li, ai in pairs])
            if name == "latencies"
            else (app, {})
        )
        pair_table = build_pair_table(table, censored_app, pairs)
        pair_tables[name] = pair_table
        block = compare_sheet(name, pair_table, lab_ceiling=ceiling)
        if ceiling_counts:
            block["ceiling"] = {"censor_at_s": ceiling, **ceiling_counts}
        if keep is None:
            block["matching"] = match_summary(table, app, result)
        else:
            block["matching"] = {"lab_rows": len(table), "matched": len(pairs)}
        if not pair_table.empty and "app_status" in pair_table.columns:
            statuses = pair_table["app_status"].fillna("missing").value_counts()
            block["app_status"] = {str(k): int(v) for k, v in statuses.items()}
        summary[name] = block
    trials = visit_trial_counts(pair_tables)
    if trials is not None:
        summary["visit_trials"] = trials
    return ValidationResult(summary=summary, pair_tables=pair_tables)


# =============================================================================
# Recompute (analysis only, through the real public entry)
# =============================================================================

# Parameter groups of the calibration, in the order they are optimised (a later group may
# depend on an earlier one: errors depend on the visits and on where the trial ends).
PARAM_GROUPS: Final[dict[str, tuple[str, ...]]] = {
    "visits": ("visit_min_cover", "visit_enter_frames", "visit_exit_frames"),
    # TASK-089 S8: the nose-poke rule. Judged on the same metrics as "visits"; a candidate
    # whose rule is not head_point keeps the head_point-only values (see HEAD_POINT_GROUP).
    "head_point": (
        "visit_rule",
        "heading_window_s",
        "heading_min_displacement_fraction",
        "poke_min_area_fraction",
        "visit_max_speed_cm_s",
    ),
    "entry": (
        "entry_min_cover",
        "entry_max_visible_fraction",
        "entry_hold_s",
        "entry_absent_s",
    ),
    "strategy": (
        "center_radius_ratio",
        "strategy_direct_max_errors",
        "strategy_serial_min_adjacent_fraction",
        "strategy_serial_max_center_crossings",
        "strategy_adjacent_max_step",
    ),
}

#: Candidate values per parameter (the default grid; ``--grid`` replaces entries). The
#: current default of each parameter is included so "no change" is always a candidate.
DEFAULT_GRID: Final[dict[str, list[Any]]] = {
    "visit_min_cover": [0.2, 0.3, 0.4, 0.5],
    "visit_enter_frames": [1, 2, 3],
    "visit_exit_frames": [2, 3, 5],
    # head_point (TASK-089 S8): 3 x 3 x 2 = 18 head_point candidates + 2 bbox_cover ones (the
    # slowdown filter off and on: it applies to both rules, so bbox_cover is tried with it
    # too and a gain from the filter alone is never credited to the rule). heading_window_s
    # only bounds the tracking gaps the heading survives; it stays at its value here and is
    # reachable through --set or a --grid file.
    "visit_rule": ["bbox_cover", "head_point"],
    "heading_min_displacement_fraction": [0.15, 0.25, 0.4],
    "poke_min_area_fraction": [0.5, 0.6, 0.7],
    "visit_max_speed_cm_s": [None, 5.0],
    # Centred on the S8b-calibrated entry defaults (0.3 / 0.5 / 0.3 s; VALIDATION.md §7.6).
    "entry_min_cover": [0.25, 0.3, 0.4],
    "entry_max_visible_fraction": [0.35, 0.5, 0.65],
    "entry_hold_s": [0.2, 0.3, 0.5],
    "entry_absent_s": [2.0, 3.0, 5.0],
    "center_radius_ratio": [0.4, 0.5, 0.6],
    "strategy_direct_max_errors": [2, 3, 4],
    "strategy_serial_min_adjacent_fraction": [0.5, 2.0 / 3.0, 0.8],
    "strategy_serial_max_center_crossings": [0, 1, 2],
    "strategy_adjacent_max_step": [2],
}

#: The group whose candidates are visit rules. Its parameters other than the rule and the
#: slowdown filter only mean something to ``head_point``: a candidate with another rule keeps
#: them at their current values (one candidate per filter value, not one per meaningless
#: combination). The default grid gives 18 ``head_point`` + 2 ``bbox_cover`` candidates.
HEAD_POINT_GROUP: Final = "head_point"
_HEAD_POINT_RULE: Final = "head_point"
#: The ``head_point`` group's parameters that apply to every rule (kept in the pruning).
_RULE_SHARED_KEYS: Final = ("visit_max_speed_cm_s",)

_PRESET_KEYS: Final = (
    "entry_min_cover",
    "entry_max_visible_fraction",
    "entry_hold_s",
    "entry_absent_s",
    "entry_min_reference_frames",
)


@dataclass(frozen=True)
class CaseFiles:
    """The result files of one analysed video."""

    base: str
    trajectory: Path
    arena: Path | None
    rois: Path | None
    group: str | None
    day: str | None
    subject: str | None
    trial: str | None = None


def discover_cases(root: str | Path) -> tuple[list[CaseFiles], list[str]]:
    """Find every ``3_CoordMovimento_<base>.parquet`` below ``root`` and its zone files.

    Group/day/subject (and the trial, from a ``Tentativa_*``/``Trial_*`` folder when there is
    one) come from the folders the app writes.
    Multi-aquarium trajectories (``*_aquarium_N``) are skipped with a note.
    """
    base_dir = Path(root)
    if not base_dir.is_dir():
        raise ValidationInputError(f"results folder not found: {base_dir}")
    cases: list[CaseFiles] = []
    skipped = 0
    for trajectory in sorted(base_dir.rglob(f"{_TRAJECTORY_PREFIX}*.parquet")):
        base = trajectory.name[len(_TRAJECTORY_PREFIX) : -len(".parquet")]
        if re.search(r"_aquarium_\d+$", base):
            skipped += 1
            continue
        arena = trajectory.with_name(f"{_ARENA_PREFIX}{base}.parquet")
        rois = trajectory.with_name(f"{_ROIS_PREFIX}{base}.parquet")
        identity: dict[str, str | None] = dict.fromkeys(("group", "day", "subject", "trial"))
        folders = trajectory.parent.relative_to(base_dir).parts
        for part in folders:
            for field_name, pattern in _FOLDER_RE.items():
                match = pattern.match(part)
                if match and identity[field_name] is None:
                    identity[field_name] = normalize_token(match.group(1))
        for part in reversed(folders):  # the INNERMOST trial folder: an outer one never wins
            trial = _TRIAL_FOLDER_RE.match(part)
            if trial:
                identity["trial"] = str(int(trial.group(1)))
                break
        cases.append(
            CaseFiles(
                base=base,
                trajectory=trajectory,
                arena=arena if arena.is_file() else None,
                rois=rois if rois.is_file() else None,
                **identity,
            )
        )
    # counted, never named: a path could be a validation animal's
    notes = (
        [f"{skipped} multi-aquarium trajectory file(s) skipped (Barnes is one arena)."]
        if skipped
        else []
    )
    return cases, notes


def case_identities(
    cases: Sequence[CaseFiles],
    match: MatchSpec | None,
    entries: Sequence[Mapping[str, Any] | None] | None = None,
) -> tuple[pd.DataFrame, list[str]]:
    """One app row per case: group/day/subject/trial/experiment/video path, and the notes.

    The trial comes from a ``Tentativa_*`` folder or the project entry, else from the name
    (``match.name_pattern``, ``..._Trial_2``, a ``_t2`` suffix), and only with
    ``match.trial_from_order`` from the order within group/day/subject
    (:func:`derive_identity`); how many of each is in the notes.
    """
    rows = []
    for case, entry in zip(cases, entries or [None] * len(cases), strict=True):
        stored_trial = normalize_token(((entry or {}).get("metadata") or {}).get("trial"))
        rows.append(
            {
                **{column: None for column in APP_COLUMNS},
                **{column: math.nan for column in _APP_NUMERIC},
                "group": case.group,
                "day": case.day,
                "subject": case.subject,
                "trial": case.trial if case.trial is not None else stored_trial,
                "experiment_id": case.base,
                "video_path": (entry or {}).get("path"),
            }
        )
    return derive_identity(
        coerce_app_frame(pd.DataFrame(rows, columns=list(APP_COLUMNS))), match, label="results"
    )


def check_override_keys(overrides: Mapping[str, Any]) -> None:
    """Refuse override names that are not ``BarnesParams`` fields.

    Raises:
        ValidationInputError: lists the unknown names and every valid one.
    """
    from zebtrack.analysis.protocols.barnes.contract import BarnesParams

    valid = set(BarnesParams.model_fields)
    unknown = sorted(str(k) for k in overrides if k not in valid)
    if unknown:
        raise ValidationInputError(
            f"unknown BarnesParams parameter(s) {unknown}; valid names: {sorted(valid)}"
        )


def preset_kwargs(params: Mapping[str, Any], *, k_frames: int = 5) -> dict[str, Any]:
    """``barnes_maze_preset_v2`` keyword arguments from effective ``BarnesParams`` values."""
    kwargs: dict[str, Any] = {"k_frames": k_frames, "max_s": float(params["max_trial_s"])}
    for key in _PRESET_KEYS:
        kwargs[key] = params[key]
    return kwargs


class CaseRunner(Protocol):
    """What :func:`calibrate` needs from a recomputer (so it can be tested without the app)."""

    notes: list[str]

    @property
    def base_params(self) -> dict[str, Any]: ...

    def identity_table(self) -> pd.DataFrame: ...

    def run_case(
        self, index: int, overrides: Mapping[str, Any] | None = None
    ) -> dict[str, Any]: ...


_PATH_FALLBACK_NOTE: Final = (
    "recompute: path_length_cm is the 8.1 entry_path_length_cm (START -> entry), not the whole "
    "trial's path: this analysis does not report trial_path_length_cm, and the lab's distance may "
    "cover more."
)


class Recomputer:
    """Re-runs the analysis (never detection) of existing results with ``BarnesParams`` overrides.

    Each trajectory is analysed through ``AnalysisService.run_full_analysis`` exactly as the
    individual report does: arena-local pixels, the report's pixel/cm rule, the analysis
    window resolved by ``AnalysisWindowService``. Trajectories and sidecars are COPIED to a
    private temporary folder first, so the window artifact (``7_AnalysisWindow_*``) the
    resolver writes never touches the user's results.

    Args:
        cases: Result files to analyse.
        project_data: ``project_config.json`` of the project (calibration, behavioural
            config, analysis parameters, video entries); ``{}`` uses the app's defaults.
        window_mode: ``"preset_v2"`` rebuilds the window with ``barnes_maze_preset_v2`` and
            the effective entry thresholds (what calibrating them needs); ``"project"``
            keeps the window the project declares; ``"none"`` analyses the whole recording.
        k_frames: START persistence of the rebuilt window (the preset's default).
        table_diameter_cm: Overrides the pixel/cm fallback (table diameter).
        trial_type: Default trial type; ``probe_regex`` marks probe videos by their path.
        match: The matching rules; here only the ones that decide the app rows' identity
            (``name_pattern``, ``app_defaults``, ``trial_from_order``).
        base_overrides: ``BarnesParams`` values every case starts from (the lab's trial ceiling
            as ``max_trial_s``): part of the "current" values, so never in a suggested block.
    """

    def __init__(
        self,
        cases: Sequence[CaseFiles],
        *,
        project_data: Mapping[str, Any] | None = None,
        window_mode: str = "preset_v2",
        k_frames: int = 5,
        table_diameter_cm: float | None = None,
        trial_type: str = "training",
        probe_regex: str | None = None,
        settings_obj: Any = None,
        match: MatchSpec | None = None,
        base_overrides: Mapping[str, Any] | None = None,
    ) -> None:
        if window_mode not in ("preset_v2", "project", "none"):
            raise ValidationInputError(f"unknown window mode '{window_mode}'")
        from zebtrack.analysis.analysis_service import AnalysisService
        from zebtrack.core.services.experiment_profile import resolve_experiment_profile
        from zebtrack.settings import load_settings

        self._cases = list(cases)
        self._project: dict[str, Any] = dict(project_data or {})
        self._window_mode = window_mode
        self._k_frames = k_frames
        self._table_diameter_cm = table_diameter_cm
        self._trial_type = trial_type
        self._probe_re = re.compile(probe_regex, re.IGNORECASE) if probe_regex else None
        self._settings = settings_obj if settings_obj is not None else load_settings()
        self._service = AnalysisService(settings_obj=self._settings)
        self._analysis: dict[str, Any] = self._service.collect_analysis_parameters(self._project)
        profile = resolve_experiment_profile(project_data=self._project)
        self._base_params: dict[str, Any] = dict(profile.protocol_params)
        self._match = match
        if base_overrides:
            check_override_keys(base_overrides)
            self._base_params.update(base_overrides)
        self._workdir = Path(tempfile.mkdtemp(prefix="barnes_validation_"))
        self._prepared: dict[int, dict[str, Any]] = {}
        self._identity: pd.DataFrame | None = None
        self._checked_overrides: set[tuple[tuple[str, Any], ...]] = set()
        self.notes: list[str] = []

    # -- lifecycle ---------------------------------------------------------------

    def close(self) -> None:
        """Delete the private copies."""
        shutil.rmtree(self._workdir, ignore_errors=True)

    def __enter__(self) -> Recomputer:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- public API --------------------------------------------------------------

    @property
    def cases(self) -> list[CaseFiles]:
        """The result files of each case, in the order every ``index`` refers to."""
        return list(self._cases)

    @property
    def base_params(self) -> dict[str, Any]:
        """The EFFECTIVE ``BarnesParams`` of the project: its own block over the defaults.

        The starting point of a calibration. Using the raw override block would leave every
        parameter the project does not set looking like "no current value".
        """
        from zebtrack.analysis.protocols.barnes.contract import parse_barnes_params

        return parse_barnes_params(self._base_params)[0].model_dump(mode="python")

    def identity_table(self) -> pd.DataFrame:
        """One identity-only app row per case (:func:`case_identities`); its notes in ``notes``."""
        if self._identity is None:
            self._identity, identity_notes = case_identities(
                self._cases, self._match, [self._project_entry(case) for case in self._cases]
            )
            self.notes.extend(identity_notes)
        return self._identity.copy()

    def add_starting_values(self, overrides: Mapping[str, Any]) -> None:
        """Make ``overrides`` part of the starting values (``calibrate --set``), validated.

        Checked like a ``recompute --set`` (an unknown name or a value ``BarnesParams`` rejects
        stops the run) and then folded into the base, so every candidate starts from them.
        """
        if not overrides:
            return
        self._check_overrides(overrides)
        self._base_params.update(overrides)

    def run_case(self, index: int, overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Analyse one case with ``overrides`` on top of the project's Barnes params."""
        case = self._cases[index]
        self._check_overrides(overrides)
        prepared = self._prepare(index)
        params = {**self._base_params, **dict(overrides or {})}
        effective = self._effective_params(params)
        analysis = self._analysis
        behavioral = dict(analysis.get("behavioral_config") or {})
        behavioral.update(
            {"protocol": "barnes", "animal_model": "rodent", "protocol_params": {"barnes": params}}
        )
        window = self._window(prepared, effective)
        inputs = {"barnes": {"trial_type": self._trial_type_of(case)}}
        report, *_rest = self._service.run_full_analysis(
            trajectory_df=prepared["df"],
            pixelcm_x=prepared["px"],
            pixelcm_y=prepared["py"],
            video_height_px=int(prepared["height"]),
            arena_polygon_px=prepared["arena"],
            rois=prepared["rois"],
            fps=prepared["fps"],
            freezing_vel_threshold=analysis.get("freezing_vel_threshold", 1.0),
            freezing_min_duration=analysis.get("freezing_min_duration", 1.0),
            smoothing_window_length=analysis.get("smoothing_window_length"),
            smoothing_polyorder=analysis.get("smoothing_polyorder"),
            behavioral_config=behavioral,
            window=window,
            protocol_inputs=inputs,
        )
        start = None if window is None or window.start is None else window.start.t_s
        metrics = report["protocol_metrics"]
        if (
            metrics.get("status") == "ok"
            and "trial_path_length_cm" not in metrics
            and metrics.get("entry_path_length_cm") is not None
            and _PATH_FALLBACK_NOTE not in self.notes
        ):
            self.notes.append(_PATH_FALLBACK_NOTE)
        row = metrics_row(metrics, window_start_s=start)
        row.update(group=case.group, day=case.day, subject=case.subject, experiment_id=case.base)
        return row

    def run_all(
        self, overrides: Mapping[str, Any] | None = None, indexes: Iterable[int] | None = None
    ) -> pd.DataFrame:
        """Analyse several cases; rows keep the cases' positions as their index."""
        selected = list(range(len(self._cases)) if indexes is None else indexes)
        rows = {i: self.run_case(i, overrides) for i in selected}
        frame = pd.DataFrame.from_dict(rows, orient="index", columns=list(APP_COLUMNS))
        identity = self.identity_table()
        for column in IDENTITY_APP_COLUMNS:
            frame[column] = identity.loc[frame.index, column]
        return coerce_app_frame(frame.reset_index(drop=True)).set_axis(frame.index)

    def pixel_per_cm(self, index: int) -> tuple[float, float]:
        """The horizontal and vertical scale one case is analysed with."""
        prepared = self._prepare(index)
        return float(prepared["px"]), float(prepared["py"])

    def tool_series(self, index: int, heartbeat: pd.Series) -> pd.DataFrame:
        """What the tool saw, row by row, over one whole recording (no window, no protocol).

        Columns: ``frame``; ``t_s`` (``heartbeat``'s time of that frame, the annotation's clock);
        ``box_x_px``/``box_y_px`` (centre of the detected box in raw video pixels);
        ``x_cm``/``y_cm`` (the smoothed position distance and speed are computed from) and
        ``freezing`` (the row belongs to a freezing episode of the report).
        """
        prepared, analysis = self._prepare(index), self._analysis
        behavioral = {**dict(analysis.get("behavioral_config") or {}), "protocol": "generic"}
        report, analyzer, *_rest = self._service.run_full_analysis(
            trajectory_df=prepared["df"],
            pixelcm_x=prepared["px"],
            pixelcm_y=prepared["py"],
            video_height_px=int(prepared["height"]),
            arena_polygon_px=prepared["arena"],
            rois=[],
            fps=prepared["fps"],
            freezing_vel_threshold=analysis.get("freezing_vel_threshold", 1.0),
            freezing_min_duration=analysis.get("freezing_min_duration", 1.0),
            smoothing_window_length=analysis.get("smoothing_window_length"),
            smoothing_polyorder=analysis.get("smoothing_polyorder"),
            behavioral_config=behavioral,
        )
        rows = analyzer.trajectory_data
        freezing = np.zeros(len(rows), dtype=bool)
        for episode in report["comportamento_geral"]["episodios_congelamento"]:
            freezing |= (rows.index >= episode["start_time"]) & (rows.index <= episode["end_time"])
        raw = pd.read_parquet(self._cases[index].trajectory).drop_duplicates("frame")
        boxes = raw.set_index("frame").loc[rows["frame"], ["x1", "y1", "x2", "y2"]]
        return pd.DataFrame(
            {
                "frame": rows["frame"].to_numpy(dtype=int),
                "t_s": heartbeat.reindex(rows["frame"]).to_numpy(dtype=float),
                "box_x_px": ((boxes["x1"] + boxes["x2"]) / 2.0).to_numpy(dtype=float),
                "box_y_px": ((boxes["y1"] + boxes["y2"]) / 2.0).to_numpy(dtype=float),
                "x_cm": rows["x_cm_smoothed"].to_numpy(dtype=float),
                "y_cm": rows["y_cm_smoothed"].to_numpy(dtype=float),
                "freezing": freezing,
            }
        )

    # -- internals ---------------------------------------------------------------

    def _check_overrides(self, overrides: Mapping[str, Any] | None) -> None:
        """Refuse an override that is not a ``BarnesParams`` field or that ``BarnesParams`` rejects.

        ``parse_barnes_params`` ignores unknown keys and silently falls back to the default for
        a bad value (it is made for stored project data); for an explicit ``--set`` either would
        turn a typo into a run that quietly used the defaults.
        """
        if not overrides:
            return
        signature = tuple(sorted((str(k), repr(v)) for k, v in overrides.items()))
        if signature in self._checked_overrides:
            return
        from zebtrack.analysis.protocols.barnes.contract import parse_barnes_params

        check_override_keys(overrides)
        _, base_warnings = parse_barnes_params(self._base_params)
        _, warnings = parse_barnes_params({**self._base_params, **dict(overrides)})
        new = [w for w in warnings if w not in base_warnings]
        if new:
            raise ValidationInputError("invalid BarnesParams override: " + " ".join(new))
        self._checked_overrides.add(signature)

    def _effective_params(self, params: Mapping[str, Any]) -> dict[str, Any]:
        from zebtrack.analysis.protocols.barnes.contract import parse_barnes_params

        parsed, warnings = parse_barnes_params(params)
        for warning in warnings:
            if warning not in self.notes:
                self.notes.append(warning)
        return parsed.model_dump(mode="python")

    def _trial_type_of(self, case: CaseFiles) -> str:
        entry = self._project_entry(case)
        declared = ((entry or {}).get("protocol_inputs") or {}).get("barnes", {}).get("trial_type")
        if declared in ("training", "probe"):
            return str(declared)
        if self._probe_re is not None and self._probe_re.search(str(case.trajectory)):
            return "probe"
        return self._trial_type

    def _project_entry(self, case: CaseFiles) -> dict[str, Any] | None:
        """The project's video entry of ``case``: same experiment id, narrowed by identity."""
        entries = [
            video
            for batch in self._project.get("batches", []) or []
            for video in batch.get("videos", []) or []
            if (video.get("experiment_id") or Path(str(video.get("path", ""))).stem) == case.base
        ]
        if len(entries) > 1:
            wanted = (case.group, case.day, case.subject)
            entries = [
                e
                for e in entries
                if tuple(
                    normalize_token((e.get("metadata") or {}).get(k))
                    for k in ("group", "day", "subject")
                )
                == wanted
            ]
        if len(entries) > 1 and case.trial is not None:
            # Two sessions of one animal on one day share every other field: the trial tells
            # them apart (``metadata["trial"]``, written by a project with trials).
            entries = [
                e
                for e in entries
                if normalize_token((e.get("metadata") or {}).get("trial")) == case.trial
            ]
        return entries[0] if len(entries) == 1 else None

    def _prepare(self, index: int) -> dict[str, Any]:
        """Load once, in the arena's local pixel space, exactly as the report does."""
        if index in self._prepared:
            return self._prepared[index]
        import math as _math

        from zebtrack.analysis.roi_builder import build_roi_from_polygon
        from zebtrack.analysis.time_base import (
            SOURCE_FALLBACK,
            SOURCE_LEDGER,
            SOURCE_NONE,
            resolve_time_base,
            retime_from_ledger,
        )
        from zebtrack.core.project.zone_manager import ZoneManager
        from zebtrack.core.recording.frame_ledger import load_anchor, load_ledger
        from zebtrack.io.object_sidecar import (
            read_object_sidecar,
            resolve_object_sidecar,
            trajectory_sidecars,
        )

        case = self._cases[index]
        folder = self._workdir / f"case_{index}"
        folder.mkdir(parents=True, exist_ok=True)
        copy = folder / case.trajectory.name
        shutil.copy2(case.trajectory, copy)
        for sidecar in trajectory_sidecars(case.trajectory):
            if not sidecar.name.startswith("7_"):
                shutil.copy2(sidecar, folder / sidecar.name)
        df = pd.read_parquet(copy)
        zones = ZoneManager.load_zones_from_parquet(
            {
                "parquet_files": {
                    "arena": str(case.arena) if case.arena else None,
                    "rois": str(case.rois) if case.rois else None,
                }
            }
        )
        if zones is None or not zones.roi_polygons:
            raise ValidationInputError(
                f"{case.base}: no zones (1_ProcessingArea/2_AreasOfInterest)"
            )
        polygon = [(float(x), float(y)) for x, y in (zones.polygon or [])]
        if not polygon:
            raise ValidationInputError(f"{case.base}: the arena polygon is missing")
        xs, ys = [p[0] for p in polygon], [p[1] for p in polygon]
        off_x, off_y = _math.floor(min(xs)), _math.floor(min(ys))
        width = max(_math.ceil(max(xs)) - off_x, 1)
        height = max(_math.ceil(max(ys)) - off_y, 1)
        rois = [
            roi
            for roi in (
                build_roi_from_polygon(
                    name, [(float(px) - off_x, float(py) - off_y) for px, py in poly]
                )
                for name, poly in zip(zones.roi_names, zones.roi_polygons, strict=False)
            )
            if roi is not None
        ]
        # Date the recording from ITS OWN clocks: the ledger (live), the 3c heartbeat, the
        # trajectory timestamps. The settings fps is not an acceptable answer for a rat video
        # recorded at 9.9 fps with a variable frame rate: `frame / 30` is off by up to 125 s.
        ledger_rows = load_ledger(folder, case.base)
        if ledger_rows:
            df = retime_from_ledger(df, ledger_rows, load_anchor(folder, case.base))
        objects = read_object_sidecar(resolve_object_sidecar(copy))
        time_base = resolve_time_base(
            df, objects_df=objects, ledger=ledger_rows or None, fallback_fps=None
        )
        if time_base.source in (SOURCE_FALLBACK, SOURCE_NONE) or not time_base.fps_video:
            raise ValidationInputError(
                f"{case.base}: the recording cannot be dated from its own timestamps "
                f"(time base '{time_base.source}'); refusing to fall back to the settings fps. "
                + " ".join(time_base.warnings)
            )
        extra = f"; {' '.join(time_base.warnings)}" if time_base.warnings else ""
        self.notes.append(
            f"{case.base}: time base from {time_base.source} "
            f"({time_base.fps_video:.2f} fps video, {time_base.fps_sampling or 0:.2f} fps "
            f"analysed){extra}"
        )
        local = self._to_local(df, off_x, off_y, width, height)
        px, py = self._pixel_cm(width, height)
        prepared = {
            "df": local,
            "path": copy,
            "rois": rois,
            "arena": [(x - off_x, y - off_y) for x, y in polygon],
            "height": height,
            "px": px,
            "py": py,
            "fps": float(time_base.fps_video),
            "time_base": time_base,
            "clock": "capture_perf" if time_base.source == SOURCE_LEDGER else None,
        }
        self._prepared[index] = prepared
        return prepared

    @staticmethod
    def _to_local(
        df: pd.DataFrame, off_x: float, off_y: float, width: float, height: float
    ) -> pd.DataFrame:
        """The arena-local space of ``ReportGenerationCoordinator._normalize_df_to_local_space``."""
        if off_x == 0 and off_y == 0:
            return df.copy()
        local = df.drop(
            columns=[c for c in ("x_cm", "y_cm", "x_center_cm", "y_center_cm") if c in df.columns]
        )
        for column in ("x_center_px", "x1", "x2"):
            if column in local.columns:
                local[column] = (local[column] - off_x).clip(lower=0, upper=width)
        for column in ("y_center_px", "y1", "y2"):
            if column in local.columns:
                local[column] = (local[column] - off_y).clip(lower=0, upper=height)
        return local

    def _pixel_cm(self, width: float, height: float) -> tuple[float, float]:
        """The report's rule (``_resolve_pixel_cm``), falling back to the table diameter."""
        calibration = self._project.get("calibration") or {}
        w_cm = (
            calibration.get("aquarium_width_cm")
            or self._table_diameter_cm
            or self._base_params.get("table_diameter_cm", 184.0)
        )
        h_cm = (
            calibration.get("aquarium_height_cm")
            or self._table_diameter_cm
            or self._base_params.get("table_diameter_cm", 184.0)
        )
        px_x = float(calibration.get("pixel_per_cm_x", 1.0))
        px_y = float(calibration.get("pixel_per_cm_y", 1.0))
        if self._table_diameter_cm is not None:
            return width / float(self._table_diameter_cm), height / float(self._table_diameter_cm)
        return (
            px_x if px_x > 1.0 else (width / float(w_cm) if w_cm and width > 0 else 1.0),
            px_y if px_y > 1.0 else (height / float(h_cm) if h_cm and height > 0 else 1.0),
        )

    def _window(self, prepared: Mapping[str, Any], effective: Mapping[str, Any]) -> Any:
        if self._window_mode == "none":
            return None
        from zebtrack.analysis.analysis_window_service import (
            AnalysisWindowService,
            project_subject_names,
            resolve_window_spec,
        )
        from zebtrack.analysis.track_significance import min_track_duration_from
        from zebtrack.core.conditions.presets import barnes_maze_preset_v2

        spec = (
            barnes_maze_preset_v2(**preset_kwargs(effective, k_frames=self._k_frames))
            if self._window_mode == "preset_v2"
            else resolve_window_spec(self._project)
        )
        if spec is None:
            return None
        return AnalysisWindowService(
            roi_rule=self._service.resolve_roi_rule(),
            min_track_duration_s=min_track_duration_from(self._settings),
        ).resolve(
            prepared["path"],
            spec,
            trajectory_df=prepared["df"],
            rois=prepared["rois"],
            subject_names=project_subject_names(self._project),
            pixelcm=(prepared["px"], prepared["py"]),
            clock=prepared["clock"],
        )


# =============================================================================
# Calibration
# =============================================================================

#: Smoothing constants of the relative loss: a metric whose reference value is 0 would make
#: any ratio explode, so ``(m + eps) / (m0 + eps)`` is used (eps in the metric's own unit).
_LOSS_EPS: Final[dict[str, float]] = {
    "mad_encounter": 0.5,
    "encounter_censoring_mismatch": 0.5,
    "mad_entry": 0.5,
    "entry_censoring_mismatch": 0.5,
    "mad_primary_errors": 0.05,
    "mad_total_errors": 0.05,
    "mad_probe_score": 0.05,
    "mad_attempts": 0.05,
    "mad_first_error": 0.5,
    "strategy_disagreement": 0.02,
    # A RATE (unmeasured trials / trials checked), not a count: one lost trial among hundreds
    # must not veto a candidate. 0.03 is about one trial of the decided 39-video calibration
    # set (1/39 = 0.026), the noise level of the term: from a start with nothing unmeasured,
    # one lost trial of 39 multiplies the term by (1/39 + 0.03) / 0.03 = 1.85, one of 200 by
    # 1.17, which a clearly better rest of the group outweighs; a rule that loses 20 % of the
    # trials multiplies it by 7.7 and loses.
    "unmeasured_trials": 0.03,
}


def _get(block: Mapping[str, Any], *path: str) -> float:
    node: Any = block
    for step in path:
        if not isinstance(node, Mapping) or step not in node:
            return _NAN
        node = node[step]
    return float(node) if isinstance(node, int | float) and node is not None else _NAN


#: Where each loss metric's statistic and its pair count (``n``) live in a summary.
_LOSS_PATHS: Final[dict[str, tuple[str, ...]]] = {
    "mad_encounter": ("latencies", "encounter", "observed"),
    "encounter_censoring_mismatch": ("latencies", "encounter", "censoring"),
    "mad_entry": ("latencies", "entry", "observed"),
    "entry_censoring_mismatch": ("latencies", "entry", "censoring"),
    "mad_primary_errors": ("latencies", "primary_errors"),
    "mad_total_errors": ("latencies", "total_errors"),
    "mad_probe_score": ("probe", "score"),
    "mad_attempts": ("probe", "attempts"),
    "mad_first_error": ("probe", "first_error_latency", "agreement"),
    "strategy_disagreement": ("strategy", "strategy", "kappa"),
}


#: The visit-driven metrics of each sheet, as ``(lab column, app column)`` of its pair table.
#: The encounter is special-cased: the lab "measured" it when the cell holds a latency OR the
#: row is flagged censored (see :func:`latency_comparison`).
_VISIT_METRIC_COLUMNS: Final[dict[str, tuple[tuple[str, str], ...]]] = {
    "latencies": (
        ("lab_encounter_latency_s", "app_encounter_latency_s"),
        ("lab_primary_errors", "app_primary_errors"),
        ("lab_total_errors", "app_total_errors"),
    ),
    "probe": (
        ("lab_first_hole_score", "app_first_hole_score"),
        ("lab_attempts", "app_attempts_to_target"),
        ("lab_first_error_latency_s", "app_first_error_latency_s"),
    ),
}


def visit_trial_counts(pair_tables: Mapping[str, pd.DataFrame]) -> dict[str, Any] | None:
    """How many DISTINCT trials the lab measured a visit-driven metric of, and in how many of
    them the app left at least one of those metrics blank; ``None`` when no sheet has any.

    A trial with no real visit blanks its first hole, score, attempts and first-error latency
    at once: counted per CELL it would weigh three or four times. A trial is its app row
    (``app_index``), so the same trial matched by the latency and the probe sheets is one.
    """
    checked: set[int] = set()
    unmeasured: set[int] = set()
    found = False
    for name, columns in _VISIT_METRIC_COLUMNS.items():
        table = pair_tables.get(name)
        if table is None or table.empty or "app_index" not in table.columns:
            continue
        rows = table["app_index"].to_numpy()
        lab_any = np.zeros(len(table), dtype=bool)
        blank_any = np.zeros(len(table), dtype=bool)
        for lab_column, app_column in columns:
            if lab_column not in table.columns:
                continue
            found = True
            lab_known = pd.to_numeric(table[lab_column], errors="coerce").notna().to_numpy()
            if lab_column == "lab_encounter_latency_s" and "lab_encounter_censored" in table:
                lab_known = lab_known | _as_flags(table["lab_encounter_censored"])
            app_values = (
                pd.to_numeric(table[app_column], errors="coerce")
                if app_column in table.columns
                else pd.Series(np.nan, index=table.index)
            )
            app_known = app_values.notna().to_numpy()
            lab_any |= lab_known
            blank_any |= lab_known & ~app_known
        checked.update(int(r) for r in rows[lab_any])
        unmeasured.update(int(r) for r in rows[blank_any])
    if not found:
        return None
    return {
        "checked": len(checked),
        "unmeasured": len(unmeasured),
        "rate": len(unmeasured) / len(checked) if checked else _NAN,
    }


def _unmeasured(summary: Mapping[str, Any]) -> tuple[int, int] | None:
    """``(unmeasured trials, trials checked)`` from :func:`visit_trial_counts`; ``None``
    without a visit-driven metric.

    A trial the lab measured and the app left blank (no real visit found, so no first hole,
    score, attempts or first-error latency) is out of every MAD. Counted here, a candidate
    can no longer score better by leaving the hard trials unmeasured.
    """
    block = summary.get("visit_trials")
    if not isinstance(block, Mapping) or "checked" not in block:
        return None
    return int(block.get("unmeasured", 0)), int(block["checked"])


def group_counts(group: str, summary: Mapping[str, Any]) -> dict[str, int]:
    """How many pairs each of :func:`group_losses`'s metrics was computed on (its ``n``).

    ``unmeasured_trials`` counts the trials it was checked against.
    """
    counts: dict[str, int] = {}
    for name in group_losses(group, summary):
        if name == "unmeasured_trials":
            unmeasured = _unmeasured(summary)
            counts[name] = 0 if unmeasured is None else unmeasured[1]
            continue
        node: Any = summary
        for step in _LOSS_PATHS[name]:
            node = node.get(step, {}) if isinstance(node, Mapping) else {}
        value = node.get("n") if isinstance(node, Mapping) else None
        counts[name] = int(value) if isinstance(value, int | float) else 0
    return counts


def group_losses(group: str, summary: Mapping[str, Any]) -> dict[str, float]:
    """The lower-is-better values a parameter group is judged on, from an evaluation summary.

    * ``visits`` and ``head_point``: MAD of encounter latency (both observed) and the number
      of pairs the two sides disagree on being censored, primary and total error MAD, and the
      probe score / attempts / first-error latency, whichever the lab sheets provide, plus
      ``unmeasured_trials``: the SHARE of the trials the lab measured in which the app left
      a visit-driven metric blank (:func:`visit_trial_counts`);
    * ``entry``: MAD of entry latency (both observed) and the number of pairs the two sides
      disagree on being censored;
    * ``strategy``: share of pairs whose automatic strategy differs from the lab's.
    """
    lat = summary.get("latencies", {})
    probe = summary.get("probe", {})
    values: dict[str, float] = {}
    if group in ("visits", HEAD_POINT_GROUP):
        values["mad_encounter"] = _get(lat, "encounter", "observed", "mad")
        cens = lat.get("encounter", {}).get("censoring", {})
        if cens.get("n"):
            # Without this term a threshold that turns the hard encounters into censored ones
            # would DROP them from the observed MAD and score better for losing them.
            values["encounter_censoring_mismatch"] = float(
                cens.get("lab_only_censored", 0) + cens.get("app_only_censored", 0)
            )
        values["mad_primary_errors"] = _get(lat, "primary_errors", "mad")
        values["mad_total_errors"] = _get(lat, "total_errors", "mad")
        values["mad_probe_score"] = _get(probe, "score", "mad")
        values["mad_attempts"] = _get(probe, "attempts", "mad")
        values["mad_first_error"] = _get(probe, "first_error_latency", "agreement", "mad")
        unmeasured = _unmeasured(summary)
        if unmeasured is not None and unmeasured[1]:
            # The twin of the censoring term: a stricter rule that finds no real visit in a
            # trial blanks its first hole, score and attempts, and the MAD would shrink. A
            # rate, so the term scales with the data set (eps in _LOSS_EPS).
            values["unmeasured_trials"] = unmeasured[0] / unmeasured[1]
    elif group == "entry":
        values["mad_entry"] = _get(lat, "entry", "observed", "mad")
        cens = lat.get("entry", {}).get("censoring", {})
        if cens.get("n"):
            values["entry_censoring_mismatch"] = float(
                cens.get("lab_only_censored", 0) + cens.get("app_only_censored", 0)
            )
    elif group == "strategy":
        kappa = summary.get("strategy", {}).get("strategy", {}).get("kappa", {})
        agreement = kappa.get("observed_agreement")
        if isinstance(agreement, int | float) and math.isfinite(agreement):
            values["strategy_disagreement"] = 1.0 - float(agreement)
    return {k: v for k, v in values.items() if math.isfinite(v)}


def relative_loss(values: Mapping[str, float], reference: Mapping[str, float]) -> float:
    """Mean of ``(m + eps) / (m_ref + eps)`` over the reference's metrics; < 1 beats it.

    Scale-free on purpose: latency seconds, error counts and a disagreement rate cannot be
    summed, but "how much worse or better than where we started" can be averaged.

    A candidate that leaves any of the reference's metrics UNDEFINED (no pair left to compare,
    for instance because every latency became censored) is rejected with ``inf``: dropping
    the term would reward the candidate for the numbers it can no longer produce.
    """
    if not reference or any(name not in values for name in reference):
        return math.inf
    ratios = [
        (values[name] + _LOSS_EPS[name]) / (reference[name] + _LOSS_EPS[name]) for name in reference
    ]
    return float(np.mean(ratios))


def split_cases(
    identities: pd.DataFrame, indexes: Sequence[int], *, fraction: float, seed: int
) -> tuple[list[int], list[int]]:
    """Seeded calibration / held-out split BY ANIMAL, stratified by group.

    The unit is the animal (group + subject), never the video: a rat has several trials and
    days, and one rat on both sides would let the thresholds be tuned to it and then
    "confirmed" on it. Within each group the animals are shuffled with the seed and cut at
    ``round(fraction x animals)`` (at least one animal on each side when the group has two or
    more); groups with a single animal are pooled, shuffled and cut the same way so the overall
    ratio holds. Every video of an animal goes where the animal goes. A video with no subject
    value counts as an animal of its own.
    """
    if not 0.0 < fraction < 1.0:
        raise ValidationInputError("--calibration-fraction must be between 0 and 1")
    rng = np.random.default_rng(seed)
    animals = _animals_of(identities, indexes)
    by_group: dict[str, list[tuple[str, str]]] = {}
    for key in animals:
        by_group.setdefault(key[0], []).append(key)
    calibration: list[int] = []
    held_out: list[int] = []

    def assign(keys: list[tuple[str, str]], cut_at: int) -> None:
        for position in rng.permutation(len(keys)).tolist():
            target = calibration if cut_at > 0 else held_out
            target.extend(animals[keys[position]])
            cut_at -= 1

    singles: list[tuple[str, str]] = []
    for keys in by_group.values():
        if len(keys) == 1:
            singles.extend(keys)
            continue
        assign(keys, min(max(round(fraction * len(keys)), 1), len(keys) - 1))
    if singles:
        assign(singles, round(fraction * len(singles)))
    return sorted(calibration), sorted(held_out)


SPLIT_SETS: Final = ("calibration", "test", "validation")
SPLIT_FILE_VERSION: Final = 1


@dataclass(frozen=True)
class SplitSpec:
    """How :func:`calibrate` divides the animals into calibration / test / validation.

    ``test_subjects`` and ``validation_subjects`` are COUNTS of animals; everything else is
    calibration. ``seed`` makes it reproducible. ``from_file`` is a ``split.json`` an earlier run
    wrote: the animals it names are used as they are (seed and counts ignored), so a later stage
    works on exactly the same animals.
    """

    test_subjects: int = 1
    validation_subjects: int = 1
    seed: int = 1
    from_file: Mapping[str, Any] | None = None


@dataclass
class AnimalSplit:
    """The three sets (video indexes) and the animals (group, subject) each one holds."""

    calibration: list[int]
    test: list[int]
    validation: list[int]
    animals: dict[str, list[tuple[str, str]]]
    seed: int | None
    source: str

    def to_json(self) -> dict[str, Any]:
        """The ``split.json`` payload: identities by animal, never by video index."""
        return {
            "version": SPLIT_FILE_VERSION,
            "unit": "subject",
            "source": self.source,
            "seed": self.seed,
            "sets": {
                name: [{"group": g, "subject": subj} for g, subj in self.animals[name]]
                for name in SPLIT_SETS
            },
            "videos": {name: len(getattr(self, name)) for name in SPLIT_SETS},
        }


def _unnamed_animal(row: Mapping[str, Any], index: int) -> str:
    """The subject of a video that has none: the video itself, named by its file, never by index.

    The index of a row changes with the order the videos are listed in, so a split file written
    with it could not be applied to a later run; the file stem (else the experiment id) does not.
    """
    # no leading underscore: normalize_token strips it, and a file's subject is normalised on read
    stem = normalize_token(_video_stem(row)) or str(index)
    return f"unnamed_video_{stem}"


def _animal_key(row: Mapping[str, Any], index: int) -> tuple[str, str]:
    """(group, subject) of a video, as a split and a split file both spell it."""
    group = normalize_token(row.get("group")) or ""
    subject = normalize_token(row.get("subject")) or _unnamed_animal(row, index)
    return group, subject


def _animals_of(
    identities: pd.DataFrame, indexes: Sequence[int]
) -> dict[tuple[str, str], list[int]]:
    """Video indexes grouped by animal (group, subject); a video without a subject is its own."""
    animals: dict[tuple[str, str], list[int]] = {}
    for index in sorted(indexes):
        animals.setdefault(_animal_key(identities.loc[index], index), []).append(index)
    return animals


def split_by_subject(
    identities: pd.DataFrame, indexes: Sequence[int], spec: SplitSpec
) -> AnimalSplit:
    """Seeded calibration / test / validation split BY ANIMAL (group + subject).

    The unit is the animal, never the video or the trial: the three trials of one rat go where
    the rat goes, so a threshold tuned on a rat is never "confirmed" on it. The animals are put
    in a fixed order (sorted by group, subject), shuffled with ``seed`` and cut: the first
    ``validation_subjects`` are the validation set, the next ``test_subjects`` the test set, the
    rest calibration. The same seed and the same animals give the same sets on any machine.

    Raises:
        ValidationInputError: negative counts, or not enough animals to leave one in calibration.
    """
    if spec.from_file is not None:
        return _split_from_file(identities, indexes, spec.from_file)
    if spec.test_subjects < 0 or spec.validation_subjects < 0:
        raise ValidationInputError("--test-subjects and --validation-subjects cannot be negative")
    animals = _animals_of(identities, indexes)
    keys = sorted(animals)
    held = spec.test_subjects + spec.validation_subjects
    if held >= len(keys):
        raise ValidationInputError(
            f"{len(keys)} animal(s) matched the lab sheets: {spec.test_subjects} test + "
            f"{spec.validation_subjects} validation would leave none to calibrate on"
        )
    order = np.random.default_rng(spec.seed).permutation(len(keys)).tolist()
    shuffled = [keys[i] for i in order]
    cut_validation = spec.validation_subjects
    cut_test = cut_validation + spec.test_subjects
    chosen = {
        "validation": shuffled[:cut_validation],
        "test": shuffled[cut_validation:cut_test],
        "calibration": shuffled[cut_test:],
    }
    return AnimalSplit(
        calibration=sorted(i for k in chosen["calibration"] for i in animals[k]),
        test=sorted(i for k in chosen["test"] for i in animals[k]),
        validation=sorted(i for k in chosen["validation"] for i in animals[k]),
        animals={name: sorted(members) for name, members in chosen.items()},
        seed=spec.seed,
        source="seed",
    )


def _split_from_file(
    identities: pd.DataFrame, indexes: Sequence[int], data: Mapping[str, Any]
) -> AnimalSplit:
    """The split a previous run wrote (``split.json``) applied to these animals."""
    if data.get("version") != SPLIT_FILE_VERSION or data.get("unit") != "subject":
        raise ValidationInputError(
            f"the split file must be version {SPLIT_FILE_VERSION} with unit 'subject'"
        )
    sets = data.get("sets")
    if not isinstance(sets, Mapping) or set(sets) != set(SPLIT_SETS):
        raise ValidationInputError(f"the split file needs the sets {list(SPLIT_SETS)}")
    owner: dict[tuple[str, str], str] = {}
    for name in SPLIT_SETS:
        for item in sets[name]:
            key = _animal_key(item, -1)
            if key in owner:
                # never which one: it may be a validation animal
                raise ValidationInputError(
                    "an animal is in two sets of the split file (or twice in one)"
                )
            owner[key] = name
    animals = _animals_of(identities, indexes)
    unknown = [key for key in animals if key not in owner]
    # never which ones: a validation animal whose folders are missing would be named
    if unknown:
        raise ValidationInputError(
            f"{len(unknown)} matched animal(s) are not in the split file: "
            "it was written for another set of animals"
        )
    by_set: dict[str, list[tuple[str, str]]] = {name: [] for name in SPLIT_SETS}
    for key in sorted(animals):
        by_set[owner[key]].append(key)
    seed = data.get("seed")
    return AnimalSplit(
        calibration=sorted(i for k in by_set["calibration"] for i in animals[k]),
        test=sorted(i for k in by_set["test"] for i in animals[k]),
        validation=sorted(i for k in by_set["validation"] for i in animals[k]),
        animals=by_set,
        seed=int(seed) if isinstance(seed, int) else None,
        source="file",
    )


def grid_candidates(grid: Mapping[str, Sequence[Any]], keys: Sequence[str]) -> list[dict[str, Any]]:
    """Cartesian product of the grid values of ``keys`` (a key absent from the grid is fixed)."""
    axes = [list(grid[key]) for key in keys if grid.get(key)]
    names = [key for key in keys if grid.get(key)]
    return [dict(zip(names, combo, strict=True)) for combo in product(*axes)] if names else [{}]


def group_candidates(
    group: str, grid: Mapping[str, Sequence[Any]], keys: Sequence[str]
) -> list[dict[str, Any]]:
    """The candidates of one group: :func:`grid_candidates`, then the visit-rule pruning.

    In :data:`HEAD_POINT_GROUP` the parameters other than the rule and the slowdown filter
    (:data:`_RULE_SHARED_KEYS`) only mean something to ``head_point``: a candidate with any
    other rule keeps them at their current values, so it is one candidate per filter value
    (``{"visit_rule": rule, "visit_max_speed_cm_s": v}``), not one per meaningless
    combination. Order is kept; duplicates go.
    """
    candidates = grid_candidates(grid, keys)
    if group != HEAD_POINT_GROUP:
        return candidates
    pruned: list[dict[str, Any]] = []
    for candidate in candidates:
        rule = candidate.get("visit_rule")
        if rule is not None and rule != _HEAD_POINT_RULE:
            candidate = {
                "visit_rule": rule,
                **{k: candidate[k] for k in _RULE_SHARED_KEYS if k in candidate},
            }
        if candidate not in pruned:
            pruned.append(candidate)
    return pruned


def _differs(current: Any, candidate: Any) -> bool:
    """Whether ``candidate`` is a different value from ``current`` (floats compared by value)."""
    if isinstance(current, float) or isinstance(candidate, float):
        try:
            return not math.isclose(float(current), float(candidate), rel_tol=1e-9)
        except (TypeError, ValueError):
            return True
    return bool(current != candidate)


def _distance_to_defaults(candidate: Mapping[str, Any], defaults: Mapping[str, Any]) -> float:
    """Tie-break: how far a candidate is from the current values (relative, summed).

    A value that is not a number (a visit rule, a filter switched on from ``None``) counts 1
    when it differs, so a tie never moves the rule or switches a filter on without evidence.
    """
    total = 0.0
    for key, value in candidate.items():
        base = defaults.get(key)
        if (
            isinstance(base, int | float)
            and isinstance(value, int | float)
            and not isinstance(base, bool)
            and not isinstance(value, bool)
        ):
            total += abs(float(value) - float(base)) / (abs(float(base)) or 1.0)
        elif value != base:
            total += 1.0
    return total


@dataclass
class CalibrationOutcome:
    """What a calibration found."""

    chosen: dict[str, Any]
    suggested_block: dict[str, Any]
    groups: dict[str, dict[str, Any]]
    calibration_cases: list[int]
    held_out_cases: list[int]
    default_params: dict[str, Any]
    held_out_default: dict[str, Any]
    held_out_calibrated: dict[str, Any]
    calibration_default: dict[str, Any]
    calibration_calibrated: dict[str, Any]
    held_out_verdict: dict[str, Any]
    #: The validation set stays untouched (never analysed, nothing computed) until the run is
    #: asked to reveal it; the three dicts below are empty until then.
    validation_cases: list[int] = field(default_factory=list)
    validation_revealed: bool = False
    validation_default: dict[str, Any] = field(default_factory=dict)
    validation_calibrated: dict[str, Any] = field(default_factory=dict)
    validation_verdict: dict[str, Any] = field(default_factory=dict)
    #: ``split.json``: the animals of each set, so a later stage reuses exactly the same ones.
    split: dict[str, Any] = field(default_factory=dict)
    #: ``--cv loso`` (TASK-089 S8): per-fold choices and the pooled held-out score. Empty
    #: without it.
    cv: dict[str, Any] = field(default_factory=dict)


CV_MODES: Final = ("none", "loso")


def loso_folds(
    identities: pd.DataFrame, calibration_cases: Sequence[int]
) -> list[tuple[tuple[str, str], list[int], list[int]]]:
    """Leave-one-subject-out folds of the calibration set: ``(animal, held, train)`` each.

    The unit is the animal (group + subject), as in every split of this tool: all trials of the
    held-out animal leave together, so a fold never trains on one trial of a rat and scores
    another. Every calibration animal is held out exactly once.

    Raises:
        ValidationInputError: fewer than two calibration animals (nothing left to train on).
    """
    animals = _animals_of(identities, calibration_cases)
    if len(animals) < 2:
        raise ValidationInputError(
            f"--cv loso needs at least 2 calibration animals, got {len(animals)}"
        )
    folds = []
    for key in sorted(animals):
        held = sorted(animals[key])
        train = sorted(i for i in calibration_cases if i not in set(held))
        folds.append((key, held, train))
    return folds


#: :func:`_choice_counts`'s label for a fold whose group was skipped (defaults kept).
SKIPPED_CHOICE: Final = "skipped (defaults)"


def _choice_counts(folds: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """How many folds chose each value of each parameter (the stability of the choice).

    A fold whose group was skipped (its training animals had no pair for it) kept the
    defaults for that group's parameters: counted as :data:`SKIPPED_CHOICE`, never hidden.
    """
    counts: dict[str, dict[str, int]] = {}
    for fold in folds:
        labels = {key: json.dumps(jsonable(value)) for key, value in fold["chosen"].items()}
        for key in fold.get("skipped_params", ()):
            labels.setdefault(key, SKIPPED_CHOICE)
        for key, label in labels.items():
            counts.setdefault(key, {})
            counts[key][label] = counts[key].get(label, 0) + 1
    return {key: dict(sorted(values.items())) for key, values in sorted(counts.items())}


def _search_groups(
    cases: Sequence[int],
    *,
    groups: Sequence[str],
    grid: Mapping[str, Sequence[Any]],
    max_candidates: int,
    defaults: Mapping[str, Any],
    summarise: Any,
    log: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The group-by-group search on ``cases`` only: (chosen values, per-group outcome).

    Each group of :data:`PARAM_GROUPS` (in ``groups`` order) is searched over its own
    candidates (:func:`group_candidates`) with the earlier groups fixed at their chosen values;
    ``summarise(params, cases)`` evaluates one parameter set. Only ``cases`` is ever analysed.
    """
    current: dict[str, Any] = {}
    outcome_groups: dict[str, dict[str, Any]] = {}
    for group in groups:
        keys = PARAM_GROUPS[group]
        candidates = group_candidates(group, grid, keys)
        if len(candidates) > max_candidates:
            raise ValidationInputError(
                f"group '{group}' has {len(candidates)} candidates (> {max_candidates}); "
                "shrink the grid or raise --max-candidates"
            )
        start_summary = summarise({**defaults, **current}, cases)
        reference = group_losses(group, start_summary)
        if not reference:
            outcome_groups[group] = {
                "status": "skipped",
                "reason": "the lab sheets have no data this group is judged on",
            }
            continue
        scored: list[tuple[float, float, dict[str, Any], dict[str, float]]] = []
        for number, candidate in enumerate(candidates, start=1):
            summary = summarise({**defaults, **current, **candidate}, cases)
            values = group_losses(group, summary)
            loss = relative_loss(values, reference)
            scored.append(
                (
                    loss,
                    _distance_to_defaults(candidate, {**defaults, **current}),
                    candidate,
                    values,
                )
            )
            if log:
                logger.info(
                    "barnes_validation.calibrate.candidate",
                    group=group,
                    n=number,
                    of=len(candidates),
                    loss=round(loss, 4),
                )
        scored.sort(key=lambda item: (item[0], item[1]))
        best_loss, _distance, best, best_values = scored[0]
        if not math.isfinite(best_loss):
            outcome_groups[group] = {
                "status": "skipped",
                "reason": "every candidate left a metric undefined; the current values are kept",
            }
            continue
        current.update(best)
        outcome_groups[group] = {
            "status": "searched",
            "candidates": len(candidates),
            "reference_metrics": reference,
            "chosen": best,
            "chosen_metrics": best_values,
            "chosen_relative_loss": best_loss,
            "top": [
                {"params": cand, "relative_loss": loss, "metrics": vals}
                for loss, _d, cand, vals in scored[:5]
            ],
        }
    return current, outcome_groups


def _cross_validate(
    folds_of: Sequence[tuple[tuple[str, str], list[int], list[int]]],
    calibration_cases: Sequence[int],
    *,
    search: Any,
    summarise_rows: Any,
    defaults: Mapping[str, Any],
    pooled_default: Mapping[str, Any],
    groups: Sequence[str],
    group_keys: Mapping[str, Sequence[str]],
) -> dict[str, Any]:
    """``--cv loso``: search on every fold's training animals, pool the held-out rows.

    ``folds_of`` is :func:`loso_folds`'s output, checked before the main search.
    ``search(cases, log=...)`` returns ``(chosen, per_group)`` and sees ONLY ``cases`` (the
    fold's training videos); ``summarise_rows(params_of, indexes)`` evaluates each video with
    its own parameters. A held-out animal's videos are analysed only with the values chosen
    without them. A group a fold could not search (no pair for it among its training animals)
    leaves the held-out animal at the defaults of ``group_keys[group]``: listed per fold, with
    the reason, and counted in the choice counts.
    """
    folds = []
    params_of: dict[int, dict[str, Any]] = {}
    for animal, held, train in folds_of:
        fold_current, fold_groups = search(train, log=False)
        for i in held:
            params_of[i] = {**defaults, **fold_current}
        skipped = {
            g: info["reason"] for g, info in fold_groups.items() if info["status"] == "skipped"
        }
        folds.append(
            {
                "held_out": {"group": animal[0], "subject": animal[1]},
                "held_out_videos": held,
                "train_videos": train,
                "chosen": fold_current,
                "searched": [g for g, i in fold_groups.items() if i["status"] == "searched"],
                "skipped": skipped,
                "skipped_params": [k for g in skipped for k in group_keys.get(g, ())],
            }
        )
        logger.info(
            "barnes_validation.calibrate.cv_fold",
            held_out=list(animal),
            videos=len(held),
            chosen=fold_current,
        )
    pooled = summarise_rows(params_of, calibration_cases)
    return {
        "mode": "loso",
        "folds": folds,
        "choice_counts": _choice_counts(folds),
        "pooled_default": dict(pooled_default),
        "pooled_cv": pooled,
        "verdict": _held_out_verdict(pooled_default, pooled, groups=groups),
    }


def calibrate(
    recomputer: CaseRunner,
    lab_tables: Mapping[str, pd.DataFrame],
    match_spec: MatchSpec,
    *,
    grid: Mapping[str, Sequence[Any]],
    seed: int = 1,
    calibration_fraction: float = 0.6,
    max_candidates: int = 500,
    groups: Sequence[str] = tuple(PARAM_GROUPS),
    split_spec: SplitSpec | None = None,
    reveal_validation: bool = False,
    cv: str = "none",
    starting_overrides: Mapping[str, Any] | None = None,
) -> CalibrationOutcome:
    """Grid-search the Barnes thresholds on a calibration subset; judge them on the rest.

    The groups of :data:`PARAM_GROUPS` are optimised in order, each over the Cartesian product
    of its own grid with the earlier groups fixed at their chosen values; the loss of a
    candidate is :func:`relative_loss` against the group's starting point. The best candidate
    wins; ties go to the one closest to the current values ("do not move without evidence").
    A group whose lab data is absent is skipped. Nothing is written to the project.

    Without ``split_spec`` the animals are split in two by ``calibration_fraction`` (the held-out
    set is then what the report calls held out). With one they are split in three BY ANIMAL
    (:func:`split_by_subject`): calibration, test (the held-out evaluation) and validation.
    The validation videos are never analysed - not while searching, not for the report - unless
    ``reveal_validation`` is set; that is how the set stays untouched until the end.

    ``cv="loso"`` adds a leave-one-animal-out cross-validation INSIDE the calibration set
    (:func:`loso_folds`): each calibration animal is held out once, the whole search runs on
    the others, and the values it chooses are scored on the held-out animal only. The held-out
    rows of every fold are pooled into one evaluation against the defaults on the same videos:
    an estimate of how the SEARCH (not one choice) generalises, on more animals than the test
    set has. The test and validation sets are not touched by it. Runs are cached per (video,
    parameters), so folds that walk the same candidates cost little more than one search.

    ``starting_overrides`` are the ``--set`` values the runner already starts from: they are
    not the project's, so the suggested block lists them (with the final value) even when the
    search keeps them.
    """
    unknown = sorted(k for k in grid if k not in {p for g in PARAM_GROUPS.values() for p in g})
    if unknown:
        raise ValidationInputError(f"the grid has parameters that cannot be calibrated: {unknown}")
    if cv not in CV_MODES:
        raise ValidationInputError(f"unknown --cv mode '{cv}'; use one of {list(CV_MODES)}")
    identities = recomputer.identity_table()
    matches = match_all(lab_tables, identities, match_spec)
    matched = sorted({ai for m in matches.values() for _li, ai in m.pairs})
    if len(matched) < 4:
        raise ValidationInputError(
            f"only {len(matched)} video(s) match the lab sheets; calibration needs at least 4"
        )
    if split_spec is None:
        calibration_cases, held_out_cases = split_cases(
            identities, matched, fraction=calibration_fraction, seed=seed
        )
        validation_cases: list[int] = []
        animals = _animals_of(identities, matched)
        split_info: dict[str, Any] = AnimalSplit(
            calibration=calibration_cases,
            test=held_out_cases,
            validation=[],
            animals={
                "calibration": sorted(
                    k for k, v in animals.items() if set(v) <= set(calibration_cases)
                ),
                "test": sorted(k for k, v in animals.items() if set(v) <= set(held_out_cases)),
                "validation": [],
            },
            seed=seed,
            source="seed",
        ).to_json()
    else:
        animal_split = split_by_subject(identities, matched, split_spec)
        calibration_cases = animal_split.calibration
        held_out_cases = animal_split.test
        validation_cases = animal_split.validation
        split_info = animal_split.to_json()
    logger.info(
        "barnes_validation.calibrate.split",
        calibration=len(calibration_cases),
        held_out=len(held_out_cases),
        validation=len(validation_cases),
        seed=seed,
    )

    if not held_out_cases:
        logger.warning("barnes_validation.calibrate.no_held_out", animals=len(matched))
    # Checked BEFORE the main search: a run with one calibration animal must not search for
    # nothing and fail at the end.
    cv_folds = loso_folds(identities, calibration_cases) if cv == "loso" else []
    cache: dict[tuple[int, tuple[tuple[str, Any], ...]], dict[str, Any]] = {}

    def frame_for(params: Mapping[str, Any], indexes: Sequence[int]) -> pd.DataFrame:
        key_params = tuple(sorted(params.items()))
        rows = {}
        for i in indexes:
            if (i, key_params) not in cache:
                cache[(i, key_params)] = recomputer.run_case(i, params)
            rows[i] = cache[(i, key_params)]
        frame = pd.DataFrame.from_dict(rows, orient="index", columns=list(APP_COLUMNS))
        return coerce_app_frame(frame.reset_index(drop=True)).set_axis(frame.index)

    def summarise_rows(
        params_of: Mapping[int, Mapping[str, Any]], indexes: Sequence[int]
    ) -> dict[str, Any]:
        """Evaluate ``indexes``, each video analysed with ITS OWN parameters (``params_of``)."""
        app = identities.copy()
        for column in APP_COLUMNS:
            if column not in IDENTITY_APP_COLUMNS:
                app[column] = app[column].astype(object)
        by_params: dict[tuple[tuple[str, Any], ...], list[int]] = {}
        for i in indexes:
            by_params.setdefault(tuple(sorted(params_of[i].items())), []).append(i)
        for key, members in by_params.items():
            computed = frame_for(dict(key), members)
            for column in APP_COLUMNS:
                if column in IDENTITY_APP_COLUMNS:
                    continue  # who the video is does not depend on the parameters
                app.loc[computed.index, column] = computed[column].astype(object)
        app = coerce_app_frame(app)
        return evaluate(lab_tables, app, matches, only_app_rows=indexes).summary

    def summarise(params: Mapping[str, Any], indexes: Sequence[int]) -> dict[str, Any]:
        return summarise_rows(dict.fromkeys(indexes, params), indexes)

    defaults = recomputer.base_params

    def search(cases: Sequence[int], *, log: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
        return _search_groups(
            cases,
            groups=groups,
            grid=grid,
            max_candidates=max_candidates,
            defaults=defaults,
            summarise=summarise,
            log=log,
        )

    current, outcome_groups = search(calibration_cases)

    changed = {k: v for k, v in current.items() if _differs(defaults.get(k), v)}
    # --set values are not the project's: the block must carry them. They are part of the
    # runner's starting values, so a search that moves one away lists it in ``changed``, which
    # wins here: the block always holds the final value.
    suggested = {**dict(starting_overrides or {}), **changed}
    held_default = summarise(defaults, held_out_cases) if held_out_cases else {}
    held_chosen = summarise({**defaults, **current}, held_out_cases) if held_out_cases else {}
    cal_default = summarise(defaults, calibration_cases)
    cal_chosen = summarise({**defaults, **current}, calibration_cases)
    searched = [g for g, info in outcome_groups.items() if info["status"] == "searched"]
    verdict = _held_out_verdict(held_default, held_chosen, groups=searched)
    revealed = bool(reveal_validation and validation_cases)
    validation_default = summarise(defaults, validation_cases) if revealed else {}
    validation_chosen = summarise({**defaults, **current}, validation_cases) if revealed else {}
    cv_info = (
        _cross_validate(
            cv_folds,
            calibration_cases,
            search=search,
            summarise_rows=summarise_rows,
            defaults=defaults,
            pooled_default=cal_default,
            groups=searched,
            group_keys={g: [k for k in PARAM_GROUPS[g] if grid.get(k)] for g in groups},
        )
        if cv == "loso"
        else {}
    )
    return CalibrationOutcome(
        chosen=dict(current),
        suggested_block={"protocol_params": {"barnes": suggested}},
        groups=outcome_groups,
        calibration_cases=calibration_cases,
        held_out_cases=held_out_cases,
        default_params=dict(defaults),
        held_out_default=held_default,
        held_out_calibrated=held_chosen,
        calibration_default=cal_default,
        calibration_calibrated=cal_chosen,
        held_out_verdict=verdict,
        validation_cases=validation_cases,
        validation_revealed=revealed,
        validation_default=validation_default,
        validation_calibrated=validation_chosen,
        validation_verdict=(
            _held_out_verdict(validation_default, validation_chosen, groups=searched)
            if revealed
            else {}
        ),
        split=split_info,
        cv=cv_info,
    )


def _held_out_verdict(
    default: Mapping[str, Any], chosen: Mapping[str, Any], *, groups: Sequence[str]
) -> dict[str, Any]:
    """Whether the calibrated values beat the defaults on cases they were NOT fitted on.

    ``improves`` is ``None`` (and ``evaluated`` ``False``) when the held-out set could not
    judge the group at all (no held-out video, or no pair left to compare): "nothing was
    evaluated" must never read as "keep the defaults".
    """
    verdict: dict[str, Any] = {}
    for group in groups:
        ref = group_losses(group, default)
        new = group_losses(group, chosen)
        evaluated = bool(ref) and all(name in new for name in ref)
        loss = relative_loss(new, ref) if evaluated else math.nan
        verdict[group] = {
            "default_metrics": ref,
            "calibrated_metrics": new,
            "default_n": group_counts(group, default),
            "calibrated_n": group_counts(group, chosen),
            "relative_loss": loss,
            "evaluated": evaluated,
            "improves": (bool(math.isfinite(loss) and loss < 1.0) if evaluated else None),
        }
    return verdict


# =============================================================================
# Output
# =============================================================================


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int | np.integer):
        return str(int(value))
    if isinstance(value, float | np.floating):
        number = float(value)
        return "-" if not math.isfinite(number) else f"{number:.{digits}f}"
    return str(value)


def md_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    """A GitHub-flavoured markdown table."""
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines.extend("| " + " | ".join(_fmt(c) for c in row) + " |" for row in rows)
    return "\n".join(lines)


def _render_agreement(title: str, block: Mapping[str, Any]) -> list[str]:
    lines = [f"#### {title}"]
    counts = block.get("counts", {})
    lines.append(
        f"Pairs {counts.get('pairs', 0)}; compared {counts.get('compared', 0)} "
        f"(lab blank {counts.get('lab_missing', 0)}, app blank {counts.get('app_missing', 0)}); "
        f"**observed on both sides: {counts.get('both_observed', 0)}**."
    )
    for label, key in (
        ("Both observed (the figure to quote)", "observed"),
        (
            "Ceiling-imputed — censored pairs kept at the ceiling, NOT observations",
            "ceiling_imputed",
        ),
    ):
        part = block.get(key, {})
        ba, icc = part.get("bland_altman", {}), part.get("icc_2_1", {})
        lines.append(f"\n*{label}*\n")
        lines.append(
            md_table(
                [
                    "n",
                    "bias (app-lab) s",
                    "95 % limits s",
                    "MAD s",
                    "ICC(2,1) [95 % CI]",
                    "Spearman rho",
                ],
                [
                    [
                        part.get("n"),
                        ba.get("bias"),
                        f"{_fmt(ba.get('loa_lower'), 2)} … {_fmt(ba.get('loa_upper'), 2)}",
                        ba.get("mean_abs_diff"),
                        f"{_fmt(icc.get('icc'))} "
                        f"[{_fmt(icc.get('ci_lower'), 2)}, {_fmt(icc.get('ci_upper'), 2)}]",
                        part.get("spearman_rho"),
                    ]
                ],
            )
        )
    cens = block.get("censoring", {})
    lines.append("\n*Censoring agreement (event did not happen within the ceiling)*\n")
    lines.append(
        md_table(
            [
                "compared",
                "both observed",
                "both censored",
                "lab only censored",
                "app only censored",
                "agreement",
                "kappa",
            ],
            [
                [
                    cens.get("n"),
                    cens.get("both_observed"),
                    cens.get("both_censored"),
                    cens.get("lab_only_censored"),
                    cens.get("app_only_censored"),
                    cens.get("agreement"),
                    cens.get("kappa"),
                ]
            ],
        )
    )
    return lines


def _render_plain_agreement(title: str, block: Mapping[str, Any], unit: str) -> list[str]:
    """One agreement table (a measure with no censoring): n, bias, limits, MAD, ICC, rho."""
    ba, icc = block.get("bland_altman", {}), block.get("icc_2_1", {})
    return [
        f"#### {title}",
        "",
        md_table(
            [
                "n",
                f"bias (app-lab) {unit}",
                f"95 % limits {unit}",
                f"MAD {unit}",
                "ICC(2,1) [95 % CI]",
                "Spearman rho",
            ],
            [
                [
                    block.get("n"),
                    ba.get("bias"),
                    f"{_fmt(ba.get('loa_lower'), 2)} … {_fmt(ba.get('loa_upper'), 2)}",
                    ba.get("mean_abs_diff"),
                    f"{_fmt(icc.get('icc'))} "
                    f"[{_fmt(icc.get('ci_lower'), 2)}, {_fmt(icc.get('ci_upper'), 2)}]",
                    block.get("spearman_rho"),
                ]
            ],
        ),
    ]


def _render_counts(title: str, block: Mapping[str, Any]) -> list[str]:
    return [
        f"#### {title}",
        "",
        md_table(
            ["n", "exact agreement", "within ±1", "MAD", "bias (app-lab)", "Spearman rho"],
            [
                [
                    block.get("n"),
                    block.get("exact_agreement"),
                    block.get("within_1"),
                    block.get("mad"),
                    block.get("bias"),
                    block.get("spearman_rho"),
                ]
            ],
        ),
    ]


def _render_strategy(block: Mapping[str, Any]) -> list[str]:
    kappa = block.get("kappa", {})
    labels = kappa.get("labels", [])
    matrix = kappa.get("matrix", [])
    counts = block.get("counts", {})
    lines = [
        "#### Search strategy (app automatic vs lab)",
        "",
        f"Compared {counts.get('compared', 0)} of {counts.get('pairs', 0)} pairs "
        f"(lab blank/unmapped {counts.get('lab_missing', 0)}, "
        f"app without strategy {counts.get('app_missing', 0)}). "
        f"Observed agreement {_fmt(kappa.get('observed_agreement'))}; "
        f"Cohen's kappa {_fmt(kappa.get('kappa'))} "
        f"[{_fmt(kappa.get('ci_lower'), 2)}, {_fmt(kappa.get('ci_upper'), 2)}].",
        "",
        "Confusion matrix (rows = lab, columns = app):",
        "",
    ]
    lines.append(
        md_table(
            ["lab \\ app", *labels], [[lab, *row] for lab, row in zip(labels, matrix, strict=False)]
        )
    )
    return lines


def _render_offset(block: Mapping[str, Any]) -> list[str]:
    return [
        "#### START offset (app START - manual START, s)",
        "",
        md_table(
            [
                "n",
                "mean",
                "median",
                "SD",
                "min",
                "max",
                "5th pct",
                "95th pct",
                "within 0.5 s",
                "within 1 s",
                "within 2 s",
            ],
            [
                [
                    block.get("n"),
                    block.get("mean"),
                    block.get("median"),
                    block.get("sd"),
                    block.get("minimum"),
                    block.get("maximum"),
                    block.get("p5"),
                    block.get("p95"),
                    block.get("within_0_5_s"),
                    block.get("within_1_s"),
                    block.get("within_2_s"),
                ]
            ],
        ),
    ]


def _render_matching(name: str, match: Mapping[str, Any]) -> list[str]:
    lines = [
        f"Lab rows {match.get('lab_rows')}, app rows {match.get('app_rows')}, "
        f"**matched {match.get('matched')}** (rules: {match.get('by_rule') or 'none'})."
    ]
    for title, key in (
        ("Lab rows with no app counterpart", "lab_unmatched"),
        ("App rows with no lab counterpart", "app_unmatched"),
        ("Ambiguous (matched to nothing)", "ambiguous"),
    ):
        items = match.get(key) or []
        if items:
            lines.append(f"\n**{title} ({len(items)}):**\n")
            lines.extend(
                f"- {json.dumps(item, ensure_ascii=False, default=str)}" for item in items[:50]
            )
            if len(items) > 50:
                lines.append(f"- … and {len(items) - 50} more (see the workbook)")
    return lines


def render_markdown(
    summary: Mapping[str, Any],
    *,
    title: str,
    notes: Sequence[str] = (),
    calibration: Mapping[str, Any] | None = None,
) -> str:
    """The human-readable report."""
    lines = [
        f"# {title}",
        "",
        f"Generated {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}. "
        "Differences are **app - lab**; censored latencies are never treated as observations "
        "(see VALIDATION.md).",
        "",
    ]
    if notes:
        lines += ["## Notes", "", *[f"- {n}" for n in notes[:400]], ""]
    for name in SHEET_NAMES:
        block = summary.get(name)
        if not block:
            continue
        lines += [f"## Sheet: {name}", ""]
        lines += _render_matching(name, block.get("matching", {}))
        if block.get("app_status"):
            lines += ["", f"App status of the matched rows: {block['app_status']}"]
        lines.append("")
        if block.get("ceiling"):
            ceiling = block["ceiling"]
            lines += [
                f"Ceiling {_fmt(ceiling.get('censor_at_s'), 0)} s applied to BOTH sides: app "
                f"latencies at or above it were censored (encounter "
                f"{ceiling.get('encounter', {}).get('newly_censored')}, entry "
                f"{ceiling.get('entry', {}).get('newly_censored')} newly flagged), values above "
                f"it set to it (encounter {ceiling.get('encounter', {}).get('clamped_to_ceiling')}"
                f", entry {ceiling.get('entry', {}).get('clamped_to_ceiling')}).",
                "",
            ]
        for event in ("encounter", "entry"):
            if event in block:
                lines += [*_render_agreement(f"{event.capitalize()} latency", block[event]), ""]
        for spatial, unit in (
            ("target_quadrant_time_s", "s"),
            ("outside_quadrant_time_s", "s"),
            ("path_length_cm", "cm"),
        ):
            if spatial in block:
                lines += [
                    *_render_plain_agreement(
                        spatial.replace("_", " ").capitalize(), block[spatial], unit
                    ),
                    "",
                ]
        for key in ("primary_errors", "total_errors"):
            if key in block:
                lines += [*_render_counts(key.replace("_", " ").capitalize(), block[key]), ""]
        if "strategy" in block:
            lines += [*_render_strategy(block["strategy"]), ""]
        if "score" in block:
            lines += [*_render_counts("Probe: score of the first hole", block["score"]), ""]
        if "attempts" in block:
            lines += [*_render_counts("Probe: attempts until the target", block["attempts"]), ""]
        if "first_error_latency" in block:
            fe = block["first_error_latency"]
            lines += [
                "#### Probe: first-error latency",
                "",
                f"Presence: {fe.get('missing')}",
                "",
                md_table(
                    ["n", "bias (app-lab) s", "95 % limits s", "MAD s", "ICC(2,1)"],
                    [
                        [
                            fe["agreement"].get("n"),
                            fe["agreement"]["bland_altman"].get("bias"),
                            f"{_fmt(fe['agreement']['bland_altman'].get('loa_lower'), 2)} … "
                            f"{_fmt(fe['agreement']['bland_altman'].get('loa_upper'), 2)}",
                            fe["agreement"].get("mad"),
                            fe["agreement"]["icc_2_1"].get("icc"),
                        ]
                    ],
                ),
                "",
            ]
        if "start_offset" in block:
            lines += [*_render_offset(block["start_offset"]), ""]
    if calibration:
        lines += _render_calibration(calibration)
    return "\n".join(lines) + "\n"


_IMPROVES: Final = {True: "yes", False: "no - keep the defaults", None: "not evaluated"}


def _verdict_table(verdict: Mapping[str, Any], calibrated_label: str) -> str:
    """A verdict as a table: each side's metrics and the ``n`` each metric was computed on."""
    rows = [
        [
            group,
            json.dumps(info["default_metrics"]),
            json.dumps(info.get("default_n", {})),
            json.dumps(info["calibrated_metrics"]),
            json.dumps(info.get("calibrated_n", {})),
            info["relative_loss"],
            _IMPROVES[info["improves"]],
        ]
        for group, info in verdict.items()
    ]
    return md_table(
        [
            "group",
            "defaults",
            "n (defaults)",
            calibrated_label,
            f"n ({calibrated_label})",
            "relative loss",
            "improves",
        ],
        rows,
    )


def cv_evaluated(cv: Mapping[str, Any]) -> bool:
    """Whether a ``--cv loso`` run evaluated anything (some group judged on held-out rows)."""
    return any(info.get("evaluated") for info in (cv.get("verdict") or {}).values())


def _render_calibration(cal: Mapping[str, Any]) -> list[str]:
    sets = (cal.get("split") or {}).get("sets") or {}
    validation_cases = cal.get("validation_cases") or []
    split_text = (
        f"Seeded split: {len(cal['calibration_cases'])} calibration videos, "
        f"{len(cal['held_out_cases'])} held out"
    )
    if sets:
        split_text = (
            f"Split by animal ({(cal.get('split') or {}).get('source')}, seed "
            f"{(cal.get('split') or {}).get('seed')}): "
            f"{len(sets.get('calibration', []))} animal(s) / {len(cal['calibration_cases'])} "
            f"calibration videos, {len(sets.get('test', []))} / {len(cal['held_out_cases'])} test "
            f"(held out), {len(sets.get('validation', []))} / {len(validation_cases)} validation"
        )
    lines = [
        "## Calibration",
        "",
        f"{split_text}. Loss = mean of (metric+ε)/(reference+ε); "
        "below 1 beats the starting values.",
        "",
    ]
    for group, info in cal["groups"].items():
        lines.append(f"### Group: {group}")
        if info["status"] == "skipped":
            lines += [f"Skipped: {info['reason']}", ""]
            continue
        lines += [
            f"{info['candidates']} candidates; chosen `{info['chosen']}` "
            f"(relative loss {_fmt(info['chosen_relative_loss'])} on the calibration videos).",
            "",
            md_table(
                ["rank", "parameters", "relative loss"],
                [
                    [i + 1, json.dumps(t["params"]), t["relative_loss"]]
                    for i, t in enumerate(info["top"])
                ],
            ),
            "",
        ]
    lines += ["### Held-out evaluation (videos the thresholds were NOT fitted on)", ""]
    if not cal["held_out_cases"] and cv_evaluated(cal.get("cv") or {}):
        lines += [
            "There are no test videos: the leave-one-animal-out cross-validation below is the "
            "held-out evaluation of this run.",
            "",
        ]
    elif not cal["held_out_cases"]:
        lines += [
            "**WARNING: there are no held-out videos, so NOTHING was evaluated.** The numbers "
            "above were fitted on every matched video and prove nothing; do not use the "
            "suggested block. Add animals (the split is by animal) or lower "
            "--calibration-fraction.",
            "",
        ]
    lines.append(_verdict_table(cal["held_out_verdict"], "calibrated"))
    lines += _render_cv(cal.get("cv") or {})
    if validation_cases and not cal.get("validation_revealed"):
        lines += [
            "",
            "### Validation set - untouched",
            "",
            f"{len(validation_cases)} validation video(s) were NOT analysed: not while searching, "
            "not for this report. Run once more with `--reveal-validation` (the same seed or "
            "`--split-file split.json`) when the choice of thresholds is final.",
        ]
    elif cal.get("validation_revealed"):
        lines += ["", "### Validation (revealed - the set the choice was never shown)", ""]
        lines.append(_verdict_table(cal["validation_verdict"], "calibrated"))
    lines += [
        "",
        "### Suggested `protocol_params.barnes` block",
        "",
        "```yaml",
        yaml.safe_dump(jsonable(cal["suggested_block"]), sort_keys=True).rstrip(),
        "```",
        "",
        "Nothing was written to the project; paste the block into the project's behavioural "
        "config only if the held-out evaluation supports it.",
        "",
    ]
    return lines


def _render_cv(cv: Mapping[str, Any]) -> list[str]:
    """The ``--cv loso`` section: the pooled held-out score, the per-fold choices."""
    if not cv:
        return []
    folds = cv.get("folds") or []
    lines = [
        "",
        "### Leave-one-animal-out cross-validation (inside the calibration set)",
        "",
        f"{len(folds)} folds: each calibration animal was held out once, the search ran on the "
        "others, and its choice was scored on the held-out animal only. The pooled score below "
        "compares those held-out rows with the defaults on the same videos; it judges the "
        "SEARCH, not the single choice above.",
        "",
    ]
    if not cv_evaluated(cv):
        lines += [
            "**WARNING: the cross-validation evaluated NOTHING** (no group could be judged on the "
            "held-out animals' rows); it supports no choice.",
            "",
        ]
    lines.append(_verdict_table(cv.get("verdict") or {}, "cross-validated"))
    lines += ["", "Choices per fold:", ""]
    lines.append(
        md_table(
            ["held-out animal", "videos", "chosen", "skipped (held out at the defaults)"],
            [
                [
                    f"{fold['held_out']['group']} / {fold['held_out']['subject']}",
                    len(fold["held_out_videos"]),
                    json.dumps(fold["chosen"]),
                    _skipped_text(fold.get("skipped") or {}),
                ]
                for fold in folds
            ],
        )
    )
    counts = cv.get("choice_counts") or {}
    if counts:
        lines += ["", "How often each value was chosen (a stable choice wins most folds):", ""]
        lines.append(
            md_table(
                ["parameter", "value: folds"],
                [[key, json.dumps(values)] for key, values in counts.items()],
            )
        )
    return lines


def _skipped_text(skipped: Mapping[str, str]) -> str:
    """A fold's skipped groups with their reasons; ``-`` when it skipped none."""
    return "; ".join(f"{group}: {reason}" for group, reason in skipped.items()) or "-"


def flatten_summary(summary: Mapping[str, Any]) -> pd.DataFrame:
    """The summary as ``sheet / metric / statistic / value`` rows (the workbook's Summary tab)."""
    rows: list[dict[str, Any]] = []

    def walk(path: tuple[str, ...], node: Any) -> None:
        if isinstance(node, Mapping):
            for key, value in node.items():
                if key in ("lab_unmatched", "app_unmatched", "ambiguous"):
                    continue
                walk((*path, str(key)), value)
        elif isinstance(node, list | tuple):
            rows.append(
                {
                    "sheet": path[0],
                    "metric": ".".join(path[1:-1]),
                    "statistic": path[-1],
                    "value": json.dumps(jsonable(node)),
                }
            )
        else:
            rows.append(
                {
                    "sheet": path[0],
                    "metric": ".".join(path[1:-1]),
                    "statistic": path[-1],
                    "value": jsonable(node),
                }
            )

    walk((), summary)
    return (
        pd.DataFrame(rows, columns=["sheet", "metric", "statistic", "value"])
        if rows
        else pd.DataFrame(columns=["sheet", "metric", "statistic", "value"])
    )


def write_outputs(
    out_dir: str | Path,
    result: ValidationResult,
    *,
    title: str,
    calibration: CalibrationOutcome | None = None,
    app_table: pd.DataFrame | None = None,
) -> dict[str, Path]:
    """Write ``report.md``, ``comparison.xlsx`` and ``summary.json`` into ``out_dir``."""
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    cal_dict = None if calibration is None else jsonable(asdict(calibration))
    markdown = render_markdown(
        result.summary, title=title, notes=result.notes, calibration=cal_dict
    )
    report_path = folder / "report.md"
    report_path.write_text(markdown, encoding="utf-8")
    json_path = folder / "summary.json"
    json_path.write_text(
        json.dumps(
            {"summary": jsonable(result.summary), "calibration": cal_dict, "notes": result.notes},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    written: dict[str, Path] = {}
    if calibration is not None and calibration.split:
        split_path = folder / "split.json"
        split_path.write_text(
            json.dumps(jsonable(calibration.split), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        written["split"] = split_path
    xlsx_path = folder / "comparison.xlsx"
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        flatten_summary(result.summary).to_excel(writer, sheet_name="Summary", index=False)
        for name, table in result.pair_tables.items():
            table.to_excel(writer, sheet_name=f"pairs_{name}"[:31], index=False)
            match = result.summary.get(name, {}).get("matching", {})
            unmatched = [{"side": "lab", **row} for row in match.get("lab_unmatched", [])]
            unmatched += [{"side": "app", **row} for row in match.get("app_unmatched", [])]
            unmatched += [
                {
                    "side": "ambiguous",
                    **{k: v for k, v in row.items() if k != "candidates"},
                    "candidates": json.dumps(row.get("candidates"), default=str),
                }
                for row in match.get("ambiguous", [])
            ]
            if unmatched:
                pd.DataFrame(unmatched).to_excel(
                    writer, sheet_name=f"unmatched_{name}"[:31], index=False
                )
        if app_table is not None:
            app_table.to_excel(writer, sheet_name="app_results", index=False)
        if calibration is not None:
            rows = [
                {
                    "group": g,
                    "rank": i + 1,
                    "params": json.dumps(t["params"]),
                    "relative_loss": t["relative_loss"],
                }
                for g, info in calibration.groups.items()
                if info["status"] == "searched"
                for i, t in enumerate(info["top"])
            ]
            pd.DataFrame(rows).to_excel(writer, sheet_name="calibration", index=False)
            if calibration.cv:
                pd.DataFrame(
                    [
                        {
                            "held_out_group": fold["held_out"]["group"],
                            "held_out_subject": fold["held_out"]["subject"],
                            "held_out_videos": len(fold["held_out_videos"]),
                            "train_videos": len(fold["train_videos"]),
                            "chosen": json.dumps(jsonable(fold["chosen"])),
                            "skipped": _skipped_text(fold.get("skipped") or {}),
                        }
                        for fold in calibration.cv["folds"]
                    ]
                ).to_excel(writer, sheet_name="cv_folds", index=False)
    return {"report": report_path, "workbook": xlsx_path, "summary": json_path, **written}


# =============================================================================
# Manual annotation (#651 and the second human rater; VALIDATION.md §8)
# =============================================================================

ANNOTATION_EVENTS: Final = ("start", "poke", "entry", "still_start", "still_end")
ANNOTATION_POINTS: Final = ("nose", "body", "tail_base")
ANNOTATION_EVENT_COLUMNS: Final = ("video", "event", "frame_idx", "pts_s", "hole", "note")
ANNOTATION_POINT_COLUMNS: Final = (
    "video",
    "frame_idx",
    "pts_s",
    "point",
    "x_px",
    "y_px",
    "visible",
    "annotator",
)
#: Shortest immobility the protocol annotates (s); also the app's freezing minimum duration.
MIN_STILL_S: Final = 1.0
#: The seed and the size of the bootstrap over animals (:func:`cluster_ratio`).
_BOOTSTRAP_SEED: Final = 651
_BOOTSTRAP_N: Final = 2000
#: Below this many animals a bootstrap over animals says nothing and no interval is given.
_BOOTSTRAP_MIN_ANIMALS: Final = 5
#: Ceiling of an input error's list of problems (the rest is counted).
_MAX_LISTED_PROBLEMS: Final = 15


@dataclass(frozen=True)
class Annotation:
    """One annotator's validated events and points, dated on the app's own clock.

    ``case`` (in both tables) is the position of the video in the results' cases; ``pts_s`` is
    the heartbeat's time of ``frame_idx``, not the annotation tool's (they are checked equal
    within half a frame first).
    """

    annotator: str
    events: pd.DataFrame
    points: pd.DataFrame
    heartbeat: dict[int, pd.Series]
    notes: list[str]

    @property
    def cases(self) -> list[int]:
        """The annotated videos, as case positions."""
        return sorted(self.heartbeat)


def _case_of_video(cases: Sequence[CaseFiles]) -> dict[str, list[int]]:
    """Case positions by folded video stem (a stem two folders share keeps both)."""
    positions: dict[str, list[int]] = {}
    for index, case in enumerate(cases):
        positions.setdefault(fold(case.base), []).append(index)
    return positions


def _annotatable_cases(identities: pd.DataFrame, split_file: str) -> tuple[list[int], list[str]]:
    """The cases an annotation may be read for, and what to say of the rest.

    The calibration and test animals only, by the same split logic as everywhere else
    (:func:`split_by_subject` over the split file), with no way to reveal the validation
    animals here. An animal the file does not list (a pilot) is left out like them, and only
    counted; the calibration commands stop on it instead, since there it would change the sets.
    """
    data = _read_split_file(split_file)
    sets = data.get("sets")
    listed = (
        {_animal_key(item, -1) for name in SPLIT_SETS for item in sets[name]}
        if isinstance(sets, Mapping) and set(sets) == set(SPLIT_SETS)
        else set()  # split_by_subject says what is wrong with the file
    )
    animals = _animals_of(identities, list(identities.index))
    known = sorted(i for key, members in animals.items() if key in listed for i in members)
    split = split_by_subject(identities, known, SplitSpec(from_file=data))
    if not known:
        raise ValidationInputError(
            "none of the split file's animals has results here (when the animal is only in the "
            "video's name, --mapping says how to read it)"
        )
    unlisted = len(identities) - len(known)
    notes = (
        [
            f"{unlisted} video(s) of the results left out: the split file does not list their "
            "animals."
        ]
        if unlisted
        else []
    )
    return sorted([*split.calibration, *split.test]), notes


def _read_annotation_csv(path: Path, columns: Sequence[str]) -> pd.DataFrame:
    """A CSV of the annotation tool with every cell as text, and its line numbers."""
    try:
        # blank lines are read, then dropped, so that "line N" is the file's own line
        frame = pd.read_csv(path, dtype=str, encoding="utf-8-sig", skip_blank_lines=False)
    except (OSError, ValueError) as exc:
        raise ValidationInputError(f"cannot read the annotation file {path}: {exc}") from exc
    missing = [c for c in columns if c not in frame.columns]
    if missing:
        raise ValidationInputError(
            f"{path.name}: missing column(s) {missing}; expected {list(columns)}"
        )
    frame = frame[list(columns)].copy()
    frame.insert(0, "line", range(2, 2 + len(frame)))
    return frame.dropna(how="all", subset=list(columns)).reset_index(drop=True)


def _raise_problems(name: str, problems: Sequence[str]) -> None:
    if not problems:
        return
    listed = "\n  - ".join(problems[:_MAX_LISTED_PROBLEMS])
    rest = len(problems) - _MAX_LISTED_PROBLEMS
    more = f"\n  ... and {rest} more" if rest > 0 else ""
    raise ValidationInputError(f"{name}: {len(problems)} problem(s):\n  - {listed}{more}")


def _keep_annotatable(
    frame: pd.DataFrame, name: str, cases: Sequence[CaseFiles], allowed: Iterable[int]
) -> pd.DataFrame:
    """``frame`` with its ``case``; rows of animals outside the allowed sets are dropped.

    Dropped BEFORE any check, so no message can name such a video. A video the results do not
    have, or whose name two folders share, stops the run; it is told by its line only, because
    it may be a validation animal's.
    """
    positions = _case_of_video(cases)
    permitted = set(allowed)
    found: list[int | None] = []
    problems: list[str] = []
    for line, video in zip(frame["line"], frame["video"], strict=True):
        parts = path_parts(video)
        # the whole name first: the checked copy has no extension, and "rat.1" is not "rat"
        hits = positions.get(fold(video)) or (positions.get(parts[-1], []) if parts else [])
        if len(hits) == 1:
            found.append(hits[0] if hits[0] in permitted else None)
            continue
        found.append(None)
        if not hits:
            problems.append(f"line {line}: the results have no video of this name")
        elif permitted.intersection(hits):
            problems.append(f"line {line}: {len(hits)} videos of the results have this name")
    _raise_problems(name, problems)
    out = frame.copy()
    out["case"] = pd.array(found, dtype="Int64")
    out = out[out["case"].notna()].copy()
    out["case"] = out["case"].astype(int)
    return out.reset_index(drop=True)


def heartbeat_times(case: CaseFiles) -> pd.Series:
    """``frame -> time (s)`` of every frame the app processed (the ``3c`` heartbeat)."""
    from zebtrack.io.object_sidecar import (
        HEARTBEAT_CLASS_ID,
        read_object_sidecar,
        resolve_object_sidecar,
    )

    objects = read_object_sidecar(resolve_object_sidecar(case.trajectory))
    if objects is None:
        raise ValidationInputError(
            f"{case.base}: no readable 3c_Objetos sidecar; the annotation cannot be dated"
        )
    beat = objects[objects["class_id"] == HEARTBEAT_CLASS_ID].drop_duplicates("frame")
    times = pd.Series(
        beat["t_event_s"].to_numpy(dtype=float), index=beat["frame"].to_numpy(dtype=int)
    ).sort_index()
    if len(times) < 2 or not np.isfinite(times.to_numpy()).all():
        raise ValidationInputError(f"{case.base}: the 3c_Objetos heartbeat has no usable times")
    return times


def _date_rows(frame: pd.DataFrame, heartbeat: Mapping[int, pd.Series]) -> list[str]:
    """Parse ``frame_idx``/``pts_s``, check them against the heartbeat and re-date the rows.

    The frame index is the identity of a moment; a PTS more than half a frame away from the
    app's own means the two programs did not count the same frames.
    """
    problems: list[str] = []
    frames: list[int] = []
    times: list[float] = []
    for row in frame.itertuples(index=False):
        number = parse_number(row.frame_idx)
        beat = heartbeat[row.case]
        where = f"line {row.line} ({row.video})"
        if not math.isfinite(number) or number != int(number):
            problems.append(f"{where}: frame_idx '{row.frame_idx}' is not a whole number")
            frames.append(-1)
            times.append(_NAN)
            continue
        index = int(number)
        frames.append(index)
        if index not in beat.index:
            problems.append(
                f"{where}: the app did not process frame {index} "
                f"(it has {beat.index[0]}..{beat.index[-1]})"
            )
            times.append(_NAN)
            continue
        expected = float(beat.loc[index])
        given = parse_number(row.pts_s)
        half_frame = float(np.median(np.diff(beat.to_numpy()))) / 2.0
        if not abs(given - expected) < half_frame:  # also true for a PTS that is not a number
            problems.append(
                f"{where}: pts_s '{row.pts_s}' of frame {index}, but the app dates it "
                f"{expected:.3f} s: the two did not count the same frames"
            )
        times.append(expected)
    frame["frame_idx"] = frames
    frame["pts_s"] = times
    return problems


def _hole_offsets(case: CaseFiles) -> set[int]:
    """The hole offsets of the video's own layout (the ROI names are the contract)."""
    from zebtrack.analysis.protocols.barnes.contract import infer_n_holes, parse_barnes_roi_name

    names = [] if case.rois is None else pd.read_parquet(case.rois)["roi_name"].unique().tolist()
    n_holes = infer_n_holes(names)
    parsed = [parse_barnes_roi_name(name, n_holes) for name in names] if n_holes else []
    return {p.offset for p in parsed if p is not None and p.offset is not None}


def _check_event_order(video: str, rows: pd.DataFrame) -> list[str]:
    """The rules one video's events must follow (``rows`` sorted by frame)."""
    problems: list[str] = []
    starts = rows.loc[rows["event"] == "start", "frame_idx"]
    entries = rows.loc[rows["event"] == "entry", "frame_idx"]
    if len(starts) != 1:
        problems.append(f"{video}: {len(starts)} 'start' events, expected exactly one")
    elif (rows["frame_idx"] < starts.iloc[0]).any():
        problems.append(f"{video}: an event comes before the 'start'")
    if len(entries) > 1:
        problems.append(f"{video}: {len(entries)} 'entry' events, expected at most one")
    elif len(entries) == 1:
        pokes = rows.loc[rows["event"] == "poke", "frame_idx"]
        if (pokes > entries.iloc[0]).any():
            problems.append(f"{video}: a 'poke' comes after the 'entry'")
    still = rows[rows["event"].isin(("still_start", "still_end"))]
    # at one same frame an interval ends before the next one starts
    still = still.assign(_rank=(still["event"] == "still_start").astype(int))
    still = still.sort_values(["frame_idx", "_rank"])
    opened: float | None = None
    for event, time in zip(still["event"], still["pts_s"], strict=True):
        if (event == "still_start") != (opened is None):
            problems.append(f"{video}: 'still_start'/'still_end' out of order near {time:.1f} s")
            return problems
        if event == "still_start":
            opened = float(time)
            continue
        assert opened is not None
        if time - opened < MIN_STILL_S:
            problems.append(
                f"{video}: the immobility at {opened:.1f} s lasts under {MIN_STILL_S:g} s"
            )
        opened = None
    if opened is not None:
        problems.append(f"{video}: the 'still_start' at {opened:.1f} s has no 'still_end'")
    return problems


def _validate_events(
    frame: pd.DataFrame, cases: Sequence[CaseFiles], heartbeat: Mapping[int, pd.Series]
) -> pd.DataFrame:
    problems = _date_rows(frame, heartbeat)
    offsets = {case: _hole_offsets(cases[case]) for case in frame["case"].unique()}
    holes: list[float] = []
    for row in frame.itertuples(index=False):
        where = f"line {row.line} ({row.video})"
        hole = parse_number(row.hole)
        holes.append(hole)
        if row.event not in ANNOTATION_EVENTS:
            problems.append(f"{where}: unknown event '{row.event}'; use {list(ANNOTATION_EVENTS)}")
        elif row.event == "poke" and hole not in offsets[row.case]:
            problems.append(
                f"{where}: hole '{row.hole}' is not in the layout (0 = toca, clockwise positive; "
                f"it has {sorted(offsets[row.case])})"
            )
        elif row.event != "poke" and not _is_missing(row.hole):
            problems.append(f"{where}: only a 'poke' has a hole")
    frame["hole"] = holes
    repeated = frame.duplicated(["case", "event", "frame_idx"])
    problems += [
        f"line {line}: '{event}' repeated at the same frame"
        for line, event in frame.loc[repeated, ["line", "event"]].itertuples(index=False)
    ]
    if not problems:
        for case, rows in frame.groupby("case"):
            problems += _check_event_order(cases[case].base, rows.sort_values("frame_idx"))
    _raise_problems("events", problems)
    return frame.sort_values(["case", "frame_idx"], kind="stable").reset_index(drop=True)


def _validate_points(
    frame: pd.DataFrame, annotator: str, heartbeat: Mapping[int, pd.Series]
) -> pd.DataFrame:
    problems = _date_rows(frame, heartbeat)
    xs, ys, seen = [], [], []
    for row in frame.itertuples(index=False):
        where = f"line {row.line} ({row.video})"
        x, y, visible = parse_number(row.x_px), parse_number(row.y_px), parse_flag(row.visible)
        placed = math.isfinite(x) and math.isfinite(y)
        if row.point not in ANNOTATION_POINTS:
            problems.append(f"{where}: unknown point '{row.point}'; use {list(ANNOTATION_POINTS)}")
        if row.annotator != annotator:
            problems.append(f"{where}: annotator '{row.annotator}', expected '{annotator}'")
        if visible is None:
            problems.append(f"{where}: visible must be 1 or 0, got '{row.visible}'")
        elif visible and not (placed and x >= -0.5 and y >= -0.5):
            problems.append(f"{where}: a visible point needs coordinates inside the image")
        elif not visible and not (_is_missing(row.x_px) and _is_missing(row.y_px)):
            problems.append(f"{where}: a point that is not visible has coordinates (never guess)")
        xs.append(x)
        ys.append(y)
        seen.append(bool(visible))
    frame["x_px"], frame["y_px"], frame["visible"] = xs, ys, seen
    repeated = frame.duplicated(["case", "frame_idx", "point"])
    problems += [
        f"line {line}: '{point}' repeated at the same frame"
        for line, point in frame.loc[repeated, ["line", "point"]].itertuples(index=False)
    ]
    _raise_problems("points", problems)
    return frame.sort_values(["case", "frame_idx"], kind="stable").reset_index(drop=True)


def load_annotation(
    events_path: str | Path,
    points_path: str | Path | None,
    *,
    annotator: str,
    cases: Sequence[CaseFiles],
    allowed: Iterable[int],
) -> Annotation:
    """Read and validate one annotator's CSVs against the results they describe.

    Raises:
        ValidationInputError: every problem found, with its line in the CSV.
    """
    permitted = list(allowed)
    events = _keep_annotatable(
        _read_annotation_csv(Path(events_path), ANNOTATION_EVENT_COLUMNS),
        "events",
        cases,
        permitted,
    )
    points = pd.DataFrame(columns=["line", *ANNOTATION_POINT_COLUMNS, "case"])
    if points_path is not None:
        points = _keep_annotatable(
            _read_annotation_csv(Path(points_path), ANNOTATION_POINT_COLUMNS),
            "points",
            cases,
            permitted,
        )
    if events.empty:
        raise ValidationInputError("events: no annotated video to use")
    extra = sorted({cases[i].base for i in set(points["case"]) - set(events["case"])})
    if extra:
        raise ValidationInputError(f"points: {extra} have points but no events (level A is first)")
    heartbeat = {int(i): heartbeat_times(cases[i]) for i in sorted(events["case"].unique())}
    events = _validate_events(events, cases, heartbeat)
    points = _validate_points(points, annotator, heartbeat)
    notes = [
        f"Annotator {annotator}: {len(heartbeat)} video(s), {len(events)} event(s), "
        f"{len(points)} point(s).",
        "Only the calibration and test animals of the split file are read; rows of any other "
        "animal are never used.",
    ]
    per_frame = points.groupby(["case", "frame_idx"]).size()
    incomplete = int((per_frame < len(ANNOTATION_POINTS)).sum())
    if incomplete:
        notes.append(f"{incomplete} of {len(per_frame)} annotated frame(s) lack one or two points.")
    for case, rows in events.groupby("case"):
        entry = rows.loc[rows["event"] == "entry"]
        if len(entry) and not ((rows["event"] == "poke") & (rows["hole"] == 0)).any():
            notes.append(
                f"{cases[case].base}: an entry with no poke in the toca; the encounter is taken "
                "at the entry (the app's rule)."
            )
    return Annotation(annotator, events, points, heartbeat, notes)


def annotated_trials(annotation: Annotation, ceiling_s: float) -> pd.DataFrame:
    """Each annotated video scored by the protocol's rules, indexed by case.

    Same columns and rules as the app's row: latencies from the annotated START; the encounter
    is the first poke in the toca, else the entry; the first-hole score is ``|hole| + 1`` up to
    10; primary errors are the decoy pokes before the encounter and total errors those before
    the entry. What did not happen before ``ceiling_s`` is censored at it.
    """
    from zebtrack.analysis.protocols.barnes.contract import BarnesParams, error_score

    cap = BarnesParams().probe_score_cap
    rows: dict[int, dict[str, Any]] = {}
    for case, events in annotation.events.groupby("case"):
        t0 = float(events.loc[events["event"] == "start", "pts_s"].iloc[0])
        inside = events[events["pts_s"] - t0 < ceiling_s - _CENSOR_TOLERANCE_S]
        pokes = inside[inside["event"] == "poke"]
        entries = inside.loc[inside["event"] == "entry", "pts_s"]
        target = pokes.loc[pokes["hole"] == 0, "pts_s"]
        entry = float(entries.iloc[0]) if len(entries) else math.inf
        encounter = float(target.iloc[0]) if len(target) else entry
        decoys = pokes.loc[pokes["hole"] != 0, "pts_s"]
        if len(pokes):
            score = float(error_score(int(pokes["hole"].iloc[0]), cap))
        else:
            score = 1.0 if math.isfinite(entry) else _NAN
        rows[int(case)] = {
            "t_start_s": t0,
            "encounter_latency_s": min(encounter - t0, ceiling_s),
            "encounter_censored": not math.isfinite(encounter),
            "entry_latency_s": min(entry - t0, ceiling_s),
            "entry_censored": not math.isfinite(entry),
            "first_hole_score": score,
            "primary_errors": float((decoys < encounter).sum()),
            "total_errors": float((decoys < entry).sum()),
        }
    return pd.DataFrame.from_dict(rows, orient="index").sort_index()


def lab_trials(
    lab_tables: Mapping[str, pd.DataFrame],
    matches: Mapping[str, MatchResult],
    cases: Sequence[int],
) -> pd.DataFrame:
    """The lab sheet's row of each case, with the columns :func:`compare_raters` reads."""
    out = pd.DataFrame(index=pd.Index(cases), columns=list(_RATER_COLUMNS), dtype=object)
    for name, fields_read in (
        (
            "latencies",
            (
                "encounter_latency_s",
                "encounter_censored",
                "entry_latency_s",
                "entry_censored",
                "primary_errors",
                "total_errors",
            ),
        ),
        ("probe", ("first_hole_score",)),
    ):
        if name not in lab_tables:
            continue
        for lab_index, case in matches[name].pairs:
            if case in out.index:
                for column in fields_read:
                    if column in lab_tables[name].columns:
                        out.at[case, column] = lab_tables[name].at[lab_index, column]
    return out


_RATER_COLUMNS: Final = (
    "t_start_s",
    "encounter_latency_s",
    "encounter_censored",
    "entry_latency_s",
    "entry_censored",
    "first_hole_score",
    "primary_errors",
    "total_errors",
)


def animal_bias(diff: Numbers, animals: Sequence[str]) -> dict[str, Any]:
    """The mean difference with the ANIMAL as the unit: one mean per animal, then a t interval.

    Trials of one rat are not independent, so the interval of a Bland-Altman bias over trials is
    too narrow; this one has as many observations as animals.
    """
    values = pd.Series(np.asarray(diff, dtype=float)).groupby(list(animals)).mean().dropna()
    n = len(values)
    bias = float(values.mean()) if n else _NAN
    half = _NAN
    if n >= 2:
        half = float(sp_stats.t.ppf(0.975, n - 1)) * float(values.std(ddof=1)) / math.sqrt(n)
    return {
        "n_animals": n,
        "bias": bias,
        "bias_ci_lower": bias - half,
        "bias_ci_upper": bias + half,
    }


def cluster_ratio(
    numerator: Numbers, denominator: Numbers, animals: Sequence[str]
) -> dict[str, Any]:
    """``sum(numerator) / sum(denominator)`` with the animal as the sampling unit.

    Every quantity of the #651 part is such a ratio (path per minute, seconds of immobility
    caught over seconds of immobility, ...). Frames and seconds of one rat are heavily
    correlated, so the 95 % interval is a percentile bootstrap that resamples ANIMALS; with
    fewer than five there is none. The median and the range over the animals say whether one
    rat makes the pooled value.
    """
    table = pd.DataFrame(
        {
            "a": list(animals),
            "n": np.asarray(numerator, dtype=float),
            "d": np.asarray(denominator, dtype=float),
        }
    )
    totals = table.dropna().groupby("a")[["n", "d"]].sum()
    totals = totals[totals["d"] > 0]
    count = len(totals)
    if count == 0:
        keys = ("value", "ci_lower", "ci_upper", "animal_median", "animal_min", "animal_max")
        return {"n_animals": 0, **dict.fromkeys(keys, _NAN)}
    top, bottom = totals["n"].to_numpy(), totals["d"].to_numpy()
    each = top / bottom
    lower = upper = _NAN
    if count >= _BOOTSTRAP_MIN_ANIMALS:
        drawn = np.random.default_rng(_BOOTSTRAP_SEED).integers(0, count, (_BOOTSTRAP_N, count))
        ratios = top[drawn].sum(axis=1) / bottom[drawn].sum(axis=1)
        lower, upper = (float(v) for v in np.percentile(ratios, [2.5, 97.5]))
    return {
        "n_animals": count,
        "value": float(top.sum() / bottom.sum()),
        "ci_lower": lower,
        "ci_upper": upper,
        "animal_median": float(np.median(each)),
        "animal_min": float(each.min()),
        "animal_max": float(each.max()),
    }


def compare_raters(
    first: pd.DataFrame, second: pd.DataFrame, animals: Mapping[int, str], ceiling_s: float
) -> dict[str, Any]:
    """Agreement of two raters over the same trials; every difference is ``first - second``.

    The statistics are the file's own (:func:`latency_comparison`, :func:`count_block`), so a
    human-human figure and a tool-human figure are read on one scale.
    """
    labels = [animals[int(i)] for i in first.index]
    block: dict[str, Any] = {"n_trials": len(first), "n_animals": len(set(labels))}
    for event in ("encounter", "entry"):
        value, flag = f"{event}_latency_s", f"{event}_censored"
        result = latency_comparison(
            first[value], first[flag], second[value], second[flag], lab_ceiling=ceiling_s
        )
        a = pd.to_numeric(first[value], errors="coerce").to_numpy(dtype=float)
        b = pd.to_numeric(second[value], errors="coerce").to_numpy(dtype=float)
        out = _as_flags(first[flag]) | _as_flags(second[flag])
        result["by_animal"] = animal_bias(np.where(out, _NAN, a - b), labels)
        block[event] = result
    for column in ("first_hole_score", "primary_errors", "total_errors"):
        block[column] = count_block(
            pd.to_numeric(first[column], errors="coerce").to_numpy(dtype=float),
            pd.to_numeric(second[column], errors="coerce").to_numpy(dtype=float),
        )
    block["start_offset"] = asdict(
        start_offset_distribution(
            pd.to_numeric(first["t_start_s"], errors="coerce").to_numpy(dtype=float),
            pd.to_numeric(second["t_start_s"], errors="coerce").to_numpy(dtype=float),
        )
    )
    return block


# --- #651: what the box does while the rat is still ---------------------------


def still_intervals(events: pd.DataFrame) -> list[tuple[float, float]]:
    """``(start, end)`` of each annotated immobility of ONE video (validated events)."""
    starts = events.loc[events["event"] == "still_start", "pts_s"].sort_values()
    ends = events.loc[events["event"] == "still_end", "pts_s"].sort_values()
    return [(float(a), float(b)) for a, b in zip(starts, ends, strict=True)]


def _bout_of(times: np.ndarray, intervals: Sequence[tuple[float, float]]) -> np.ndarray:
    """The interval each time falls in (``start <= t < end``), ``-1`` outside all."""
    bout = np.full(len(times), -1, dtype=int)
    for number, (start, end) in enumerate(intervals):
        bout[(times >= start) & (times < end)] = number
    return bout


def _path_within(
    x: np.ndarray, y: np.ndarray, times: np.ndarray, group: np.ndarray, max_gap_s: float
) -> tuple[float, float]:
    """``(length, seconds)`` over consecutive samples of one same group (``-1`` is no group)."""
    if len(times) < 2:
        return 0.0, 0.0
    step = np.hypot(np.diff(x), np.diff(y))
    dt = np.diff(times)
    use = (group[1:] == group[:-1]) & (group[1:] >= 0) & (dt <= max_gap_s) & np.isfinite(step)
    return float(step[use].sum()), float(dt[use].sum())


def stillness_row(
    series: pd.DataFrame,
    events: pd.DataFrame,
    points: pd.DataFrame,
    *,
    pixel_per_cm: tuple[float, float],
    trial_s: tuple[float, float],
) -> dict[str, float]:
    """The #651 measures of one video.

    Args:
        series: The tool's rows (:meth:`Recomputer.tool_series`), dated like the annotation.
        events: The video's annotated events.
        points: The video's annotated points (may be empty: a level-A video).
        pixel_per_cm: Horizontal and vertical scale of the tool.
        trial_s: ``(START, end of the trial)``; freezing is judged only inside it.

    Three families, all in the tool's own centimetres:

    * ``still_*`` from the events alone: the path the tool adds while the rat is still, as it is
      reported (smoothed) and as detected (``raw``).
    * ``tp_s`` / ``fn_s`` / ``fp_s`` / ``tn_s``: seconds the tool called freezing, or not,
      against the annotator's immobility. Time without a detection is counted apart
      (``undetected_s``): it says nothing about the box.
    * ``box_*`` / ``body_*`` from the clicked body centre, always on the SAME sampled frames. The
      body path of a still rat is the clicking noise: the floor a better point could reach.
    """
    px, py = pixel_per_cm
    intervals = still_intervals(events)
    times = series["t_s"].to_numpy(dtype=float)
    frame_s = float(np.median(np.diff(times))) if len(times) > 1 else _NAN
    gap = 2.5 * frame_s
    bout = _bout_of(times, intervals)
    row: dict[str, float] = {}
    for label, x, y in (
        ("still_path_cm", series["x_cm"], series["y_cm"]),
        ("still_raw_path_cm", series["box_x_px"] / px, series["box_y_px"] / py),
    ):
        row[label], row["still_min"] = _path_within(
            x.to_numpy(dtype=float), y.to_numpy(dtype=float), times, bout, gap
        )
    row["still_min"] /= 60.0

    start, end = trial_s
    inside = (times >= start) & (times < end)
    weight = np.minimum(np.diff(times, append=times[-1:] + frame_s), end - times)
    weight = np.where(weight > gap, frame_s, weight)
    human, tool = bout >= 0, series["freezing"].to_numpy(dtype=bool)
    for name, chosen in (
        ("tp_s", human & tool),
        ("fn_s", human & ~tool),
        ("fp_s", ~human & tool),
        ("tn_s", ~human & ~tool),
    ):
        row[name] = float(weight[inside & chosen].sum())
    row["undetected_s"] = max(end - start - float(weight[inside].sum()), 0.0)

    body = points[(points["point"] == "body") & points["visible"].astype(bool)]
    both = body.merge(
        series[["frame", "t_s", "box_x_px", "box_y_px"]].rename(columns={"frame": "frame_idx"}),
        on="frame_idx",
    ).sort_values("frame_idx")
    row["offset_frames"] = float(len(both))
    when = both["t_s"].to_numpy(dtype=float)
    bx = both["x_px"].to_numpy(dtype=float) / px
    by = both["y_px"].to_numpy(dtype=float) / py
    dx = both["box_x_px"].to_numpy(dtype=float) / px - bx
    dy = both["box_y_px"].to_numpy(dtype=float) / py - by
    sampled = _bout_of(when, intervals)
    still = sampled >= 0
    offset = np.hypot(dx, dy)
    row["still_offset_frames"] = float(still.sum())
    row["still_offset_median_cm"] = float(np.median(offset[still])) if still.any() else _NAN
    row["still_offset_p95_cm"] = float(np.percentile(offset[still], 95)) if still.any() else _NAN
    wobble = [
        (dx[sampled == b] - dx[sampled == b].mean()) ** 2
        + (dy[sampled == b] - dy[sampled == b].mean()) ** 2
        for b in np.unique(sampled[still])
        if (sampled == b).sum() >= 2
    ]
    row["still_offset_wobble_cm"] = (
        float(np.sqrt(np.concatenate(wobble).mean())) if wobble else _NAN
    )
    step = float(np.median(np.diff(when))) if len(when) > 1 else _NAN
    for state, group in (("still", sampled), ("moving", np.where(still, -1, 0))):
        for name, x, y in (("box", bx + dx, by + dy), ("body", bx, by)):
            length, seconds = _path_within(x, y, when, group, 1.5 * step)
            row[f"{name}_{state}_path_cm"] = length
        row[f"sampled_{state}_min"] = seconds / 60.0
    return row


def compare_stillness(table: pd.DataFrame, animals: Sequence[str]) -> dict[str, Any]:
    """The #651 summary over the videos of ``table`` (rows of :func:`stillness_row`)."""

    def ratio(top: pd.Series, bottom: pd.Series) -> dict[str, Any]:
        return cluster_ratio(top.to_numpy(), bottom.to_numpy(), animals)

    def over_animals(column: str) -> dict[str, Any]:
        each = table[column].groupby(list(animals)).median().dropna()
        return {
            "n_animals": len(each),
            "animal_median": float(each.median()) if len(each) else _NAN,
            "animal_min": float(each.min()) if len(each) else _NAN,
            "animal_max": float(each.max()) if len(each) else _NAN,
        }

    human, tool = table["tp_s"] + table["fn_s"], table["tp_s"] + table["fp_s"]
    return {
        "videos": len(table),
        "animals": len(set(animals)),
        "still_minutes": float(table["still_min"].sum()),
        "spurious_cm_per_min": {
            "reported": ratio(table["still_path_cm"], table["still_min"]),
            "raw_box": ratio(table["still_raw_path_cm"], table["still_min"]),
            "sampled_box": ratio(table["box_still_path_cm"], table["sampled_still_min"]),
            "sampled_body_clicks": ratio(table["body_still_path_cm"], table["sampled_still_min"]),
        },
        "offset_still_cm": {
            "frames": int(table["still_offset_frames"].sum()),
            "median": over_animals("still_offset_median_cm"),
            "p95": over_animals("still_offset_p95_cm"),
            "wobble": over_animals("still_offset_wobble_cm"),
        },
        "moving_path_box_over_body": ratio(
            table["box_moving_path_cm"], table["body_moving_path_cm"]
        ),
        "freezing": {
            "sensitivity": ratio(table["tp_s"], human),
            "specificity": ratio(table["tn_s"], table["tn_s"] + table["fp_s"]),
            "seconds": {k: float(table[k].sum()) for k in ("tp_s", "fn_s", "fp_s", "tn_s")},
            "undetected_s": float(table["undetected_s"].sum()),
            "total_s": {
                **agreement_block(tool.to_numpy(), human.to_numpy()),
                "by_animal": animal_bias((tool - human).to_numpy(), animals),
            },
        },
    }


def _refuse_to_overwrite(paths: Iterable[Path], inputs: Iterable[str | Path]) -> None:
    """Stop when writing ``paths`` would replace something that cannot be made again.

    That is an input of this run (the same file under any spelling or link), or a file in a
    folder that is not an earlier output of this command.
    """
    taken = [path for path in paths if path.exists()]
    sources = [Path(p) for p in inputs]
    for path in taken:
        if any(source.exists() and path.samefile(source) for source in sources):
            raise ValidationInputError(
                f"--out would write over the annotation being read ({path}); choose another --out"
            )
    if taken:
        try:
            _read_imported(taken[0].parent)
        except ValidationInputError as exc:
            raise ValidationInputError(
                f"{taken[0]} was not written by import-annotations; choose another --out"
            ) from exc


def write_annotation_import(
    out_dir: str | Path,
    annotation: Annotation,
    cases: Sequence[CaseFiles],
    *,
    inputs: Iterable[str | Path] = (),
) -> dict[str, Path]:
    """Write the checked annotation: ``events.csv``, ``points.csv`` and ``annotation.json``.

    Raises:
        ValidationInputError: an output is one of ``inputs``, or belongs to someone else
            (:func:`_refuse_to_overwrite`); nothing is written then.
    """
    folder = Path(out_dir)
    paths = {
        "events": folder / "events.csv",
        "points": folder / "points.csv",
        "annotation": folder / "annotation.json",
    }
    _refuse_to_overwrite(paths.values(), inputs)
    folder.mkdir(parents=True, exist_ok=True)
    events, points = annotation.events.copy(), annotation.points.copy()
    points["visible"] = points["visible"].astype(int)
    for frame, columns, target in (
        (events, ANNOTATION_EVENT_COLUMNS, paths["events"]),
        (points, ANNOTATION_POINT_COLUMNS, paths["points"]),
    ):
        frame["video"] = [cases[i].base for i in frame["case"]]
        frame[list(columns)].to_csv(target, index=False, encoding="utf-8")
    paths["annotation"].write_text(
        json.dumps(
            {"annotator": annotation.annotator, "notes": annotation.notes},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return paths


def _read_imported(folder: str | Path) -> tuple[Path, Path, str]:
    """The files of an ``import-annotations`` output folder and its annotator."""
    base = Path(folder)
    try:
        annotator = json.loads((base / "annotation.json").read_text(encoding="utf-8"))["annotator"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValidationInputError(
            f"{base} is not the output of import-annotations (annotation.json): {exc}"
        ) from exc
    return base / "events.csv", base / "points.csv", str(annotator)


@dataclass(frozen=True)
class AnnotationComparison:
    """Everything ``compare-annotations`` found."""

    summary: dict[str, Any]
    trials: pd.DataFrame
    stillness: pd.DataFrame
    notes: list[str]


def compare_annotation(
    annotation: Annotation,
    recomputer: Recomputer,
    lab_tables: Mapping[str, pd.DataFrame],
    match: MatchSpec,
    ceiling_s: float,
) -> AnnotationComparison:
    """Lab, annotator and tool on the annotated videos, and the #651 measures."""
    identities = recomputer.identity_table()
    # the notes so far speak of every video of the results, the held-out animals' included
    already_said = len(recomputer.notes)
    cases = annotation.cases
    animals = {i: "/".join(_animal_key(identities.loc[i], i)) for i in cases}
    human = annotated_trials(annotation, ceiling_s)
    lab = lab_trials(lab_tables, match_all(lab_tables, identities, match), cases)
    tool, _counts = apply_ceiling(recomputer.run_all(indexes=cases), ceiling_s)
    stillness: dict[int, dict[str, float]] = {}
    for i in cases:
        t0 = float(human.at[i, "t_start_s"])
        last = float(annotation.heartbeat[i].iloc[-1])
        stillness[i] = stillness_row(
            recomputer.tool_series(i, annotation.heartbeat[i]),
            annotation.events[annotation.events["case"] == i],
            annotation.points[annotation.points["case"] == i],
            pixel_per_cm=recomputer.pixel_per_cm(i),
            trial_s=(t0, min(t0 + float(human.at[i, "entry_latency_s"]), last)),
        )
    still_table = pd.DataFrame.from_dict(stillness, orient="index")
    labels = [animals[i] for i in cases]
    summary = {
        "annotator_vs_lab": compare_raters(human, lab, animals, ceiling_s),
        "tool_vs_lab": compare_raters(tool, lab, animals, ceiling_s),
        "tool_vs_annotator": compare_raters(tool, human, animals, ceiling_s),
        "stillness": compare_stillness(still_table, labels),
    }
    trials = identities.loc[cases, ["experiment_id", "group", "subject", "trial"]].copy()
    for name, frame in (("lab", lab), ("annotator", human), ("tool", tool)):
        for column in _RATER_COLUMNS:
            trials[f"{name}_{column}"] = frame[column]
    still_table.insert(0, "experiment_id", trials["experiment_id"])
    unscored = lab["entry_latency_s"].isna().to_numpy() & ~_as_flags(lab["entry_censored"])
    unmatched = int(unscored.sum())
    notes = [
        *annotation.notes,
        f"Ceiling {ceiling_s:g} s on the three sides.",
        "The lab sheet is rater 1 and is never corrected: the tool's target is the "
        "annotator-lab difference, not zero.",
        "The videos were chosen by stratum, not at random: these figures describe them and are "
        "not the error rate of every trial.",
    ]
    if unmatched:
        notes.append(f"{unmatched} annotated video(s) have no entry latency in the lab's sheet.")
    return AnnotationComparison(
        summary, trials, still_table, [*notes, *recomputer.notes[already_said:]]
    )


_RATER_TITLES: Final = {
    "annotator_vs_lab": "Annotator - lab (human noise)",
    "tool_vs_lab": "Tool - lab",
    "tool_vs_annotator": "Tool - annotator",
}


def _interval(block: Mapping[str, Any], low: str, high: str, digits: int = 2) -> str:
    return f"[{_fmt(block.get(low), digits)}, {_fmt(block.get(high), digits)}]"


def render_annotation(result: AnnotationComparison) -> str:
    """``report.md`` of ``compare-annotations``."""
    pairs = {key: result.summary[key] for key in _RATER_TITLES}
    lines = ["# Barnes validation - manual annotation", ""]
    lines += [f"- {note}" for note in result.notes]
    for event in ("encounter", "entry"):
        rows = []
        for key, block in pairs.items():
            part = block[event]
            ba, icc = part["observed"]["bland_altman"], part["observed"]["icc_2_1"]
            by_animal = part["by_animal"]
            rows.append(
                [
                    _RATER_TITLES[key],
                    f"{ba['n']} / {by_animal['n_animals']}",
                    ba["bias"],
                    _interval(by_animal, "bias_ci_lower", "bias_ci_upper"),
                    _interval(ba, "loa_lower", "loa_upper"),
                    ba["mean_abs_diff"],
                    f"{_fmt(icc['icc'])} {_interval(icc, 'ci_lower', 'ci_upper')}",
                    f"{_fmt(part['censoring']['agreement'])} ({part['censoring']['n']})",
                    part["censoring"]["kappa"],
                ]
            )
        headers = ["difference (s)", "n trials / animals", "bias", "95 % CI over animals"]
        headers += ["95 % limits", "MAD", "ICC(2,1)", "censoring agrees (n)", "kappa"]
        lines += ["", f"## {event.capitalize()} latency (both observed)", ""]
        lines.append(md_table(headers, rows))
    lines += ["", "## First hole and errors", ""]
    rows = [
        [
            _RATER_TITLES[key],
            column,
            block[column]["n"],
            block[column]["exact_agreement"],
            block[column]["within_1"],
            block[column]["bias"],
        ]
        for column in ("first_hole_score", "primary_errors", "total_errors")
        for key, block in pairs.items()
        if block[column]["n"]
    ]
    lines.append(md_table(["difference", "count", "n", "exact", "within ±1", "bias"], rows))
    offset = pairs["tool_vs_annotator"]["start_offset"]
    lines += [
        "",
        f"START, tool - annotator: n {offset['n']}, median {_fmt(offset['median'])} s, "
        f"range {_interval(offset, 'minimum', 'maximum')} s.",
    ]
    still = result.summary["stillness"]
    lines += [
        "",
        "## Immobility (#651)",
        "",
        f"{still['videos']} videos of {still['animals']} animals; "
        f"{_fmt(still['still_minutes'], 1)} min annotated as still. Intervals resample animals.",
        "",
    ]
    rows = [
        [
            label,
            b["n_animals"],
            b["value"],
            _interval(b, "ci_lower", "ci_upper"),
            b["animal_median"],
            _interval(b, "animal_min", "animal_max"),
        ]
        for label, b in (
            (
                "Distance added while still, as reported (cm/min)",
                still["spurious_cm_per_min"]["reported"],
            ),
            ("... raw box centre, every frame (cm/min)", still["spurious_cm_per_min"]["raw_box"]),
            (
                "... raw box centre, sampled frames (cm/min)",
                still["spurious_cm_per_min"]["sampled_box"],
            ),
            (
                "... clicked body centre, same frames = clicking noise (cm/min)",
                still["spurious_cm_per_min"]["sampled_body_clicks"],
            ),
            (
                "Path while moving, box / body centre, same frames",
                still["moving_path_box_over_body"],
            ),
            ("Freezing sensitivity (share of still seconds)", still["freezing"]["sensitivity"]),
            ("Freezing specificity (share of moving seconds)", still["freezing"]["specificity"]),
        )
    ]
    headers = ["measure", "animals", "pooled", "95 % CI", "median of animals", "range"]
    lines.append(md_table(headers, rows))
    offsets = still["offset_still_cm"]
    lines += ["", f"Box centre - body centre while still ({offsets['frames']} frames), cm:", ""]
    rows = [
        [label, b["n_animals"], b["animal_median"], _interval(b, "animal_min", "animal_max")]
        for label, b in (
            ("median offset", offsets["median"]),
            ("95th percentile", offsets["p95"]),
            ("wobble around each bout's mean (RMS)", offsets["wobble"]),
        )
    ]
    lines.append(md_table(["measure", "animals", "median of animals", "range"], rows))
    total = still["freezing"]["total_s"]
    lines += [
        "",
        f"Immobility per trial, tool - annotator: bias {_fmt(total['bland_altman']['bias'])} s "
        f"(95 % CI over animals "
        f"{_interval(total['by_animal'], 'bias_ci_lower', 'bias_ci_upper')}), limits "
        f"{_interval(total['bland_altman'], 'loa_lower', 'loa_upper')} s. "
        f"Time without a detection, left out of both shares: "
        f"{_fmt(still['freezing']['undetected_s'], 1)} s.",
        "",
    ]
    return "\n".join(lines)


def write_annotation_comparison(
    out_dir: str | Path, result: AnnotationComparison
) -> dict[str, Path]:
    """Write ``report.md``, ``comparison.xlsx`` and ``summary.json`` of the comparison."""
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    paths = {
        "report": folder / "report.md",
        "workbook": folder / "comparison.xlsx",
        "summary": folder / "summary.json",
    }
    paths["report"].write_text(render_annotation(result), encoding="utf-8")
    paths["summary"].write_text(
        json.dumps(
            {"summary": jsonable(result.summary), "notes": result.notes},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with pd.ExcelWriter(paths["workbook"], engine="openpyxl") as writer:
        flatten_summary(result.summary).to_excel(writer, sheet_name="Summary", index=False)
        result.trials.to_excel(writer, sheet_name="trials", index=False)
        result.stillness.to_excel(writer, sheet_name="stillness", index=False)
    return paths


# =============================================================================
# CLI
# =============================================================================


def _parse_overrides(items: Sequence[str]) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    for item in items:
        if "=" not in item:
            raise ValidationInputError(f"--set expects key=value, got '{item}'")
        key, raw = item.split("=", 1)
        try:
            overrides[key.strip()] = json.loads(raw)
        except json.JSONDecodeError:
            overrides[key.strip()] = raw
    check_override_keys(overrides)
    return overrides


def _load_grid(path: str | None) -> dict[str, list[Any]]:
    grid = {k: list(v) for k, v in DEFAULT_GRID.items()}
    if path:
        try:
            custom = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ValidationInputError(f"cannot read the grid file {path}: {exc}") from exc
        if not isinstance(custom, Mapping):
            raise ValidationInputError("the grid file must map parameter names to lists")
        for key, values in custom.items():
            grid[str(key)] = list(values) if isinstance(values, list | tuple) else [values]
    return grid


def _load_column_map(path: str | None) -> tuple[tuple[str, str], ...]:
    """``--column-map``: a JSON/YAML object ``field -> regex or [regexes]`` for the wide sheet."""
    if not path:
        return ()
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
        raw = json.loads(text) if target.suffix.lower() == ".json" else yaml.safe_load(text)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ValidationInputError(f"cannot read the column map {target}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise ValidationInputError("the column map must be an object: field -> regex(es)")
    rules: list[tuple[str, str]] = []
    for name, patterns in raw.items():
        if name not in WIDE_FIELDS:
            raise ValidationInputError(
                f"column map: unknown field '{name}'; use {list(WIDE_FIELDS)}"
            )
        for pattern in patterns if isinstance(patterns, list | tuple) else [patterns]:
            rules.append((str(name), str(pattern)))
    return tuple(rules)


def _with_ceiling(
    mapping: ValidationMapping | None, censor_at: float | None
) -> ValidationMapping | None:
    """``mapping`` with every sheet's ceiling replaced by ``--censor-at`` (when given)."""
    if mapping is None or censor_at is None:
        return mapping
    if not math.isfinite(censor_at) or censor_at <= 0:
        raise ValidationInputError("--censor-at must be a positive number of seconds")
    return replace(
        mapping,
        sheets={
            name: replace(sheet, censor_at_s=censor_at) for name, sheet in mapping.sheets.items()
        },
    )


def _wide_spec_from(args: argparse.Namespace) -> WideSpec:
    sheet: str | int | None = args.sheet
    if isinstance(sheet, str) and sheet.isdigit():
        sheet = int(sheet)
    return WideSpec(
        file=Path(args.lab_file),
        sheet=sheet,
        block_row=args.block_row,
        header_row=args.header_row,
        first_data_row=args.first_data_row,
        animal_column=args.animal_column,
        animal_pattern=args.animal_pattern,
        group=args.group,
        days=tuple(int(d) for d in args.days.split(",")) if args.days else None,
        video_template=args.video_template,
        video_dir=Path(args.video_dir) if args.video_dir else None,
        column_rules=_load_column_map(args.column_map),
    )


def _load_project(path: str | None) -> dict[str, Any]:
    if not path:
        return {}
    target = Path(path)
    if target.is_dir():
        target = target / "project_config.json"
    try:
        return dict(json.loads(target.read_text(encoding="utf-8")))
    except (OSError, TypeError, ValueError) as exc:  # TypeError: not a JSON object
        raise ValidationInputError(f"cannot read the project file {target}: {exc}") from exc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="barnes_validation.py",
        description="Validate/calibrate the Barnes-maze metrics against the lab's manual scoring.",
    )
    sub = parser.add_subparsers(dest="mode", required=True)

    init = sub.add_parser("init-mapping", help="write a documented example mapping file")
    init.add_argument("--out", required=True, help="where to write the example (.yaml)")

    wide = sub.add_parser(
        "import-wide",
        help="read the lab's wide sheet (one row per animal, blocks 'Dia N - Treino M') into the "
        "long format, with a ready mapping",
    )
    wide.add_argument("--lab-file", required=True, help="the lab's .xlsx / .csv")
    wide.add_argument("--out", required=True, help="folder for lab_long.csv, lab_mapping.yaml, ...")
    wide.add_argument("--sheet", help="sheet name or 0-based index (default: the first sheet)")
    wide.add_argument("--group", help="group for animal cells that do not carry one")
    wide.add_argument("--days", help="comma-separated days to keep (default: every day)")
    wide.add_argument("--block-row", type=int, help="1-based row of the 'Dia N - Treino M' labels")
    wide.add_argument("--header-row", type=int, help="1-based row of the column titles")
    wide.add_argument("--first-data-row", type=int, help="1-based row of the first animal")
    wide.add_argument(
        "--animal-column", help="column letter or title of the animal (default: Animal)"
    )
    wide.add_argument(
        "--animal-pattern",
        default=DEFAULT_ANIMAL_PATTERN,
        help="regex with the named groups group and subject for the animal cell",
    )
    wide.add_argument(
        "--column-map",
        help="JSON/YAML: field -> regex (or list) searched in the folded column titles, "
        f"tried before the built-in rules; fields: {', '.join(WIDE_FIELDS)}",
    )
    wide.add_argument(
        "--video-template",
        default=DEFAULT_VIDEO_TEMPLATE,
        help="how a trial's video is named: {group} {day} {subject} {trial}",
    )
    wide.add_argument("--video-dir", help="check that the named videos exist in this folder")
    wide.add_argument(
        "--censor-at",
        type=float,
        default=DEFAULT_CENSOR_AT_S,
        help="the lab's latency ceiling (s) written into the mapping (default 240; 180 for the "
        "lab's sheet)",
    )

    def common(p: argparse.ArgumentParser, *, mapping_required: bool) -> None:
        p.add_argument("--mapping", required=mapping_required, help="mapping file (.yaml/.json)")
        p.add_argument("--out", required=True, help="folder for report.md / comparison.xlsx")
        p.add_argument(
            "--censor-at",
            type=float,
            default=None,
            help="the lab's latency ceiling in seconds (e.g. 180): replaces every sheet's "
            "censor_at_s, censors the app's latencies at or above it too, and (recompute / "
            "calibrate) closes the analysed trial there. Default: the mapping's, else 240",
        )

    def recompute_args(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--results-root",
            required=True,
            help="folder with the 3_CoordMovimento_* results (searched recursively)",
        )
        p.add_argument("--project", help="project folder or project_config.json")
        p.add_argument(
            "--window",
            choices=("preset_v2", "project", "none"),
            default="preset_v2",
            help="analysis window: rebuild barnes_maze_preset_v2 (default), keep the "
            "project's, or none",
        )
        p.add_argument("--trial-type", choices=("training", "probe"), default="training")
        p.add_argument("--probe-regex", help="videos whose result path matches are probe trials")
        p.add_argument(
            "--table-diameter-cm",
            type=float,
            help="pixel/cm fallback when the project has no calibration",
        )

    def hold_back_args(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--split-file",
            help="a split.json of a calibrate run: its validation animals are left out (and, for "
            "recompute, never analysed) unless --reveal-validation is given",
        )
        p.add_argument(
            "--reveal-validation",
            action="store_true",
            help="include the validation animals of --split-file (do it once, at the end)",
        )

    validate = sub.add_parser("validate", help="lab sheets vs the app's unified report")
    common(validate, mapping_required=True)
    validate.add_argument(
        "--unified", required=True, help="unified*_summary_*.parquet (or the folder that holds it)"
    )
    hold_back_args(validate)

    recompute = sub.add_parser("recompute", help="re-run the analysis with BarnesParams overrides")
    common(recompute, mapping_required=False)
    recompute_args(recompute)
    recompute.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="a BarnesParams override, e.g. --set visit_min_cover=0.4 or "
        "--set visit_rule=head_point --set heading_window_s=0.5",
    )
    hold_back_args(recompute)

    importer = sub.add_parser(
        "import-annotations",
        help="check a manual annotation (events.csv / points.csv) against the results",
    )
    importer.add_argument("--events", required=True, help="the annotator's events CSV")
    importer.add_argument("--points", help="the annotator's body-point CSV (level B)")
    importer.add_argument("--annotator", required=True, help="who annotated (as in the points CSV)")
    importer.add_argument("--results-root", required=True, help="folder with the app's results")
    importer.add_argument(
        "--split-file",
        required=True,
        help="split.json: only its calibration and test animals are read",
    )
    importer.add_argument(
        "--mapping",
        help="the lab mapping: its match section says which animal a video is when the results "
        "have no Grupo_/Sujeito_ folders (as in the other commands)",
    )
    importer.add_argument("--out", required=True, help="folder for the checked copy")

    comparer = sub.add_parser(
        "compare-annotations",
        help="lab vs annotator vs tool on the annotated videos, and the box while the rat is still",
    )
    common(comparer, mapping_required=True)
    recompute_args(comparer)
    comparer.add_argument(
        "--annotations", required=True, help="the output folder of import-annotations"
    )
    comparer.add_argument(
        "--split-file",
        required=True,
        help="split.json: only its calibration and test animals are read",
    )

    calibrate_p = sub.add_parser("calibrate", help="grid-search thresholds, hold out the rest")
    common(calibrate_p, mapping_required=True)
    recompute_args(calibrate_p)
    calibrate_p.add_argument("--grid", help="YAML with candidate values per parameter")
    calibrate_p.add_argument("--seed", type=int, default=1)
    calibrate_p.add_argument("--calibration-fraction", type=float, default=0.6)
    calibrate_p.add_argument("--max-candidates", type=int, default=500)
    calibrate_p.add_argument(
        "--split-by",
        choices=("subject",),
        help="split the animals in THREE sets (calibration / test / validation) instead of two; "
        "an animal's trials always stay together",
    )
    calibrate_p.add_argument(
        "--test-subjects", type=int, default=None, help="animals in the test set (default 1)"
    )
    calibrate_p.add_argument(
        "--validation-subjects",
        type=int,
        default=None,
        help="animals in the validation set (default 1)",
    )
    calibrate_p.add_argument(
        "--split-file",
        help="a split.json of an earlier run: use exactly those animals (seed and counts ignored)",
    )
    calibrate_p.add_argument(
        "--reveal-validation",
        action="store_true",
        help="analyse and report the validation set (never done otherwise; do it once, at the end)",
    )
    calibrate_p.add_argument(
        "--cv",
        choices=CV_MODES,
        default="none",
        help="loso: also cross-validate inside the calibration set, leaving one animal out at a "
        "time; the report gives the pooled held-out score (the test and validation sets are "
        "untouched by it)",
    )
    calibrate_p.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="a starting value for every candidate, e.g. --set visit_rule=head_point to tune "
        "the visit debounce for head_point; listed in the suggested block",
    )
    return parser


def _recomputer_from(
    args: argparse.Namespace, mapping: ValidationMapping | None = None
) -> Recomputer:
    cases, notes = discover_cases(args.results_root)
    if not cases:
        raise ValidationInputError(f"no 3_CoordMovimento_* trajectories under {args.results_root}")
    ceiling = args.censor_at
    if ceiling is None and mapping is not None and "latencies" in mapping.sheets:
        # the lab's own ceiling (the mapping's, already replaced by --censor-at when given) is
        # where the trial ends: errors, strategy and quadrant times must stop there too
        ceiling = mapping.sheets["latencies"].censor_at_s
    recomputer = Recomputer(
        cases,
        project_data=_load_project(args.project),
        window_mode=args.window,
        table_diameter_cm=args.table_diameter_cm,
        trial_type=args.trial_type,
        probe_regex=args.probe_regex,
        match=mapping.match if mapping else None,
        base_overrides={"max_trial_s": ceiling} if ceiling is not None else None,
    )
    recomputer.notes.extend(notes)
    if ceiling is not None:
        recomputer.notes.append(
            f"--censor-at {ceiling:g}: the analysed trial closes at {ceiling:g} s "
            "(BarnesParams.max_trial_s) and latencies at or above it are censored on both sides; "
            "max_trial_s is part of the starting values, so a suggested block never lists it."
        )
    return recomputer


def _read_split_file(path: str) -> dict[str, Any]:
    """The JSON of a ``split.json`` (an unreadable file stops the run)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValidationInputError(f"cannot read the split file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationInputError(f"the split file {path} must hold a JSON object")
    return data


def hold_back_validation(
    identities: pd.DataFrame,
    matches: Mapping[str, MatchResult],
    args: argparse.Namespace,
) -> tuple[list[int] | None, list[str]]:
    """The app rows ``validate``/``recompute`` may look at: the validation animals are held back.

    Without ``--split-file`` nothing is held back (``None``). With one, the animals of its
    ``validation`` set are left out of the comparison - and, in ``recompute``, never analysed -
    unless ``--reveal-validation`` says the choice is final. ``--reveal-validation`` alone means
    nothing and is refused.

    Returns:
        (the app rows to use or ``None`` for all, notes for the report)
    """
    split_file = getattr(args, "split_file", None)
    reveal = bool(getattr(args, "reveal_validation", False))
    if not split_file:
        if reveal:
            raise ValidationInputError("--reveal-validation needs --split-file")
        return None, []
    matched = sorted({ai for m in matches.values() for _li, ai in m.pairs})
    split = split_by_subject(identities, matched, SplitSpec(from_file=_read_split_file(split_file)))
    if reveal:
        return None, [
            f"Validation REVEALED: the {len(split.validation)} video(s) of the validation animals "
            f"in {split_file} are included. Use this once, when the thresholds are final."
        ]
    keep = [i for i in matched if i not in set(split.validation)]
    return keep, [
        f"Validation animals left out: {len(split.validation)} video(s) of the validation set of "
        f"{split_file} are not compared (and not analysed); {len(keep)} video(s) are. "
        "Run once more with --reveal-validation when the choice is final."
    ]


def _notes_to_tell(
    notes: Sequence[str],
    lab_tables: Mapping[str, pd.DataFrame],
    matches: Mapping[str, MatchResult],
    app: pd.DataFrame,
    keep: Sequence[int] | None,
    args: argparse.Namespace,
    spec: MatchSpec,
) -> list[str]:
    """The lab notes a run may tell, given the app rows :func:`hold_back_validation` kept."""
    if keep is None:
        return list(notes)
    held = set(app.index) - set(keep)
    split = _read_split_file(args.split_file)
    return lab_notes_without(notes, lab_tables, matches, held, split, spec)


def _split_spec_from(args: argparse.Namespace) -> SplitSpec | None:
    """The three-way split ``calibrate`` was asked for, ``None`` for the two-way fraction."""
    given = (
        args.test_subjects is not None
        or args.validation_subjects is not None
        or args.reveal_validation
    )
    if args.split_file:
        return SplitSpec(seed=args.seed, from_file=_read_split_file(args.split_file))
    if args.split_by is None:
        if given:
            raise ValidationInputError(
                "--test-subjects / --validation-subjects / --reveal-validation need "
                "--split-by subject (or --split-file)"
            )
        return None
    return SplitSpec(
        test_subjects=1 if args.test_subjects is None else args.test_subjects,
        validation_subjects=1 if args.validation_subjects is None else args.validation_subjects,
        seed=args.seed,
    )


def _run_import_annotations(args: argparse.Namespace) -> dict[str, Path]:
    cases, _notes = discover_cases(args.results_root)
    if not cases:
        raise ValidationInputError(f"no 3_CoordMovimento_* trajectories under {args.results_root}")
    match = load_mapping(args.mapping).match if args.mapping else None
    identities, _identity_notes = case_identities(cases, match)
    allowed, left_out = _annotatable_cases(identities, args.split_file)
    annotation = load_annotation(
        args.events, args.points, annotator=args.annotator, cases=cases, allowed=allowed
    )
    annotation.notes.extend(left_out)
    paths = write_annotation_import(
        args.out, annotation, cases, inputs=[p for p in (args.events, args.points) if p]
    )
    for note in annotation.notes:
        print(note)
    return paths


def _run_compare_annotations(
    args: argparse.Namespace, mapping: ValidationMapping
) -> dict[str, Path]:
    if "latencies" not in mapping.sheets:
        raise ValidationInputError("compare-annotations needs the mapping's 'latencies' sheet")
    events, points, annotator = _read_imported(args.annotations)
    lab_tables, lab_notes = load_lab_tables(mapping)
    with _recomputer_from(args, mapping) as recomputer:
        identities = recomputer.identity_table()
        allowed, left_out = _annotatable_cases(identities, args.split_file)
        annotation = load_annotation(
            events, points, annotator=annotator, cases=recomputer.cases, allowed=allowed
        )
        annotation.notes.extend(left_out)
        result = compare_annotation(
            annotation,
            recomputer,
            lab_tables,
            mapping.match,
            mapping.sheets["latencies"].censor_at_s,
        )
        matches = match_all(lab_tables, identities, mapping.match)
        result.notes.extend(
            _notes_to_tell(
                lab_notes,
                lab_tables,
                matches,
                identities,
                annotation.cases,
                args,
                mapping.match,
            )
        )
    return write_annotation_comparison(args.out, result)


def run(argv: Sequence[str] | None = None) -> int:
    """CLI entry. Exit code 0 on success, 2 when an input cannot be used."""
    args = _build_parser().parse_args(argv)
    try:
        if args.mode == "init-mapping":
            target = Path(args.out)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(EXAMPLE_MAPPING, encoding="utf-8")
            print(f"wrote {target}")
            return 0
        if args.mode == "import-wide":
            spec = _wide_spec_from(args)
            wide = read_wide_sheet(spec)
            paths = write_wide_import(args.out, wide, spec, censor_at_s=args.censor_at)
            for line in wide.notes[:3]:
                print(line)
            for label, path in paths.items():
                print(f"{label}: {path}")
            return 0
        if args.mode == "import-annotations":
            for label, path in _run_import_annotations(args).items():
                print(f"{label}: {path}")
            return 0
        mapping = _with_ceiling(
            load_mapping(args.mapping) if args.mapping else None, args.censor_at
        )

        if args.mode == "validate":
            assert mapping is not None
            lab_tables, notes = load_lab_tables(mapping)
            latency_sheet = mapping.sheets.get("latencies")
            app, app_notes = read_unified(
                args.unified,
                mapping.app_columns,
                max_trial_s=latency_sheet.censor_at_s if latency_sheet else DEFAULT_CENSOR_AT_S,
                match=mapping.match,
            )
            matches = match_all(lab_tables, app, mapping.match)
            keep, hold_notes = hold_back_validation(app, matches, args)
            result = evaluate(lab_tables, app, matches, only_app_rows=keep)
            result.notes = [
                *_notes_to_tell(notes, lab_tables, matches, app, keep, args, mapping.match),
                *app_notes,
                *hold_notes,
                *visit_rule_notes(app, keep),
                *fallback_notes(app, keep),
            ]
            paths = write_outputs(
                args.out, result, title="Barnes validation — unified report vs lab"
            )
        elif args.mode == "compare-annotations":
            assert mapping is not None
            paths = _run_compare_annotations(args, mapping)
        elif args.mode == "recompute":
            overrides = _parse_overrides(args.set)
            with _recomputer_from(args, mapping) as recomputer:
                identities = recomputer.identity_table()
                lab_tables, lab_notes = ({}, []) if mapping is None else load_lab_tables(mapping)
                matches = (
                    {} if mapping is None else match_all(lab_tables, identities, mapping.match)
                )
                if mapping is None and (args.split_file or args.reveal_validation):
                    raise ValidationInputError("--split-file needs --mapping (the lab's sheets)")
                keep, hold_notes = hold_back_validation(identities, matches, args)
                app = recomputer.run_all(overrides, indexes=keep)
                app["video_path"] = identities.loc[app.index, "video_path"].to_numpy()
                notes = [
                    *recomputer.notes,
                    *hold_notes,
                    *visit_rule_notes(app),
                    *fallback_notes(app),
                ]
                if mapping is None:
                    result = ValidationResult(summary={}, pair_tables={}, notes=notes)
                else:
                    result = evaluate(lab_tables, app, matches, only_app_rows=keep)
                    told = _notes_to_tell(
                        lab_notes, lab_tables, matches, identities, keep, args, mapping.match
                    )
                    result.notes = [*told, *notes]
            title = f"Barnes validation — recompute {overrides or '(project params)'} vs lab"
            paths = write_outputs(args.out, result, title=title, app_table=app)
        else:
            assert mapping is not None
            lab_tables, lab_notes = load_lab_tables(mapping)
            split_spec = _split_spec_from(args)
            starting = _parse_overrides(args.set)
            with _recomputer_from(args, mapping) as recomputer:
                recomputer.add_starting_values(starting)
                if starting:
                    recomputer.notes.append(
                        f"--set {starting}: every candidate starts from these values; they are "
                        "listed in the suggested block (the project does not have them)."
                    )
                outcome = calibrate(
                    recomputer,
                    lab_tables,
                    mapping.match,
                    grid=_load_grid(args.grid),
                    seed=args.seed,
                    calibration_fraction=args.calibration_fraction,
                    max_candidates=args.max_candidates,
                    split_spec=split_spec,
                    reveal_validation=args.reveal_validation,
                    cv=args.cv,
                    starting_overrides=starting,
                )
                # the file's own sets: an animal with no results is not in the outcome's
                used = (split_spec.from_file if split_spec else None) or outcome.split
                if used["sets"]["validation"] and not args.reveal_validation:
                    lab_notes = lab_notes_without(
                        lab_notes,
                        lab_tables,
                        match_all(lab_tables, recomputer.identity_table(), mapping.match),
                        outcome.validation_cases,
                        used,
                        mapping.match,
                    )
                result = ValidationResult(
                    summary=outcome.held_out_calibrated,
                    pair_tables={},
                    notes=[*lab_notes, *recomputer.notes],
                )
            paths = write_outputs(
                args.out,
                result,
                title="Barnes calibration — held-out evaluation",
                calibration=outcome,
            )
            if not outcome.held_out_cases and not cv_evaluated(outcome.cv):
                print(
                    "warning: no held-out videos; nothing was evaluated, do not use the suggested "
                    "block",
                    file=sys.stderr,
                )
            print(yaml.safe_dump(jsonable(outcome.suggested_block), sort_keys=True))
    except ValidationInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for label, path in paths.items():
        print(f"{label}: {path}")
    return 0


def main() -> None:
    """Console entry point."""
    sys.exit(run())


if __name__ == "__main__":
    main()
