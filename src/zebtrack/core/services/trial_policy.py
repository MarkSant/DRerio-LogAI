"""The only reader and writer of the Trial dimension (TASK-089, ADR-015).

A project knew one video per (group, day, subject). The lab records the same
animal several times on one day (``GC1-1.mp4``, ``GC1-2.mp4``, ``GC1-3.mp4``: group
GC, animal 1, trials 1-3), and those videos shared a results folder while the group
statistics counted every trial as an animal. The trial is the optional fourth
dimension, and this module is the one place that knows where it is stored and how
it is read:

* on a video entry: ``entry["metadata"]["trial"]``, mirrored at ``entry["trial"]``
  (readers take ``metadata`` first), an ``int >= 1``;
* on the project: ``project_data["trials_per_day"]`` (live, top level) and
  ``project_data["_wizard_metadata"]["custom_regex_patterns"]["trial_pattern"]``
  (pre-recorded, next to the group/day/subject patterns).

**Off by default.** A project with neither key has no trials, and every reader
answers ``None``: the folders, columns and sheets of such a project are exactly
those of a project from before this module (``CONTRACTS.md`` §0).

**Absent means undeclared.** A no-trial project never gets the key, not even
``None``. A trial is only written by :func:`set_trial`, and nothing calls it on
open or on save: :func:`resolve_entry_trial` derives the value to use in memory
(read-only migration, ``CONTRACTS.md`` §2.4).

Everything that reads project or entry data **degrades**: a corrupt value is
``None`` plus a ``trial_policy.<what>.invalid`` warning, never an exception, like
``session_duration_resolver``. Only a developer handing :func:`set_trial` or
:func:`trial_dirname` an invalid trial gets a ``ValueError``.

The trial pattern rides on the one rule of ``pattern_match`` (case-insensitive,
first participating group) and is searched on the FULL PATH, so it must anchor
on the extension: the lab's files need ``-(\\d+)\\.\\w+$``; ``-(\\d+)$`` never
matches a path ending in ``.mp4``.

**One video per cell.** Two videos of one (group, day, subject, trial) cell are a
retake: :func:`latest_per_cell` keeps the MOST RECENT one, dated by
``video_recency.video_recorded_at`` (live capture time, else the live session's
folder timestamp, else the file's modification time); a tie goes to the path that
sorts last, never to the order of the entries. The earlier video stays recorded and
listed, but enters no statistic.

Pure module: no singleton, no UI dependency, and no I/O except the recording time
:func:`latest_per_cell` reads by default (its ``recorded_at`` is injectable).
"""

from __future__ import annotations

import math
import numbers
import os
import re
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Final

import structlog

from zebtrack.core.services.pattern_match import compile_user_pattern, search_value
from zebtrack.core.services.session_duration_resolver import normalize_day
from zebtrack.core.services.video_recency import Recency

log = structlog.get_logger()

__all__ = [
    "MAX_TRIALS_PER_DAY",
    "SUPERSEDED_COLUMN",
    "TRIALS_PER_DAY_KEY",
    "TRIAL_COLUMN",
    "TRIAL_DIR_PREFIX",
    "TRIAL_KEY",
    "TRIAL_PATTERN_KEY",
    "Recency",
    "SupersededVideo",
    "day_key",
    "declared_trials_per_day",
    "duplicate_cells",
    "extract_trial",
    "group_key",
    "latest_per_cell",
    "next_trial",
    "parse_trial",
    "parse_trial_dirname",
    "resolve_entry_trial",
    "set_trial",
    "set_trials_per_day",
    "subject_key",
    "trial_dirname",
    "trial_of_entry",
    "trial_pattern",
    "trials_enabled",
    "trials_per_day",
    "trials_per_day_is_corrupt",
]

TRIAL_KEY: Final = "trial"
TRIALS_PER_DAY_KEY: Final = "trials_per_day"
TRIAL_PATTERN_KEY: Final = "trial_pattern"
#: Column name in summaries and the unified report (``CONTRACTS.md`` §5.1).
TRIAL_COLUMN: Final = "trial"
#: Column of the unified report's Data sheet naming the video that replaced this
#: row's (:func:`latest_per_cell`); empty for a kept video. Trials projects only.
SUPERSEDED_COLUMN: Final = "superseded_by"
#: Folder prefix: a persistence token, never translated (``scripts/i18n_allowlist.txt``).
TRIAL_DIR_PREFIX: Final = "Tentativa_"

_WIZARD_METADATA_KEY: Final = "_wizard_metadata"
_PATTERNS_KEY: Final = "custom_regex_patterns"

#: Optional label, optional separator, digits: ``T1``, ``Trial 1``, ``Tentativa_01``.
_TRIAL_TEXT_RE: Final = re.compile(r"^(?:(?:tentativa|trial|t)[\s_\-]*)?(\d+)$", re.IGNORECASE)
_TRIAL_DIR_RE: Final = re.compile(rf"^{TRIAL_DIR_PREFIX}0*(\d+)$")

_DESIGN_GROUP_KEYS: Final = ("group", "group_display_name")
_DESIGN_DAY_KEYS: Final = ("day",)
_DESIGN_SUBJECT_KEYS: Final = ("subject", "subject_id")


def _positive_int(value: object) -> int | None:
    """``value`` as an integer >= 1, or ``None``. ``bool`` is never a number here."""
    if isinstance(value, bool):
        return None
    if isinstance(value, numbers.Integral):
        number = int(value)
        return number if number >= 1 else None
    if isinstance(value, numbers.Real):
        real = float(value)
        if math.isfinite(real) and real.is_integer() and real >= 1:
            return int(real)
        return None
    return None


def parse_trial(value: object) -> int | None:
    """A trial number from any of the forms the app meets, or ``None``.

    ``1``, ``"1"``, ``"01"``, ``1.0``, ``"T1"``, ``"Trial 1"``, ``"Tentativa_1"`` and
    ``"tentativa 01"`` are all trial 1. ``bool``, ``0``, negatives, non-integers
    (``1.5``) and unparseable text are ``None``. Never raises.
    """
    if isinstance(value, str):
        text = value.strip()
        match = _TRIAL_TEXT_RE.match(text)
        if match:
            return _positive_int(int(match.group(1)))
        try:
            return _positive_int(float(text))
        except ValueError:
            return None
    return _positive_int(value)


def trials_per_day(project_data: Mapping[str, Any] | None) -> int | None:
    """The declared number of trials per subject per day (``>= 2``), else ``None``.

    Absent, ``None`` or ``1`` mean "no trials". A corrupt value (text, zero,
    negative, ``bool``, a fraction) degrades to ``None`` with a warning.
    """
    if not isinstance(project_data, Mapping):
        return None
    raw = project_data.get(TRIALS_PER_DAY_KEY)
    if raw is None:
        return None
    count = _positive_int(raw)
    if count is None and isinstance(raw, str):
        count = parse_trial(raw)
    if count is None:
        log.warning("trial_policy.trials_per_day.invalid", value=repr(raw))
        return None
    return count if count >= 2 else None


#: Highest number of trials per subject per day a project may declare (TASK-089).
#: The lab's protocols stay well under it; folders are unpadded ``Tentativa_N``.
MAX_TRIALS_PER_DAY = 10


def declared_trials_per_day(project_data: Mapping[str, Any] | None) -> int | None:
    """The declared count AS WRITTEN, ``1`` and values above the maximum included.

    ``None`` when absent or corrupt (see :func:`trials_per_day_is_corrupt`). Only
    for validating what a template or the wizard declares; every other reader uses
    :func:`trials_per_day`.
    """
    if not isinstance(project_data, Mapping):
        return None
    raw = project_data.get(TRIALS_PER_DAY_KEY)
    if raw is None:
        return None
    count = _positive_int(raw)
    if count is None and isinstance(raw, str):
        count = parse_trial(raw)
    return count


def trials_per_day_is_corrupt(project_data: Mapping[str, Any] | None) -> bool:
    """True when ``trials_per_day`` is present but unreadable (TASK-089 S5).

    :func:`trials_per_day` turns such a value into "no trials" (with a log line); a
    live start that finds it next to recorded ``Tentativa_N/`` folders warns the user,
    because its sessions would silently stop going to a trial folder. ``None`` and
    ``1`` are valid "no trials" values, never corrupt.
    """
    if not isinstance(project_data, Mapping) or project_data.get(TRIALS_PER_DAY_KEY) is None:
        return False
    return declared_trials_per_day(project_data) is None


def set_trials_per_day(project_data: MutableMapping[str, Any], count: int | None) -> None:
    """Declare ``count`` trials per subject per day on a live project (the only writer).

    ``None`` or ``1`` mean "no trials" and REMOVE the key: a project without trials
    never carries it (absent means undeclared), so creating one through the wizard
    writes exactly what it wrote before trials existed. ``2`` and above are stored as
    a JSON integer at the top level (``CONTRACTS.md`` §2.1).

    Raises:
        ValueError: ``count`` is not an ``int >= 1`` (``bool`` included).
    """
    if count is None:
        project_data.pop(TRIALS_PER_DAY_KEY, None)
        return
    value = _require_trial(count)
    if value == 1:
        project_data.pop(TRIALS_PER_DAY_KEY, None)
        return
    project_data[TRIALS_PER_DAY_KEY] = value


def trial_pattern(project_data: Mapping[str, Any] | None) -> str | None:
    """The pre-recorded trial pattern stored by the wizard, or ``None``.

    Absent, ``None`` or blank mean "no pattern". A value that is not text, or a
    regex that does not compile, degrades to ``None`` with a warning (once per
    pattern): an invalid pattern never turns trials on.
    """
    if not isinstance(project_data, Mapping):
        return None
    wizard = project_data.get(_WIZARD_METADATA_KEY)
    if not isinstance(wizard, Mapping):
        return None
    patterns = wizard.get(_PATTERNS_KEY)
    if not isinstance(patterns, Mapping):
        return None
    raw = patterns.get(TRIAL_PATTERN_KEY)
    if raw is None:
        return None
    if not isinstance(raw, str):
        _warn_non_text_pattern(repr(raw))
        return None
    if not raw.strip():
        return None
    return raw if _compiles(raw) else None


@lru_cache(maxsize=32)
def _warn_non_text_pattern(value: str) -> None:
    """Warn ONCE per stored value that the trial pattern is not text (``repr``)."""
    log.warning("trial_policy.trial_pattern.invalid", value=value)


@lru_cache(maxsize=32)
def _compiles(pattern: str) -> bool:
    """Whether ``pattern`` is a valid user regex; an invalid one is warned about ONCE.

    Cached so that a bad pattern in the project is reported once per process, not
    once per video or per folder resolution. Reading project data never raises:
    the wizard validates the pattern as it is typed (``re.error`` from
    ``pattern_match.compile_user_pattern``).
    """
    try:
        compile_user_pattern(pattern)
    except re.error as exc:
        log.warning("trial_policy.trial_pattern.invalid", pattern=pattern, error=str(exc))
        return False
    return True


def trials_enabled(project_data: Mapping[str, Any] | None) -> bool:
    """True iff the project declares trials: ``trials_per_day > 1`` or a trial pattern.

    ``None`` (single video, ad-hoc live) is never a trials project.
    """
    return trials_per_day(project_data) is not None or trial_pattern(project_data) is not None


def extract_trial(path: str | os.PathLike[str], pattern: str) -> int | None:
    """The trial ``pattern`` extracts from the FULL ``path``, or ``None``.

    The same rule as the group/day/subject patterns
    (:func:`zebtrack.core.services.pattern_match.search_value`). An invalid regex
    degrades to ``None`` with a warning: it is project data, typed by the user.
    """
    try:
        value = search_value(pattern, os.fspath(path))
    except re.error as exc:
        log.warning("trial_policy.trial_pattern.invalid", pattern=pattern, error=str(exc))
        return None
    return None if value is None else parse_trial(value)


def trial_of_entry(entry: Mapping[str, Any] | None) -> int | None:
    """The trial STORED on a video entry (``metadata`` first, then top level), or ``None``.

    ``None`` means undeclared. A stored value that does not parse is skipped with a
    warning, and the other place is tried.
    """
    if not isinstance(entry, Mapping):
        return None
    metadata = entry.get("metadata")
    sources: list[Mapping[str, Any]] = [metadata] if isinstance(metadata, Mapping) else []
    sources.append(entry)
    for source in sources:
        raw = source.get(TRIAL_KEY)
        if raw is None:
            continue
        trial = parse_trial(raw)
        if trial is not None:
            return trial
        log.warning("trial_policy.entry_trial.invalid", value=repr(raw), path=entry.get("path"))
    return None


def _require_trial(trial: object) -> int:
    if isinstance(trial, bool) or not isinstance(trial, int) or trial < 1:
        raise ValueError(f"a trial is an int >= 1, got {trial!r}")
    return trial


def set_trial(entry: MutableMapping[str, Any], trial: int | None) -> None:
    """Store ``trial`` on ``entry`` in both places; ``None`` removes both keys.

    The only writer. Never called on open or save (read-only migration): only by
    the enrichment of a trials project and by an explicit user choice.

    Raises:
        ValueError: ``trial`` is not an ``int >= 1`` (``bool`` included), or
            ``entry["metadata"]`` exists and is not a mutable mapping.
    """
    metadata = entry.get("metadata")
    if trial is None:
        entry.pop(TRIAL_KEY, None)
        if isinstance(metadata, MutableMapping):
            metadata.pop(TRIAL_KEY, None)
        return
    value = _require_trial(trial)
    if metadata is None:
        metadata = {}
        entry["metadata"] = metadata
    elif not isinstance(metadata, MutableMapping):
        raise ValueError(f"entry['metadata'] is not a mapping: {type(metadata).__name__}")
    metadata[TRIAL_KEY] = value
    entry[TRIAL_KEY] = value


def resolve_entry_trial(
    entry: Mapping[str, Any] | None,
    project_data: Mapping[str, Any] | None,
    *,
    explicit: int | None = None,
) -> int | None:
    """The trial to USE for ``entry``; ``None`` whenever the project has no trials.

    Precedence: ``explicit`` (the live start argument, a trial the user typed) >
    the stored trial > the pattern applied to ``entry["path"]`` > ``1``. The
    default ``1`` is never "detected": it is logged as
    ``trial_policy.trial.defaulted`` (a warning naming the video, with
    ``reason`` ``pattern_missed`` or ``no_pattern``, once per video and reason),
    and the views list the entries that fell to it.

    Pure: never writes (read-only migration).
    """
    if not trials_enabled(project_data):
        return None
    if explicit is not None:
        chosen = parse_trial(explicit)
        if chosen is not None:
            return chosen
        log.warning("trial_policy.explicit_trial.invalid", value=repr(explicit))
    stored = trial_of_entry(entry)
    if stored is not None:
        return stored
    pattern = trial_pattern(project_data)
    path = entry.get("path") if isinstance(entry, Mapping) else None
    if pattern is not None and path:
        extracted = extract_trial(str(path), pattern)
        if extracted is not None:
            return extracted
    _warn_defaulted(
        None if path is None else str(path),
        "no_pattern" if pattern is None else "pattern_missed",
    )
    return 1


@lru_cache(maxsize=4096)
def _warn_defaulted(video: str | None, reason: str) -> None:
    """Warn ONCE per (video, reason) that its trial fell to the default ``1``.

    One missed video is resolved from many places (zone loading, the task stamp,
    the result folders, output registration, every report-tree rebuild): an
    uncached warning flooded the log with the same line.
    """
    log.warning("trial_policy.trial.defaulted", path=video, reason=reason)


def trial_dirname(trial: int) -> str:
    """The folder of a trial: ``3 -> "Tentativa_3"`` (unpadded).

    Raises:
        ValueError: ``trial`` is not an ``int >= 1``.
    """
    return f"{TRIAL_DIR_PREFIX}{_require_trial(trial)}"


def parse_trial_dirname(name: str) -> int | None:
    """The trial of a ``Tentativa_N`` folder name (``"Tentativa_03" -> 3``), else ``None``."""
    match = _TRIAL_DIR_RE.match(name)
    return _positive_int(int(match.group(1))) if match else None


def next_trial(done: Iterable[int], trials_per_day: int | None) -> int | None:
    """The smallest of ``1..trials_per_day`` not in ``done``.

    ``None`` when every trial is done or trials are off (``trials_per_day`` is
    ``None`` or below 2). A suggestion only: recording an explicit trial again is
    always allowed.
    """
    count = _positive_int(trials_per_day)
    if count is None or count < 2:
        return None
    finished = {trial for trial in (parse_trial(value) for value in done) if trial is not None}
    for trial in range(1, count + 1):
        if trial not in finished:
            return trial
    return None


def _design_value(entry: Mapping[str, Any], keys: tuple[str, ...]) -> object:
    metadata = entry.get("metadata")
    for source in (metadata if isinstance(metadata, Mapping) else {}, entry):
        for key in keys:
            value = source.get(key)
            if value not in (None, ""):
                return value
    return None


def subject_key(value: object) -> str:
    """``1``, ``1.0``, ``"1"`` and ``"01"`` are one subject, as their folder is.

    The one comparison key of a subject (and, in the trial report, of a group):
    the duplicate-cell warning and the aggregation levels count the same animals.
    """
    number = _positive_int(value)
    if number is not None:
        return str(number)
    text = str(value).strip()
    return str(int(text)) if text.isdigit() else text


_ENGLISH_DAY = re.compile(r"^\s*day[\s_-]*(\d+)\s*$", re.IGNORECASE)


def day_key(value: object) -> str:
    """One day, one key: ``1``, ``1.0``, ``"D1"``, ``"Dia_01"``, ``"Day01"`` are ``Dia_1``.

    ``session_duration_resolver.normalize_day`` plus the two spellings it leaves
    alone: an integral float and the English ``Day01`` the wizard stores. A label
    that is not a day number is kept as ``normalize_day`` writes it.
    """
    number = _positive_int(value)
    if number is not None:
        return f"Dia_{number}"
    english = _ENGLISH_DAY.match(str(value))
    if english:
        return f"Dia_{int(english.group(1))}"
    return normalize_day(value)


def group_key(value: object) -> str:
    """The comparison key of a group: the subject's normaliser, :func:`subject_key`.

    ``"A"`` and ``" A "`` are one group, and so are ``"01"``, ``1`` and ``1.0``: the
    duplicate-cell warning, :func:`latest_per_cell` and the report's animals all
    group through this one key, so they never disagree about what a group is.
    """
    return subject_key(value)


CellKey = tuple[str, str, str, int]


def _cell_key(entry: object, project_data: Mapping[str, Any] | None) -> CellKey | None:
    """``(group, day, subject, trial)`` of ``entry``, or ``None`` when it has no cell.

    A cell needs the FULL identity: two videos that share a day but have no
    subject are not known to be one animal's trial, so neither may replace the
    other (nor be warned about as a duplicate).
    """
    if not isinstance(entry, Mapping):
        return None
    group = _design_value(entry, _DESIGN_GROUP_KEYS)
    day = _design_value(entry, _DESIGN_DAY_KEYS)
    subject = _design_value(entry, _DESIGN_SUBJECT_KEYS)
    if group is None or day is None or subject is None:
        return None
    trial = resolve_entry_trial(entry, project_data)
    if trial is None:
        return None
    return (group_key(group), day_key(day), subject_key(subject), trial)


@dataclass(frozen=True)
class SupersededVideo:
    """A video replaced by a more recent one of its cell: recorded, never counted."""

    path: str
    kept_path: str
    cell: CellKey
    recorded_at: float | None
    kept_source: str | None


def latest_per_cell(
    entries: Iterable[Any],
    project_data: Mapping[str, Any] | None,
    *,
    recorded_at: Callable[[str], Recency | None] | None = None,
) -> tuple[list[Any], list[SupersededVideo]]:
    """``(kept, superseded)``: one video per (group, day, subject, trial) cell.

    The rule of every statistic of a trials project (the report, the block view):

    * the MOST RECENT video of a cell is kept; recency is
      ``video_recency.video_recorded_at`` unless ``recorded_at`` is given (a live
      session's capture time, else its folder timestamp, else the file time);
    * a video with no known time is the oldest;
    * a tie goes to the path that sorts last (case-folded), never to the order
      of ``entries``;
    * an entry with no cell (group, day or subject unknown, or no trial) is
      always kept.

    ``kept`` keeps the order of ``entries``. ``superseded`` lists each replaced
    video with the one that replaced it, in the order of ``entries``. Without
    trials: ``(list(entries), [])``. Never raises on bad entries.
    """
    listed = list(entries)
    if not trials_enabled(project_data):
        return listed, []
    if recorded_at is None:
        from zebtrack.core.services.video_recency import video_recorded_at

        recorded_at = video_recorded_at
    cells: dict[CellKey, list[int]] = {}
    for index, entry in enumerate(listed):
        key = _cell_key(entry, project_data)
        if key is not None:
            cells.setdefault(key, []).append(index)
    times: dict[int, Recency | None] = {}
    replaced: dict[int, tuple[int, CellKey]] = {}
    for key, indexes in cells.items():
        if len(indexes) < 2:
            continue
        for index in indexes:
            times[index] = recorded_at(str(listed[index].get("path") or ""))

        def rank(index: int) -> tuple[float, str]:
            known = times[index]
            at = -math.inf if known is None else known.at
            return (at, os.path.normcase(str(listed[index].get("path") or "")))

        winner = max(indexes, key=rank)
        for index in indexes:
            if index != winner:
                replaced[index] = (winner, key)
    superseded: list[SupersededVideo] = []
    for index in sorted(replaced):
        winner, key = replaced[index]
        old, new = times[index], times[winner]
        superseded.append(
            SupersededVideo(
                path=str(listed[index].get("path") or ""),
                kept_path=str(listed[winner].get("path") or ""),
                cell=key,
                recorded_at=None if old is None else old.at,
                kept_source=None if new is None else new.source,
            )
        )
    if superseded:
        log.warning(
            "trial_policy.latest_per_cell.superseded",
            videos=[(s.path, s.kept_path) for s in superseded],
        )
    kept = [entry for index, entry in enumerate(listed) if index not in replaced]
    return kept, superseded


def duplicate_cells(
    entries: Iterable[Mapping[str, Any]], project_data: Mapping[str, Any] | None
) -> dict[tuple[str, str, str, int], list[str]]:
    """``(group, day, subject, trial) -> paths`` for the cells holding more than one video.

    The day is :func:`day_key` (``1``, ``"1"``, ``"Dia_01"`` and ``"Day01"`` are one
    day) and a numeric subject loses its padding, as its folder does. An entry
    missing its group, day or subject has no cell. Empty when the project has no trials. The
    app warns about these cells; :func:`latest_per_cell` keeps the most recent
    video of each; neither renumbers them.
    """
    if not trials_enabled(project_data):
        return {}
    cells: dict[tuple[str, str, str, int], list[str]] = {}
    for entry in entries:
        key = _cell_key(entry, project_data)
        if key is not None:
            cells.setdefault(key, []).append(str(entry.get("path") or ""))
    return {key: paths for key, paths in cells.items() if len(paths) > 1}
