"""The arena and ROIs a per-video summary was measured with: one rule.

The unified report aggregates the ``*_summary.parquet`` files already on disk.
Redrawing the arena or the ROIs of a video changes every distance, speed and ROI
metric of that summary, and nothing recorded it: the report went on reading numbers
measured on the old drawing (an arena twice as wide kept twice the distance).

The record is a key on the summary's owner, a video entry or an aquarium output, as
``summary_window`` and ``summary_space`` are. It exists only while the zones differ
from the ones the summary was measured with:

- ``ZoneManager.recording_zone_change`` writes the fingerprint of the OLD zones when
  a save or a removal changes them, and only on an owner that has a summary;
- drawing the old zones again removes it, and so does writing the summary again
  (``record_summary_window``). A project whose zones never change after its summaries
  keeps its entries identical byte for byte;
- the summary is outdated when the key is there and the zones of now differ from it.
  The comparison is made again at report time, so code that puts ``zones_by_video``
  back by itself (a refused Barnes layout) needs no undo.

A summary whose arena was redrawn before this rule existed carries no key and cannot
be told apart; only exporting the summaries again updates it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

#: Key on a video entry (or an aquarium output) holding the fingerprint of the zones
#: its summary was measured with. Persisted in the project file: never translated.
SUMMARY_ZONES_KEY = "summary_zones"


def zones_fingerprint(
    polygon: Iterable[Any] | None,
    roi_polygons: Iterable[Any] | None,
    roi_names: Iterable[Any] | None,
) -> str:
    """A short hash of what the metrics read from a drawing.

    Colours, group, subject and metadata are left out: no metric reads them. Points
    are compared as floats, so ``40`` and ``40.0`` are the same drawing. A point that
    is not a pair of numbers hashes as its text: saving zones must never fail here.
    """

    def points(outline: Iterable[Any] | None) -> Any:
        listed = list(outline or [])
        try:
            return [[float(value) for value in point] for point in listed]
        except (TypeError, ValueError):
            return repr(listed)

    drawing = [
        points(polygon),
        [points(outline) for outline in roi_polygons or []],
        [str(name) for name in roi_names or []],
    ]
    return hashlib.sha256(json.dumps(drawing).encode()).hexdigest()[:16]


def summary_zones_outdated(owner: Mapping[str, Any], current: str) -> bool:
    """``True`` when ``owner``'s summary was measured with other zones than ``current``."""
    return owner.get(SUMMARY_ZONES_KEY, current) != current
