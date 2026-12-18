"""What the project views say about trials (TASK-089, stage S4).

The views never decide a trial: :mod:`zebtrack.core.services.trial_policy` does. This
module only turns the policy's answers into what a view needs and states the two
warnings the contract asks every view to show (``CONTRACTS.md`` §2.3 and §7.1):

* a video whose trial **fell to the default 1** (no stored trial, and the trial pattern
  missed it or there is no pattern) is listed, never presented as "detected";
* a ``(group, day, subject, trial)`` cell holding **more than one video** is listed.

Both are warnings. Nothing here renumbers a video.

Every function is pure and degrades: a project without trials gets empty answers, so a
view that calls them draws exactly what it drew before the dimension existed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from zebtrack.core.services import trial_policy
from zebtrack.i18n import _

__all__ = [
    "DuplicateCell",
    "TrialWarnings",
    "collect_trial_warnings",
    "defaulted_trial_paths",
    "planned_trial_count",
    "trial_title",
    "trials_recorded_label",
]


@dataclass(frozen=True)
class DuplicateCell:
    """One ``(group, day, subject, trial)`` cell that holds more than one video."""

    group: str
    day: str
    subject: str
    trial: int
    paths: tuple[str, ...]


@dataclass(frozen=True)
class TrialWarnings:
    """The trial warnings of a project's videos (empty without trials)."""

    #: Videos whose trial is the default 1: not stored and not extracted by the pattern.
    defaulted: tuple[str, ...] = ()
    #: Cells with more than one video, ordered by group, day, subject and trial.
    duplicates: tuple[DuplicateCell, ...] = ()

    @property
    def defaulted_paths(self) -> frozenset[str]:
        return frozenset(self.defaulted)

    @property
    def duplicate_paths(self) -> frozenset[str]:
        return frozenset(path for cell in self.duplicates for path in cell.paths)

    def __bool__(self) -> bool:
        return bool(self.defaulted or self.duplicates)


def defaulted_trial_paths(
    entries: Iterable[Mapping[str, Any]], project_data: Mapping[str, Any] | None
) -> tuple[str, ...]:
    """Paths of the videos whose trial is the default ``1``, in the order given.

    A video defaulted when it has no stored trial AND the project's trial pattern
    (if any) does not extract one from its path. Empty when the project has no
    trials. A video listed twice is listed once.
    """
    if not trial_policy.trials_enabled(project_data):
        return ()
    pattern = trial_policy.trial_pattern(project_data)
    defaulted: dict[str, None] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        path = entry.get("path")
        if not path:
            continue
        if trial_policy.trial_of_entry(entry) is not None:
            continue
        if pattern is not None and trial_policy.extract_trial(str(path), pattern) is not None:
            continue
        defaulted.setdefault(str(path), None)
    return tuple(defaulted)


def collect_trial_warnings(
    entries: Iterable[Mapping[str, Any]], project_data: Mapping[str, Any] | None
) -> TrialWarnings:
    """The defaulted videos and the multi-video cells of ``entries``."""
    if not trial_policy.trials_enabled(project_data):
        return TrialWarnings()
    materialised = [entry for entry in entries if isinstance(entry, Mapping)]
    cells = trial_policy.duplicate_cells(materialised, project_data)
    duplicates = tuple(
        DuplicateCell(group=group, day=day, subject=subject, trial=trial, paths=tuple(paths))
        for (group, day, subject, trial), paths in sorted(cells.items())
    )
    return TrialWarnings(
        defaulted=defaulted_trial_paths(materialised, project_data),
        duplicates=duplicates,
    )


def planned_trial_count(project_data: Mapping[str, Any] | None, seen_trials: Iterable[int]) -> int:
    """How many trials a subject's progress is measured against.

    The declared ``trials_per_day`` when there is one, else the number of distinct
    trials the subject's videos carry; never fewer than the trials actually seen (a
    trial recorded beyond the plan still counts as a trial).
    """
    seen = {trial for trial in seen_trials if isinstance(trial, int)}
    declared = trial_policy.trials_per_day(project_data) or 0
    return max(declared, len(seen), max(seen, default=0))


def trial_title(trial: int) -> str:
    """The displayed name of a trial (``Trial 2`` / ``Tentativa 2``)."""
    return _("Trial {number}").format(number=trial)


def trials_recorded_label(done: int, total: int) -> str:
    """``Trials: 2/3`` (displayed), for a subject's row."""
    return _("Trials: {done}/{total}").format(done=done, total=total)
