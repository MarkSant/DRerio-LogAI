"""When a video was recorded: the clock of "the most recent video wins" (TASK-089).

A trials project may hold two videos of the same (group, day, subject, trial) cell:
a retake. ``trial_policy.latest_per_cell`` keeps the most recent one, and this
module is the only place that decides what "recent" means. In order of trust:

1. ``ledger``: the capture instant of a live session's first frame, ``t0_wall`` of
   ``6_FrameLedger_<base>_anchor.json`` beside the video (the anchor named after
   the video, or the folder's only anchor; another video's anchor is never used).
2. ``session_folder``: the timestamp in a live session's folder name,
   ``live_<YYYYmmdd_HHMMSS>`` (inside a project) or ``<id>_<YYYYmmdd_HHMMSS>``
   directly under ``live_analysis_sessions`` (the legacy layout). Local time, as
   the session wrote it.
3. ``file_time``: the video file's modification time, for a pre-recorded file.

A video with none of them (the file is gone) has no time: ``None``. The three
source tokens are a contract with the report's Notes; never translate them here.
Reads the disk; everything degrades to the next source, never raises.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Literal

import structlog

log = structlog.get_logger()

__all__ = ["Recency", "RecencySource", "video_recorded_at"]

RecencySource = Literal["ledger", "session_folder", "file_time"]

#: The folder of a live session without a design (``live_output_paths``).
_LIVE_SESSIONS_FOLDER: Final = "live_analysis_sessions"
_LIVE_FOLDER = re.compile(r"^live_(\d{8}_\d{6})$")
_LEGACY_FOLDER = re.compile(r"_(\d{8}_\d{6})$")
_STAMP_FORMAT: Final = "%Y%m%d_%H%M%S"
_ANCHOR_SUFFIX: Final = "_anchor.json"
_ANCHOR_PREFIX: Final = "6_FrameLedger_"


@dataclass(frozen=True)
class Recency:
    """When a video was recorded (seconds since the epoch) and how that is known."""

    at: float
    source: RecencySource


def _anchor_time(anchor: Path) -> float | None:
    try:
        loaded = json.loads(anchor.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("video_recency.anchor.unreadable", path=str(anchor))
        return None
    value = loaded.get("t0_wall") if isinstance(loaded, dict) else None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    # json reads NaN and Infinity; a NaN compares false both ways, so it would let
    # the order of the videos pick the most recent one. Not a time: next source.
    return float(value) if math.isfinite(value) else None


def _ledger_time(video: Path) -> float | None:
    folder = video.parent
    own = folder / f"{_ANCHOR_PREFIX}{video.stem}{_ANCHOR_SUFFIX}"
    try:
        has_own = own.is_file()
    except OSError:  # unreadable folder: this clock is unknown, never an error
        log.warning("video_recency.anchor.unreachable", path=str(own))
        return None
    if has_own:
        return _anchor_time(own)
    try:
        anchors = sorted(folder.glob(f"{_ANCHOR_PREFIX}*{_ANCHOR_SUFFIX}"))
    except OSError:
        return None
    # The folder's ONLY anchor is the session's; with several, none is this video's.
    return _anchor_time(anchors[0]) if len(anchors) == 1 else None


def _folder_time(video: Path) -> float | None:
    folder = video.parent
    match = _LIVE_FOLDER.match(folder.name)
    if match is None and folder.parent.name == _LIVE_SESSIONS_FOLDER:
        match = _LEGACY_FOLDER.search(folder.name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), _STAMP_FORMAT).timestamp()
    except (ValueError, OSError, OverflowError):
        # A stamp the platform cannot convert (Windows raises OSError for 1900)
        # leaves the folder undated; the file time still answers.
        return None


def video_recorded_at(path: str | os.PathLike[str]) -> Recency | None:
    """When ``path`` was recorded, by the most trusted source available; else ``None``.

    Never raises: a source that cannot be read gives way to the next one.
    """
    if not str(path):
        return None
    video = Path(path)
    ledger = _ledger_time(video)
    if ledger is not None:
        return Recency(at=ledger, source="ledger")
    folder = _folder_time(video)
    if folder is not None:
        return Recency(at=folder, source="session_folder")
    try:
        return Recency(at=os.path.getmtime(video), source="file_time")
    except OSError:
        return None
