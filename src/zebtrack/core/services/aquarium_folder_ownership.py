"""Whose files are these? The one rule for an aquarium's shared results folder.

A multi-aquarium project writes each aquarium's results to the project's
``Grupo/Dia/Sujeito[/Tentativa_N]`` folder of the aquarium's DESIGN, and that
design comes from the zones, not from the video (INVENTORY B7). Reused zones, or
"apply to all", send two videos to one folder. Three places must then agree on
what is THIS video's and what is another video's:

* the sequential processing path, which refuses an aquarium whose folder holds
  another video's results (``SequentialProcessingCoordinator``);
* removing a video or an aquarium's data, which must delete only what is the
  video's own (``AssetManager``);
* relocating the folders after the user assigns subjects, which must never move
  into a folder that holds another video's results nor overwrite a file
  (``MultiAquariumCoordinator``).

The rule is the NAME. Every per-video writer names its file
``<prefix><stem>_aq<N>[<suffix>].<ext>`` (the worker's ``experiment_id`` is
``<stem>_aq<N>``; the parallel recorder uses ``<stem>_aquarium_<N>``), where
``<prefix>`` is one of :data:`PER_VIDEO_PREFIXES` and ``<suffix>`` is one of the
few the writers really produce (:data:`KNOWN_SUFFIXES`); a file written next to
them with no prefix (``<stem>_aq<N>_summary.xlsx``) counts too, and so does the
per-aquarium report ``4_Relatorio_<stem>_aq<N>_<group>_<subject>_Dia<d>``. NOTHING
else may follow ``_aq<N>``: ``VID_aq1_aq1`` is video ``VID_aq1``'s first aquarium,
never an extra of video ``VID``. A file that does not carry the stem, like the
legacy aquarium report ``4_Relatorio_<group>_<subject>_Dia<N>``, cannot be
attributed to a video: it is never "own". Callers keep it, and say so.

Pure functions over names and folders: no I/O except listing a folder, no
translated text (the callers phrase what they tell the user).
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

#: Windows file names are case-insensitive: the own-video name rule then ignores
#: case too, agreeing with the ``normcase`` path comparison beside it.
CASE_INSENSITIVE_NAMES = os.name == "nt"

#: Prefix of every trajectory file; a trajectory is what proves a video's results
#: are in a folder.
TRAJECTORY_PREFIX = "3_CoordMovimento"

#: The filename prefixes a per-video output carries (persistence contract: never
#: translated). ``2_ZonasROI_`` is what older versions wrote for the ROIs.
PER_VIDEO_PREFIXES: tuple[str, ...] = (
    "1_ProcessingArea_",
    "2_AreasOfInterest_",
    "2_ZonasROI_",
    "3_CoordMovimento_",
    "3b_Mascaras_",
    "3c_Objetos_",
    "4_Relatorio_",
    "5_ClosedLoop_",
    "6_FrameLedger_",
    "7_AnalysisWindow_",
)


#: What a writer may put between ``_aq<N>`` and the extension. Anything else after
#: ``_aq<N>`` is another video's name (``VID`` vs ``VID_aq1``), never this one's.
KNOWN_SUFFIXES: tuple[str, ...] = ("_summary", "_report", "_anchor")

_EXTENSION = r"\.[A-Za-z0-9]+"
_KNOWN_TAIL = "(?:" + "|".join(KNOWN_SUFFIXES) + ")?" + _EXTENSION
#: ``4_Relatorio_<stem>_aq<N>_<group>_<subject>_Dia<d>[_Tentativa<t>].<ext>``.
_REPORT_TAIL = rf"_.+_Dia\d+(?:_Tentativa\d+)?{_EXTENSION}"
_REPORT_PREFIX = "4_Relatorio_"


def entry_stems(entry: dict[str, Any]) -> tuple[str, ...]:
    """The names, besides the video's file stem, an entry's outputs can carry.

    The ``experiment_id`` names the files when it is not the file stem. A
    production entry keeps it in ``metadata``; a top-level one is read too.
    """
    metadata = entry.get("metadata")
    found = [entry.get("experiment_id")]
    if isinstance(metadata, dict):
        found.append(metadata.get("experiment_id"))
    return tuple(dict.fromkeys(str(name) for name in found if name))


def _flags(case_insensitive: bool | None) -> int:
    ignore = CASE_INSENSITIVE_NAMES if case_insensitive is None else case_insensitive
    return re.IGNORECASE if ignore else 0


def own_video_trajectory(
    video_path: Path | str, *, case_insensitive: bool | None = None
) -> re.Pattern[str]:
    """The name of a trajectory THIS video wrote, whichever aquarium:
    ``3_CoordMovimento_<stem>_aq<N>.parquet`` (use with ``fullmatch``)."""
    stem = re.escape(Path(str(video_path)).stem)
    return re.compile(rf"{TRAJECTORY_PREFIX}_{stem}_aq\d+\.parquet", _flags(case_insensitive))


def own_video_output(
    video_path: Path | str,
    *,
    aquarium_id: int | None = None,
    case_insensitive: bool | None = None,
    extra_stems: Iterable[str] = (),
) -> re.Pattern[str]:
    """The name of ANY output THIS video wrote in an aquarium folder (``fullmatch``).

    ``[<prefix>]<stem>_aq<N>[<known suffix>].<ext>``, the per-aquarium report
    ``4_Relatorio_<stem>_aq<N>_<group>_<subject>_Dia<d>[_Tentativa<t>].<ext>``, or
    the parallel recorder's ``<stem>_aquarium_<N>``. With ``aquarium_id`` only that
    aquarium's outputs (``N == aquarium_id + 1``) match: two aquariums of one video that share a
    design share the folder, and removing one must not take the other's files.
    The bare ``<prefix><stem>.<ext>`` an older layout wrote counts too, so a
    folder that is entirely the video's own is never mistaken for a shared one.

    ``extra_stems`` are other names the same video's outputs carry: the entry's
    ``experiment_id`` names the files when it is not the file stem. Blank and
    repeated names are ignored.
    """
    names = dict.fromkeys(
        name for name in (Path(str(video_path)).stem, *extra_stems) if name and name.strip()
    )
    stem = "(?:" + "|".join(re.escape(name) for name in names) + ")"
    prefixes = "|".join(re.escape(prefix) for prefix in PER_VIDEO_PREFIXES)
    report = re.escape(_REPORT_PREFIX)
    if aquarium_id is None:
        which = r"(?:_aq\d+|_aquarium_\d+)"
        # The bare ``<stem>.ext`` of an older layout takes an extension only:
        # ``<stem>_x.parquet`` is another video.
        bare = rf"|{_EXTENSION}"
    else:
        number = aquarium_id + 1
        which = rf"(?:_aq{number}|_aquarium_{number})"
        bare = ""
    return re.compile(
        rf"(?:{prefixes})?{stem}(?:{which}{_KNOWN_TAIL}{bare})|{report}{stem}{which}{_REPORT_TAIL}",
        _flags(case_insensitive),
    )


def foreign_trajectories(folder: Path | str, own: re.Pattern[str]) -> list[str]:
    """Sorted trajectory names in ``folder`` that ``own`` does not claim.

    Empty for a missing folder. An unreadable folder raises ``OSError``: it cannot
    be told free, and each caller decides what that means.
    """
    path = Path(str(folder))
    if not path.is_dir():
        return []
    return sorted(
        entry.name
        for entry in path.iterdir()
        if entry.name.startswith(TRAJECTORY_PREFIX)
        and entry.name.endswith(".parquet")
        and not own.fullmatch(entry.name)
    )


def _same_folder(path: object, folder: Path) -> bool:
    return bool(path) and os.path.normcase(os.path.abspath(str(path))) == (
        os.path.normcase(os.path.abspath(str(folder)))
    )


def other_videos_in_folder(
    folder: Path | str, video_path: Path | str, entries: Iterable[dict[str, Any]]
) -> list[str]:
    """File names of the OTHER registered videos that record their results in ``folder``.

    Catches what the trajectory scan cannot: a homonym of another day (its
    trajectory has this video's own name) and a video whose results are
    registered here but not written yet.
    """
    path = Path(str(folder))
    own_video = os.path.normcase(os.path.abspath(str(video_path)))
    found: list[str] = []
    for other in entries or []:
        other_path = str(other.get("path") or "")
        if not other_path or os.path.normcase(os.path.abspath(other_path)) == own_video:
            continue
        outputs = other.get("multi_aquarium_outputs") or {}
        folders = [out.get("results_dir") for out in outputs.values() if isinstance(out, dict)]
        if _same_folder(other.get("results_dir"), path) or any(
            _same_folder(each, path) for each in folders
        ):
            found.append(os.path.basename(other_path))
    return found


def foreign_results(
    folder: Path | str,
    video_path: Path | str,
    entries: Iterable[dict[str, Any]],
    *,
    own: re.Pattern[str] | None = None,
) -> list[str]:
    """What another video keeps in ``folder``; empty = the folder is free for this video.

    The foreign trajectories (sorted) followed by the other registered videos'
    file names. ``own`` is the name rule that says what is this video's; it
    defaults to every output of the video, whichever aquarium.
    """
    pattern = own if own is not None else own_video_output(video_path)
    return [
        *foreign_trajectories(folder, pattern),
        *other_videos_in_folder(folder, video_path, entries),
    ]


def split_by_ownership(folder: Path | str, own: re.Pattern[str]) -> tuple[list[Path], list[Path]]:
    """``(own files, everything else)`` in the TOP level of ``folder``.

    Sub-folders and any file ``own`` does not claim go to the second list: they
    cannot be attributed to this video, so they are kept.
    """
    path = Path(str(folder))
    mine: list[Path] = []
    others: list[Path] = []
    for entry in sorted(path.iterdir(), key=lambda item: item.name):
        if entry.is_file() and own.fullmatch(entry.name):
            mine.append(entry)
        else:
            others.append(entry)
    return mine, others
