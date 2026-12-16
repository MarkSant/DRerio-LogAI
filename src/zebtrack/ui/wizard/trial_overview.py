"""What the wizard shows about trials (TASK-089, stage S2).

The lab records the same animal several times a day (``GC1-1.mp4``, ``GC1-2.mp4``,
``GC1-3.mp4``). A project may declare that with a *trial pattern*; this module turns the
scanned videos, the detected design and that pattern into what the user must check
BEFORE the project exists:

* the trial each video yields (a per-file preview),
* the videos the pattern MISSED — they fall to trial 1 (``resolve_entry_trial``), which is
  worth saying out loud rather than silently,
* the cells (group, day, subject, trial) that hold more than one video — the app warns,
  it never renumbers (``trial_policy.duplicate_cells``),
* the trials each subject has on each day.

Pure module: no Tk, no I/O. Every rule it applies lives in ``trial_policy``; the wizard
only decides how to show the answer. The pattern is read through ``trial_policy`` like
every other trial key (the single-source guard rejects a literal read of
``"trial_pattern"``), and a project WITHOUT a trial pattern gets ``None`` here and no key
anywhere — the wizard of such a project is byte-for-byte the one of today.
"""

from __future__ import annotations

import copy
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from zebtrack.core.services import trial_policy
from zebtrack.i18n import _

log = structlog.get_logger()

__all__ = [
    "TrialOverview",
    "TrialRow",
    "build_trial_overview",
    "format_duplicate_lines",
    "format_missed_lines",
    "format_trials_summary",
    "format_unanchored_lines",
    "format_undetected_lines",
    "trial_pattern_of",
    "trials_declared",
    "with_trial_pattern",
]

#: Detected-design placeholder for a field the file did not yield.
_NOT_DETECTED = "-"

#: How many file names a warning lists before it says "and N more".
_LISTED_PATHS = 5


def _project_view(patterns: Mapping[str, Any] | None) -> dict[str, Any]:
    """The slice of ``project_data`` ``trial_policy`` reads, built from the wizard's patterns."""
    return {"_wizard_metadata": {"custom_regex_patterns": dict(patterns or {})}}


def trial_pattern_of(patterns: Mapping[str, Any] | None) -> str | None:
    """The trial pattern stored in the wizard's ``custom_regex_patterns``, or ``None``.

    Blank, absent, non-text and invalid patterns are all ``None`` (``trial_policy`` warns
    once about an invalid one); the dialog reports the error to the user as they type.
    """
    return trial_policy.trial_pattern(_project_view(patterns))


def with_trial_pattern(patterns: Mapping[str, Any] | None, text: str | None) -> dict[str, Any]:
    """A copy of ``patterns`` carrying ``text`` as its trial pattern.

    A blank ``text`` REMOVES the key: a project with no trials never gets the key, not
    even as ``None`` (CONTRACTS §2.1).
    """
    result = dict(patterns or {})
    cleaned = (text or "").strip()
    if cleaned:
        result[trial_policy.TRIAL_PATTERN_KEY] = cleaned
    else:
        result.pop(trial_policy.TRIAL_PATTERN_KEY, None)
    return result


def trials_declared(wizard_data: Mapping[str, Any] | None) -> bool:
    """Whether the project the wizard is describing has trials.

    True with a trial pattern (pre-recorded) or a ``trials_per_day`` above one (live): the
    same rule ``trial_policy.trials_enabled`` applies to a saved project, read over the
    wizard's data.
    """
    if not isinstance(wizard_data, Mapping):
        return False
    view = dict(wizard_data)
    view["_wizard_metadata"] = {
        "custom_regex_patterns": dict(wizard_data.get("custom_regex_patterns") or {})
    }
    return trial_policy.trials_enabled(view)


@dataclass(frozen=True)
class TrialRow:
    """One scanned video as the preview shows it."""

    path: str
    group: str
    day: str
    subject: str
    #: What the pattern extracted; ``None`` when it missed this path.
    trial: int | None
    #: The trial the project will use: ``trial``, or ``1`` when the pattern missed.
    effective_trial: int
    #: True when this video shares its (group, day, subject, trial) cell with another.
    duplicate: bool

    @property
    def defaulted(self) -> bool:
        return self.trial is None

    @property
    def display_path(self) -> str:
        """``folder/name.mp4``: enough to tell two same-named files apart."""
        parts = Path(self.path).parts
        return "/".join(parts[-2:]) if len(parts) > 1 else self.path


@dataclass(frozen=True)
class TrialOverview:
    """The trials of the videos the wizard scanned."""

    pattern: str
    rows: tuple[TrialRow, ...]
    #: Paths the pattern did not match (they are trial 1 by default), in scan order.
    missed: tuple[str, ...]
    #: ``(group, day, subject, trial) -> paths`` for every cell holding more than one video.
    #: ``(group_key, day_key, subject_key, trial) -> paths`` for every cell holding more than
    #: one video: the policy's NORMALISED labels (``Dia_1`` for ``Day01``), so two spellings
    #: of one day are one cell.
    duplicates: Mapping[tuple[str, str, str, int], tuple[str, ...]] = field(default_factory=dict)
    #: The labels the user knows (``GC``, ``Day01``, ``S01``) for each cell of ``duplicates``,
    #: taken from its first video: what the warning shows.
    duplicate_labels: Mapping[tuple[str, str, str, int], tuple[str, str, str]] = field(
        default_factory=dict
    )
    #: Paths of the videos with no group, day OR subject: they have no cell, so no duplicate
    #: check, and the report counts each as its own animal.
    undetected: tuple[str, ...] = ()

    @property
    def video_count(self) -> int:
        return len(self.rows)

    @property
    def trial_counts(self) -> dict[int, int]:
        """Videos per effective trial, in trial order."""
        counts: dict[int, int] = {}
        for row in self.rows:
            counts[row.effective_trial] = counts.get(row.effective_trial, 0) + 1
        return dict(sorted(counts.items()))

    def trials_by_cell(self) -> dict[tuple[str, str], dict[str, tuple[int, ...]]]:
        """``(group, day) -> {subject: sorted trials}`` over the videos with a full design."""
        cells: dict[tuple[str, str], dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
        for row in self.rows:
            if _NOT_DETECTED in (row.group, row.day, row.subject):
                continue
            cells[(row.group, row.day)][row.subject].add(row.effective_trial)
        return {
            cell: {subject: tuple(sorted(trials)) for subject, trials in sorted(subjects.items())}
            for cell, subjects in sorted(cells.items())
        }


def _enriched_entries(
    scanned_videos: Iterable[Mapping[str, Any]],
    detected_design: Mapping[str, Any] | None,
    patterns: Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]], tuple[str, ...]]:
    """The scanned videos as project creation will store them, and the paths the trial missed.

    Runs the SAME two steps ``ProjectWorkflowService._prepare_project_input`` runs, on
    copies: the design enrichment (only when a design was detected) and the trial
    enrichment. Nothing here re-implements them: a hand-written partial copy showed
    ``-`` for the group, day and subject of every file whose design did not come from
    ``subject_mappings`` (folder detection, or a custom regex that missed the file), while
    the created project fell back to ``_extract_group/_day/_subject``.
    """
    # Imported here: the workflow service is a core module that itself reaches into the
    # wizard lazily, and a top-level import would make this module the first link of that
    # cycle.
    from zebtrack.core.project.project_workflow_service import ProjectWorkflowService

    design = dict(detected_design) if detected_design else None
    custom_patterns = dict(patterns or {})
    entries = [copy.deepcopy(dict(video)) for video in scanned_videos]
    if entries and design:
        entries = ProjectWorkflowService.enrich_videos_with_design_metadata(
            entries, design, custom_patterns, design.get("group_display_names")
        )
    missed = tuple(ProjectWorkflowService.enrich_videos_with_trials(entries, custom_patterns))
    return entries, missed


def _design_value(entry: Mapping[str, Any], key: str) -> str:
    """The group/day/subject the project stores for ``entry`` (root key, then ``metadata``)."""
    metadata = entry.get("metadata")
    value = entry.get(key) or (metadata.get(key) if isinstance(metadata, Mapping) else None)
    return str(value or _NOT_DETECTED)


def build_trial_overview(
    scanned_videos: Iterable[Mapping[str, Any]] | None,
    detected_design: Mapping[str, Any] | None,
    patterns: Mapping[str, Any] | None,
) -> TrialOverview | None:
    """The trial preview of the scanned videos, or ``None`` when no trial pattern is set.

    The group, day, subject and trial of each video come from the two enrichment steps
    project creation runs (``_enrich_videos_with_design_metadata`` and
    ``_enrich_videos_with_trials``), applied to COPIES of the scanned videos, so what the
    user sees is what the project will store. The duplicate cells come from
    ``trial_policy.duplicate_cells`` over the same copies.
    """
    pattern = trial_pattern_of(patterns)
    if pattern is None:
        return None

    entries, missed = _enriched_entries(scanned_videos or [], detected_design, patterns)

    view = _project_view(patterns)
    duplicates = {
        cell: tuple(paths) for cell, paths in trial_policy.duplicate_cells(entries, view).items()
    }
    duplicated_paths = {path for paths in duplicates.values() for path in paths}

    rows = tuple(
        TrialRow(
            path=str(entry.get("path") or ""),
            group=_design_value(entry, "group"),
            day=_design_value(entry, "day"),
            subject=_design_value(entry, "subject"),
            trial=trial_policy.trial_of_entry(entry),
            effective_trial=trial_policy.resolve_entry_trial(entry, view) or 1,
            duplicate=str(entry.get("path") or "") in duplicated_paths,
        )
        for entry in entries
    )
    by_path = {row.path: row for row in rows}
    labels = {
        cell: (
            by_path[paths[0]].group,
            by_path[paths[0]].day,
            by_path[paths[0]].subject,
        )
        for cell, paths in duplicates.items()
    }
    undetected = tuple(
        row.path for row in rows if _NOT_DETECTED in (row.group, row.day, row.subject)
    )
    return TrialOverview(
        pattern=pattern,
        rows=rows,
        missed=missed,
        duplicates=duplicates,
        duplicate_labels=labels,
        undetected=undetected,
    )


def _listed(paths: Iterable[str]) -> str:
    """At most ``_LISTED_PATHS`` file names, then "and N more"."""
    names = [Path(p).name or p for p in paths]
    shown = ", ".join(names[:_LISTED_PATHS])
    extra = len(names) - _LISTED_PATHS
    if extra > 0:
        shown += _(", and {count} more").format(count=extra)
    return shown


def format_missed_lines(overview: TrialOverview) -> list[str]:
    """The warning for the videos the trial pattern did not match (empty when none)."""
    if not overview.missed:
        return []
    return [
        _(
            "⚠ The trial pattern matched no trial in {count} video(s); they count as trial 1:"
        ).format(count=len(overview.missed)),
        f"    {_listed(overview.missed)}",
    ]


def format_duplicate_lines(overview: TrialOverview) -> list[str]:
    """One warning per cell holding more than one video (empty when none).

    The app never renumbers: the user fixes the file names or the pattern.
    """
    if not overview.duplicates:
        return []
    lines = [
        _(
            "⚠ {count} cell(s) hold more than one video. Nothing is renumbered: "
            "fix the file names or the trial pattern."
        ).format(count=len(overview.duplicates))
    ]
    for cell, paths in sorted(overview.duplicates.items()):
        trial = cell[3]
        group, day, subject = overview.duplicate_labels.get(cell, cell[:3])
        lines.append(
            _("    • {group} · {day} · {subject} · trial {trial}: {paths}").format(
                group=group or _NOT_DETECTED,
                day=day or _NOT_DETECTED,
                subject=subject or _NOT_DETECTED,
                trial=trial,
                paths=_listed(paths),
            )
        )
    return lines


def format_undetected_lines(overview: TrialOverview) -> list[str]:
    """The warning for the videos whose group, day or subject was not detected.

    A trial belongs to an animal on a day: without all three the video has no cell, so it
    gets no duplicate check and the report counts it as its own animal. Said out loud
    here, because nothing else on screen would show it.
    """
    if not overview.undetected:
        return []
    return [
        _(
            "⚠ {count} video(s) have no group, day or subject detected, so their trials "
            "cannot be tied to an animal: they get no duplicate check and the report counts "
            "each as its own animal:"
        ).format(count=len(overview.undetected)),
        f"    {_listed(overview.undetected)}",
    ]


def _number_in(text: str) -> int | None:
    """The last run of digits in ``text`` (``S01`` -> 1, ``Day03`` -> 3), or ``None``."""
    found = re.findall(r"\d+", text)
    return int(found[-1]) if found else None


def format_unanchored_lines(overview: TrialOverview) -> list[str]:
    """A hint when an unanchored pattern seems to read the day or the subject as the trial.

    The pattern is searched on the WHOLE path, so one without an end anchor (``(\\d+)``,
    ``-(\\d+)``) takes the first digits it finds, wherever they are. That is wrong silently
    when those digits are the subject's or the day's. The sign: the extracted trial equals the
    number in the video's own subject or day for most of the videos it matched (at least two,
    so one coincidence never speaks). A pattern ending in ``$`` is anchored and never flagged.
    """
    if "$" in overview.pattern:
        return []
    matched = [row for row in overview.rows if row.trial is not None]
    coincide = 0
    for row in matched:
        owned = {_number_in(row.subject), _number_in(row.day)} - {None}
        if row.trial in owned:
            coincide += 1
    if coincide < 2 or coincide * 2 < len(matched):
        return []
    return [
        _(
            "⚠ The trial pattern is not anchored and equals the day or subject number in "
            "{count} of {total} video(s): it may be reading those digits. Anchor it on the "
            "extension, e.g. {example}"
        ).format(count=coincide, total=len(matched), example=r"-(\d+)\.\w+$")
    ]


def _trial_range(trials: Iterable[int]) -> str:
    ordered = sorted(set(trials))
    if not ordered:
        return _NOT_DETECTED
    if len(ordered) == 1:
        return str(ordered[0])
    if ordered == list(range(ordered[0], ordered[-1] + 1)):
        return f"{ordered[0]}–{ordered[-1]}"
    return ", ".join(str(t) for t in ordered)


def format_trials_summary(overview: TrialOverview) -> list[str]:
    """Summary lines for the detection and confirmation steps: counts, then trials per subject.

    For every (group, day) the subjects that lack a trial the others have are named, so
    a missing recording shows up before the analysis does.
    """
    counts = ", ".join(
        _("trial {trial}: {count}").format(trial=trial, count=count)
        for trial, count in overview.trial_counts.items()
    )
    lines = [
        _("  • Trial pattern: {pattern}").format(pattern=overview.pattern),
        _("  • Videos by trial — {counts}").format(counts=counts or _NOT_DETECTED),
    ]
    for (group, day), subjects in overview.trials_by_cell().items():
        every_trial = sorted({t for trials in subjects.values() for t in trials})
        lines.append(
            _("  • {group} · {day}: {subjects} subject(s), trials {trials}").format(
                group=group,
                day=day,
                subjects=len(subjects),
                trials=_trial_range(every_trial),
            )
        )
        for subject, trials in subjects.items():
            if list(trials) != every_trial:
                lines.append(
                    _("      ⚠ {subject} has only trial(s) {trials}").format(
                        subject=subject, trials=_trial_range(trials)
                    )
                )
    return lines
