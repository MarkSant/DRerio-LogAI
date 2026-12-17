"""Which trial a live recording is, for BOTH live start paths (TASK-089, CONTRACTS §4).

A live project can declare ``trials_per_day`` (``trial_policy``): the same subject is
recorded several times on one day, each session in its own
``Grupo_X/Dia_YY/Sujeito_ZZ/Tentativa_N/live_<ts>/`` folder. Two code paths start a
live recording (the Progress grid's ``LiveCameraSessionCoordinator`` and the legacy
``RecordingSessionCoordinator``); this module is the one rule both apply, so they
never disagree about the trial a session belongs to.

The rule, in order:

1. a project without trials has no trial: ``None``, and nothing downstream changes;
2. a trial the caller chose explicitly is recorded as given, WITHOUT scanning the
   project folder (recording a trial again is allowed: it writes a new ``live_<ts>`` in
   the same ``Tentativa_N``; the UI asks before replacing a recorded trial). An
   explicit trial that is not a trial of this project (unparseable, or above
   ``trials_per_day``) is REFUSED (``INVALID_TRIAL``), never replaced by a guess:
   ``Tentativa_5`` in a 3-trial project would be counted by nothing;
3. otherwise the next trial the cell still lacks (``trial_policy.next_trial``), over
   the trials recorded on disk (:func:`completed_trials_for`) plus the trials started
   in this run whose session folder still exists (:func:`note_trial_started`, so a
   second start within the first flush does not get the same trial);
4. no explicit trial and every trial recorded: REFUSED (``CELL_COMPLETE``), since
   guessing which trial to record again would silently replace a good recording in
   every statistic (the most recent video of a cell wins);
5. no explicit trial and a folder of the project could not be read: REFUSED
   (``UNREADABLE``). "Nothing recorded" would answer trial 1 and silently replace it.

The cell is matched with ``trial_policy``'s keys, so ``"01"``, ``"1"`` and ``1`` are
one subject and ``"Dia_1"`` and ``1`` are one day.

No UI of its own; the translated refusal texts live here so both start paths show the
same words.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import structlog

from zebtrack.core.services import trial_policy, trial_view
from zebtrack.i18n import _

log = structlog.get_logger()

__all__ = [
    "LiveTrialChoice",
    "TrialRefusal",
    "TrialScan",
    "cell_complete_message",
    "completed_trials_for",
    "done_trials_of_cell",
    "forget_started_trials",
    "live_experiment_id",
    "note_trial_started",
    "recorded_trials_label",
    "recording_trial_status",
    "refusal_message",
    "refusal_title",
    "replace_confirmation",
    "replace_trial_question",
    "resolve_live_trial",
    "session_trial",
    "stamp_session_trial",
    "trial_folder_unavailable_message",
    "trial_recorded_state",
    "trials_declaration_corrupt_message",
    "trials_declaration_lost",
]

#: The attribute of the project manager that keeps the trials started in this run.
_STARTED_ATTR = "_live_trials_started"


@dataclass(frozen=True)
class TrialScan:
    """The trials recorded on disk, and which cells a folder failure hides."""

    #: ``(day, group, subject, trial)`` of every trial with a session.
    done: frozenset[tuple[Any, Any, Any, Any]]
    #: False when a folder raised ``OSError``: ``done`` may be missing trials.
    readable: bool = True
    #: Where the unreadable folders are, as ``(group, day, subject)`` PREFIXES: ``()``
    #: the project root, ``(group,)`` a group folder, ``(group, day)`` a day folder,
    #: ``(group, day, subject)`` that cell or anything inside it. Empty while
    #: ``readable`` is False means "somewhere": every cell is unknown.
    unknown_cells: frozenset[tuple[Any, ...]] = frozenset()
    #: The unreadable folders themselves, for the log and the message.
    unreadable_paths: frozenset[str] = frozenset()

    def knows_cell(self, *, day: object, group: object, subject: object) -> bool:
        """Whether ``done`` is complete for one cell (TASK-089 S5, review round 2).

        A cell is unknown only when an unreadable folder is the cell's own
        ``Grupo/Dia/Sujeito`` folder, one of its ancestors or something inside it:
        OneDrive locking ``Grupo_B/Dia_01`` says nothing about ``Grupo_A``.
        """
        if self.readable:
            return True
        if not self.unknown_cells:
            return False
        cell = (
            trial_policy.group_key(group),
            trial_policy.day_key(day),
            trial_policy.subject_key(subject),
        )
        for prefix in self.unknown_cells:
            normalised = tuple(
                key(value)
                for key, value in zip(
                    (trial_policy.group_key, trial_policy.day_key, trial_policy.subject_key),
                    prefix,
                    strict=False,
                )
            )
            if cell[: len(normalised)] == normalised:
                return False
        return True


class TrialRefusal(StrEnum):
    """Why a live start was refused before recording anything."""

    CELL_COMPLETE = "cell_complete"
    UNREADABLE = "unreadable"
    INVALID_TRIAL = "invalid_trial"


@dataclass(frozen=True)
class LiveTrialChoice:
    """The trial a live start resolved to."""

    #: The trial to record; ``None`` in a project without trials (or a refused start).
    trial: int | None
    #: True when the trial is the suggestion (no explicit trial was given).
    suggested: bool = False
    #: Set when the start must not record at all.
    refusal: TrialRefusal | None = None


def done_trials_of_cell(
    completed_trials: Iterable[tuple[Any, Any, Any, Any]],
    *,
    day: object,
    group: object,
    subject: object,
) -> set[int]:
    """The trials of one ``(day, group, subject)`` cell present in ``completed_trials``."""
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


def _as_scan(
    completed: TrialScan | Callable[[], TrialScan] | Iterable[tuple[Any, Any, Any, Any]],
) -> TrialScan:
    if isinstance(completed, TrialScan):
        return completed
    if callable(completed):
        return completed()
    return TrialScan(frozenset(completed))


def resolve_live_trial(
    project_data: Mapping[str, Any] | None,
    completed: TrialScan | Callable[[], TrialScan] | Iterable[tuple[Any, Any, Any, Any]],
    *,
    day: object,
    group: object,
    subject: object,
    explicit: object = None,
) -> LiveTrialChoice:
    """The trial a live start records (the module docstring's rule).

    ``completed`` is read only when the trial must be suggested; pass a callable
    (``lambda: completed_trials_for(...)``) so an explicit trial never walks the
    project folder (on the Tk thread, between the Arduino's code 1 and the start).
    """
    count = trial_policy.trials_per_day(project_data)
    if count is None:
        if explicit is not None:
            log.info("live_trial.explicit_ignored_without_trials", explicit=repr(explicit))
        return LiveTrialChoice(trial=None)
    if explicit is not None:
        chosen = trial_policy.parse_trial(explicit)
        if chosen is not None and chosen <= count:
            return LiveTrialChoice(trial=chosen)
        log.warning("live_trial.explicit_trial.invalid", value=repr(explicit), trials_per_day=count)
        return LiveTrialChoice(trial=None, refusal=TrialRefusal.INVALID_TRIAL)
    scan = _as_scan(completed)
    if not scan.knows_cell(day=day, group=group, subject=subject):
        log.warning(
            "live_trial.completed_trials.unreadable_refused",
            day=str(day),
            group=str(group),
            subject=str(subject),
        )
        return LiveTrialChoice(trial=None, refusal=TrialRefusal.UNREADABLE)
    done = done_trials_of_cell(scan.done, day=day, group=group, subject=subject)
    suggestion = trial_policy.next_trial(done, count)
    if suggestion is None:
        log.warning(
            "live_trial.cell_complete",
            day=str(day),
            group=str(group),
            subject=str(subject),
            trials_per_day=count,
        )
        return LiveTrialChoice(trial=None, refusal=TrialRefusal.CELL_COMPLETE)
    return LiveTrialChoice(trial=suggestion, suggested=True)


def _started_registry(project_manager: object) -> dict[str, dict[tuple[Any, ...], str]]:
    registry = getattr(project_manager, _STARTED_ATTR, None)
    if not isinstance(registry, dict):
        registry = {}
        try:
            setattr(project_manager, _STARTED_ATTR, registry)
        except (AttributeError, TypeError):
            log.debug("live_trial.started_registry.unavailable")
    return registry


def note_trial_started(
    project_manager: object,
    *,
    day: object,
    group: object,
    subject: object,
    trial: int | None,
    session_folder: Path | str | None,
) -> None:
    """Remember that ``trial`` of a cell started recording into ``session_folder``.

    Until the session's trajectory reaches the disk (its first flush) the folder scan
    does not see the trial; this keeps a second automatic start of the same cell from
    getting the same trial. The trial counts only while ``session_folder`` exists and
    is not cancelled, so a discarded session frees its trial again, and only until the
    session stops (:func:`forget_started_trials`).
    """
    if trial is None or not session_folder:
        return
    project_path = str(getattr(project_manager, "project_path", "") or "")
    started = _started_registry(project_manager).setdefault(project_path, {})
    started[(day, group, subject, trial)] = str(session_folder)


def forget_started_trials(project_manager: object) -> None:
    """A live session stopped: its trial no longer counts as in progress.

    From then on the folder scan alone decides: the trial is done only if its
    trajectory reached the disk. A session that wrote nothing frees its trial at once
    instead of holding it "done" until the app restarts (S5 review round 2). One
    camera records one session at a time, so a stop ends every entry of the project.
    """
    project_path = str(getattr(project_manager, "project_path", "") or "")
    registry = getattr(project_manager, _STARTED_ATTR, None)
    if isinstance(registry, dict) and registry.pop(project_path, None):
        log.debug("live_trial.started_trials.forgotten", project=project_path)


def _trials_in_progress(project_manager: object) -> set[tuple[Any, ...]]:
    project_path = str(getattr(project_manager, "project_path", "") or "")
    started = _started_registry(project_manager).get(project_path) or {}
    alive: set[tuple[Any, ...]] = set()
    for key, folder in started.items():
        path = Path(folder)
        if path.is_dir() and not (path / ".cancelled").exists():
            alive.add(key)
    return alive


def completed_trials_for(
    project_manager: object, project_data: Mapping[str, Any] | None
) -> TrialScan:
    """The recorded trials a suggestion counts, from the project manager's scan.

    A project without ``trials_per_day`` answers an empty scan without touching the
    disk, so its start path is exactly the one it always was. A folder that could not
    be read makes the scan ``readable=False``: never "nothing recorded".
    """
    if trial_policy.trials_per_day(project_data) is None:
        return TrialScan(frozenset())
    scan_fn = getattr(project_manager, "scan_completed_trials", None)
    get_completed = getattr(project_manager, "get_completed_trials", None)
    try:
        scan = scan_fn() if callable(scan_fn) else None
        if not isinstance(scan, TrialScan):
            # A manager with only the set-valued scan (no readability to report).
            if not callable(get_completed):
                return TrialScan(frozenset())
            scan = TrialScan(frozenset(get_completed()))
    except OSError as exc:
        log.warning("live_trial.completed_trials.unreadable", error=str(exc))
        return TrialScan(frozenset(), readable=False)
    in_progress = _trials_in_progress(project_manager)
    if in_progress:
        scan = dataclasses.replace(scan, done=scan.done | frozenset(in_progress))
    return scan


def trial_recorded_state(
    scan: TrialScan, *, day: object, group: object, subject: object, trial: int
) -> bool | None:
    """Whether ``trial`` of the cell is recorded; ``None`` when the scan could not tell."""
    if trial in done_trials_of_cell(scan.done, day=day, group=group, subject=subject):
        return True
    return None if not scan.knows_cell(day=day, group=group, subject=subject) else False


def cell_complete_message(day: object, group: object, subject: object) -> str:
    """Why a start without a trial was refused: every trial of the cell is recorded."""
    return _(
        "Every trial of Animal {subject} ({group}, day {day}) is already recorded.\n\n"
        "To record one again, open the block in the Progress grid and use "
        "'Redo trial…' to choose which trial: the new recording replaces that "
        "trial's earlier one in the reports."
    ).format(subject=subject, group=group, day=day)


def refusal_title(refusal: TrialRefusal) -> str:
    """The title of a refused start's error."""
    if refusal is TrialRefusal.CELL_COMPLETE:
        return _("Every trial is recorded")
    if refusal is TrialRefusal.UNREADABLE:
        return _("Recorded trials could not be read")
    return _("Invalid trial")


def refusal_message(
    refusal: TrialRefusal,
    *,
    day: object,
    group: object,
    subject: object,
    explicit: object = None,
    trials_per_day: int | None = None,
) -> str:
    """The text of a refused start's error (nothing was recorded)."""
    if refusal is TrialRefusal.CELL_COMPLETE:
        return cell_complete_message(day, group, subject)
    if refusal is TrialRefusal.UNREADABLE:
        return _(
            "Could not read which trials of Animal {subject} ({group}, day {day}) are "
            "already recorded: part of the project folder is unavailable (for example "
            "a OneDrive file that is not on this computer).\n\n"
            "Nothing was recorded. Choose the trial yourself: open this block in the "
            "Progress grid and use 'Redo trial…' on the animal's row, or pick the "
            "trial in the recording dialog's trial list. Or make the folder available "
            "and try again."
        ).format(subject=subject, group=group, day=day)
    return _(
        "'{trial}' is not a trial of this project: each animal has trials 1 to {count} "
        "per day.\n\nNothing was recorded. Choose a trial between 1 and {count}."
    ).format(trial=explicit, count=trials_per_day if trials_per_day is not None else "?")


def replace_trial_question(subject: object, trial: int, *, recorded: bool | None = True) -> str:
    """The confirmation before recording a trial that is (or may be) already recorded.

    ``recorded=None``: the project folder could not be read, so whether the trial is
    recorded is unknown; the question says so instead of claiming it.
    """
    if recorded is None:
        return _(
            "Could not read whether {trial} of Animal {subject} is already recorded.\n\n"
            "If it is, the new recording replaces that trial's earlier one in the "
            "reports; the earlier one stays on disk.\n\nRecord {trial}?"
        ).format(trial=trial_view.trial_title(trial), subject=subject)
    return _(
        "{trial} of Animal {subject} is already recorded.\n\n"
        "The new recording replaces that trial's earlier one in the reports; the "
        "earlier one stays on disk.\n\nRecord it again?"
    ).format(trial=trial_view.trial_title(trial), subject=subject)


def replace_confirmation(
    project_manager: object,
    project_data: Mapping[str, Any] | None,
    *,
    day: object,
    group: object,
    subject: object,
    trial: int | None,
) -> str | None:
    """The question to ask before an EXPLICIT trial is recorded; ``None`` = just start.

    Every UI path that sends an explicit trial asks this first (TASK-089 S5), except
    "Redo trial…", whose own dialog is that question. A trial that is not recorded
    needs no question; one that is recorded, or whose state could not be read, does.
    The coordinator's replays (zones, Arduino) never ask: the UI asked before arming.
    """
    if trial is None or trial_policy.trials_per_day(project_data) is None:
        return None
    scan = completed_trials_for(project_manager, project_data)
    recorded = trial_recorded_state(scan, day=day, group=group, subject=subject, trial=trial)
    if recorded is False:
        return None
    return replace_trial_question(subject, trial, recorded=recorded)


def recorded_trials_label(trial: int, recorded: bool) -> str:
    """A trial in the recording dialog's list: ``2`` or ``2 (recorded — replaces)``."""
    if not recorded:
        return str(trial)
    return _("{trial} (recorded — replaces)").format(trial=trial)


def trial_folder_unavailable_message(subject: object, trial: int, error: object) -> str:
    """Why a trial session did not start: its ``Tentativa_N`` folder could not be made."""
    return _(
        "The folder of {trial} of Animal {subject} could not be prepared ({error}).\n\n"
        "Nothing was recorded: a trial session is never saved outside its trial "
        "folder, where nothing would count it."
    ).format(trial=trial_view.trial_title(trial), subject=subject, error=error)


def trials_declaration_lost(
    project_manager: object, project_data: Mapping[str, Any] | None
) -> bool:
    """True when ``trials_per_day`` is unreadable but the project has trial folders.

    ``trial_policy.trials_per_day`` turns a corrupt value into "no trials", so the
    session would silently go outside the ``Tentativa_N/`` folders the rest of the
    project uses (TASK-089 S5). Scans the folder only in that rare case.
    """
    if not trial_policy.trials_per_day_is_corrupt(project_data):
        return False
    scan_fn = getattr(project_manager, "scan_completed_trials", None)
    if not callable(scan_fn):
        return False
    try:
        scan = scan_fn()
    except OSError:
        return False
    if not isinstance(scan, TrialScan) or not scan.done:
        return False
    log.warning("live_trial.trials_per_day_corrupt_with_trial_folders")
    return True


def trials_declaration_corrupt_message() -> str:
    """The warning when ``trials_per_day`` is unreadable but trial folders exist."""
    return _(
        "This project's 'trials per day' setting is unreadable, so trials are OFF "
        "for this recording, but the project already has recorded trial folders "
        "(Tentativa_N).\n\n"
        "This session is saved WITHOUT a trial, outside the trial folders. Fix the "
        "setting in the project file before recording more trials."
    )


def recording_trial_status(trial: int) -> str:
    """The status line of a trial session that is starting (``Recording Trial 2…``)."""
    return _("Recording {trial}…").format(trial=trial_view.trial_title(trial))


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
