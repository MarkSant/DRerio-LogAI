"""Which trial a live recording is, for BOTH live start paths (TASK-089, CONTRACTS §4).

A live project can declare ``trials_per_day`` (``trial_policy``): the same subject is
recorded several times on one day, each session in its own
``Grupo_X/Dia_YY/Sujeito_ZZ/Tentativa_N/live_<ts>/`` folder. Two code paths start a
live recording (the Progress grid's ``LiveCameraSessionCoordinator`` and the legacy
``RecordingSessionCoordinator``); this module is the one rule both apply, so they
never disagree about the trial a session belongs to.

The rule, in order:

1. a project without trials has no trial: ``None``, and nothing downstream changes;
2. a trial the caller chose explicitly wins (recording a trial again is allowed: it
   writes a new ``live_<ts>`` in the same ``Tentativa_N``);
3. otherwise the next trial the cell still lacks
   (``trial_policy.next_trial`` over ``ProjectManager.get_completed_trials()``);
4. a cell whose every trial is recorded, with no explicit trial, is REFUSED
   (``cell_complete``): guessing which trial to record again would silently replace
   a good recording in every statistic (the most recent video of a cell wins).

The cell is matched with ``trial_policy``'s keys, so ``"01"``, ``"1"`` and ``1`` are
one subject and ``"Dia_1"`` and ``1`` are one day.

No UI and no I/O of its own: :func:`completed_trials_for` asks the project manager
for the trial folders, and only in a project that declares trials.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any

import structlog

from zebtrack.core.services import trial_policy
from zebtrack.i18n import _

log = structlog.get_logger()

__all__ = [
    "LiveTrialChoice",
    "cell_complete_message",
    "completed_trials_for",
    "done_trials_of_cell",
    "live_experiment_id",
    "resolve_live_trial",
    "session_trial",
    "stamp_session_trial",
]


@dataclass(frozen=True)
class LiveTrialChoice:
    """The trial a live start resolved to."""

    #: The trial to record; ``None`` in a project without trials (or a refused start).
    trial: int | None
    #: True when the trial is the suggestion (no explicit trial was given).
    suggested: bool = False
    #: True when trials are on, no trial was given and every trial is already recorded.
    cell_complete: bool = False


def done_trials_of_cell(
    completed_trials: Iterable[tuple[Any, Any, Any, Any]],
    *,
    day: object,
    group: object,
    subject: object,
) -> set[int]:
    """The trials of ``(day, group, subject)`` among ``(day, group, subject, trial)`` tuples."""
    cell = (
        trial_policy.day_key(day),
        trial_policy.group_key(group),
        trial_policy.subject_key(subject),
    )
    done: set[int] = set()
    for done_day, done_group, done_subject, done_trial in completed_trials:
        key = (
            trial_policy.day_key(done_day),
            trial_policy.group_key(done_group),
            trial_policy.subject_key(done_subject),
        )
        trial = trial_policy.parse_trial(done_trial)
        if key == cell and trial is not None:
            done.add(trial)
    return done


def resolve_live_trial(
    project_data: Mapping[str, Any] | None,
    completed_trials: Iterable[tuple[Any, Any, Any, Any]],
    *,
    day: object,
    group: object,
    subject: object,
    explicit: object = None,
) -> LiveTrialChoice:
    """The trial a live recording of ``(day, group, subject)`` belongs to (module rule)."""
    count = trial_policy.trials_per_day(project_data)
    if count is None:
        if explicit is not None:
            log.info("live_trial.explicit_ignored_without_trials", explicit=repr(explicit))
        return LiveTrialChoice(trial=None)
    if explicit is not None:
        chosen = trial_policy.parse_trial(explicit)
        if chosen is not None:
            return LiveTrialChoice(trial=chosen)
        log.warning("live_trial.explicit_trial.invalid", value=repr(explicit))
    done = done_trials_of_cell(completed_trials, day=day, group=group, subject=subject)
    suggestion = trial_policy.next_trial(done, count)
    if suggestion is None:
        log.warning(
            "live_trial.cell_complete",
            day=str(day),
            group=str(group),
            subject=str(subject),
            trials_per_day=count,
        )
        return LiveTrialChoice(trial=None, cell_complete=True)
    return LiveTrialChoice(trial=suggestion, suggested=True)


def completed_trials_for(
    project_manager: object, project_data: Mapping[str, Any] | None
) -> set[tuple[int, str, str, int]]:
    """``project_manager.get_completed_trials()``, read only when the project has trials.

    A project without ``trials_per_day`` answers an empty set without touching the
    disk, so its start path is exactly the one it always was. An unreadable project
    folder degrades to "nothing recorded yet" with a warning.
    """
    if trial_policy.trials_per_day(project_data) is None:
        return set()
    get_completed = getattr(project_manager, "get_completed_trials", None)
    if not callable(get_completed):
        return set()
    try:
        return set(get_completed())
    except OSError as exc:
        log.warning("live_trial.completed_trials.unreadable", error=str(exc))
        return set()


def cell_complete_message(day: object, group: object, subject: object) -> str:
    """Why a start without a trial was refused: every trial of the cell is recorded."""
    return _(
        "Every trial of Animal {subject} ({group}, day {day}) is already recorded.\n\n"
        "To record one again, open the block in the Progress grid and use "
        "'Redo trial…' to choose which trial: the new recording replaces that "
        "trial's earlier one in the reports."
    ).format(subject=subject, group=group, day=day)


def live_experiment_id(day: object, group: object, subject: object, trial: int | None) -> str:
    """``day{d}_{g}_{s}`` as always; ``day{d}_{g}_{s}_t{n}`` for a trial (CONTRACTS §3.5)."""
    base = f"day{day}_{group}_{subject}"
    return base if trial is None else f"{base}_t{trial}"


def stamp_session_trial(metadata: MutableMapping[str, Any], trial: int | None) -> None:
    """Put ``trial`` on a flat session-metadata dict, through ``trial_policy.set_trial``.

    ``None`` (a project without trials) leaves the dict exactly as it was: no key,
    not even ``None``.
    """
    if trial is None:
        return
    trial_policy.set_trial({"metadata": metadata}, trial)


def session_trial(metadata: Mapping[str, Any] | None) -> int | None:
    """The trial :func:`stamp_session_trial` put on a flat session-metadata dict."""
    if not isinstance(metadata, Mapping):
        return None
    return trial_policy.trial_of_entry({"metadata": metadata})
