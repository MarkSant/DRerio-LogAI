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

``summary_window_outdated`` is the only place that compares them; the summary
call sites record with ``record_summary_window`` and the unified report asks.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import TYPE_CHECKING, Any

from zebtrack.core.conditions import spec_hash

if TYPE_CHECKING:
    from zebtrack.analysis.analysis_window_service import WindowResolution
    from zebtrack.core.conditions import WindowSpec

#: Key on a video entry (or an aquarium output) holding the ``spec_hash`` of the
#: window its summary was computed with. Persisted in the project file: never
#: translated. Absent when the summary was computed without a window.
SUMMARY_WINDOW_KEY = "summary_window"


def record_summary_window(
    target: MutableMapping[str, Any], window: WindowResolution | None
) -> None:
    """Mark ``target`` with the window its summary was just computed with.

    Call it only once the summary file is written: a failed export must leave
    the mark of the file still on disk, so the unified report tries again.
    """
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
