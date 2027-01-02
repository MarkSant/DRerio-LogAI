"""The analysis window a per-video summary was computed with: one rule (ADR-011).

The unified report aggregates the ``*_summary.parquet`` files already on disk.
A summary's metrics are restricted to the analysis window the project held when
it was written, so once the researcher saves another window (the Barnes preset
re-applied with new thresholds, say), every summary on disk measures the OLD
window. Reusing them gives a report whose status bar says the window was saved
and whose numbers ignore it.

The record is a mark on the summary's owner, a video entry or an aquarium
output, as ``summary_space`` and ``summary_distance_units`` are. It is never a
summary column (that would change the summary schema) and never the
``7_AnalysisWindow_`` artifact: that file is the window's cache, shared by every
path that resolves a window. It survives a window being removed (no analysis
reads or rewrites it then, and it keeps the live session's ``online`` section
and ``external_events``), and its write may fail without failing the analysis.
Its ``spec_hash`` therefore says which spec last resolved a window on that
trajectory, not which window the summary was measured with.

- a summary computed with a window carries that window's ``spec_hash``;
- a summary computed without one carries no key, so a project that never had a
  window keeps entries identical byte for byte;
- the summary is outdated when the two differ: another window, a removed one,
  or an unmarked summary of a project that has one (written before this rule,
  so regenerated once).

A setting the metrics use and the window's hash does not hold (the ROI rule, the
smoothing, the Barnes trial ceiling) has no record of its own. Changing one calls
``mark_summaries_outdated``, which writes ``SUMMARY_OF_OLD_SETTINGS`` as the mark:
no window hashes to it, so the summary is outdated until it is written again.

``summary_window_outdated`` is the only place that compares them; the summary
call sites record with ``record_summary_window`` and the unified report asks.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from typing import TYPE_CHECKING, Any

from zebtrack.analysis.summary_zones import SUMMARY_ZONES_KEY
from zebtrack.core.conditions import spec_hash

if TYPE_CHECKING:
    from zebtrack.analysis.analysis_window_service import WindowResolution
    from zebtrack.core.conditions import WindowSpec

#: Key on a video entry (or an aquarium output) holding the ``spec_hash`` of the
#: window its summary was computed with. Persisted in the project file: never
#: translated. Absent when the summary was computed without a window.
SUMMARY_WINDOW_KEY = "summary_window"

#: Mark of a summary measured before a metric setting changed. Persisted in the
#: project file: never translated.
SUMMARY_OF_OLD_SETTINGS = "settings_changed"

#: ``(owner, its previous mark)`` of each marked summary.
SummaryMarks = list[tuple[MutableMapping[str, Any], dict[str, Any]]]


def record_summary_window(
    target: MutableMapping[str, Any], window: WindowResolution | None
) -> None:
    """Mark ``target`` with the window its summary was just computed with.

    Call it only once the summary file is written: a failed export must leave
    the mark of the file still on disk, so the unified report tries again. The new
    file was also measured with the zones of now, so that mark goes too.
    """
    target.pop(SUMMARY_ZONES_KEY, None)
    if window is None:
        target.pop(SUMMARY_WINDOW_KEY, None)
    else:
        target[SUMMARY_WINDOW_KEY] = window.spec_hash


def summary_window_outdated(target: object, spec: WindowSpec | None) -> bool:
    """``True`` when ``target``'s summary was computed with another window than ``spec``.

    ``spec`` is the window the summary would be computed with now
    (``resolve_window_spec``); ``None`` means the whole recording.
    """
    recorded = target.get(SUMMARY_WINDOW_KEY) if isinstance(target, dict) else None
    current = None if spec is None else spec_hash(spec)
    return recorded != current


def mark_summaries_outdated(project_data: Mapping[str, Any], *, aquariums: bool) -> SummaryMarks:
    """Mark the summaries of every video: a setting their metrics use has changed.

    The owner of a multi-aquarium video's summaries is each aquarium output, never
    the entry: ``record_summary_window`` would not clear a mark left there.

    Args:
        project_data: The project, changed in place.
        aquariums: Whether the setting also changes the metrics of multi-aquarium videos.

    Returns:
        What :func:`restore_summary_marks` needs to undo it.
    """
    undo: SummaryMarks = []
    for batch in project_data.get("batches") or []:
        for entry in batch.get("videos") or []:
            outputs = entry.get("multi_aquarium_outputs")
            owners = [entry]
            if outputs:
                owners = [o for o in outputs.values() if isinstance(o, dict)] if aquariums else []
            for owner in owners:
                previous = {k: owner[k] for k in (SUMMARY_WINDOW_KEY,) if k in owner}
                undo.append((owner, previous))
                owner[SUMMARY_WINDOW_KEY] = SUMMARY_OF_OLD_SETTINGS
    return undo


def restore_summary_marks(undo: SummaryMarks) -> None:
    """Put back the marks ``mark_summaries_outdated`` replaced (the save failed)."""
    for owner, previous in undo:
        owner.pop(SUMMARY_WINDOW_KEY, None)
        owner.update(previous)
