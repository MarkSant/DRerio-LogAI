"""Zone management module for DRerio LogAI projects.

Handles all zone-related operations including:
- Arena polygon management
- ROI (Region of Interest) management
- Zone data serialization/deserialization
- Zone data persistence and retrieval
- Zone parquet file operations

This module was extracted from ProjectManager during Phase 2 refactoring
to reduce the God Object pattern and improve maintainability.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import structlog

from zebtrack.analysis.summary_zones import (
    SUMMARY_ZONES_KEY,
    summary_zones_outdated,
    zones_fingerprint,
)
from zebtrack.core.detection import AquariumData, MultiAquariumZoneData, ZoneData
from zebtrack.i18n import _

log = structlog.get_logger()

# A Processing & Reports row id (``group_<g>_day_<d>_subject_<s>_video_<path>``),
# possibly behind the folder ``normalize_path`` prefixed it with.
_TREE_ROW_KEY_RE = re.compile(r"(?:^|/)group_[^/]*_day_[^/]*_subject_[^/]*_video_")


class ZoneManager:
    """Manages zone-related operations for DRerio LogAI projects.

    Responsibilities:
    - Serializing/deserializing ZoneData objects
    - Storing and retrieving zone data per video
    - Managing active zone video state
    - Copying zone data between videos
    - Loading zones from parquet files
    - Updating video entry zone flags

    This class operates on project_data dictionaries and maintains
    minimal state for active zone video tracking.
    """

    def __init__(self):
        """Initialize ZoneManager with tracking state."""
        self._active_zone_video: str | None = None
        self._last_zone_source_video: str | None = None

    @staticmethod
    def normalize_video_path(path: Path | str | None) -> str | None:
        """Normalize a video path for consistent comparison."""
        from zebtrack.core.project.video_manager import VideoManager

        return VideoManager.normalize_path(path)

    @staticmethod
    def ensure_zone_structures(project_data: dict) -> None:
        """Ensure zone-related structures exist in project data.

        Args:
            project_data: The project data dictionary to modify
        """
        if "detection_zones" not in project_data:
            project_data["detection_zones"] = {}
        if "zones_by_video" not in project_data:
            project_data["zones_by_video"] = {}
        if "roi_templates" not in project_data or not isinstance(
            project_data.get("roi_templates"), list
        ):
            project_data["roi_templates"] = []

    @staticmethod
    def is_tree_row_zone_key(key: str) -> bool:
        """Return whether a ``zones_by_video`` key is a Processing & Reports row id.

        Those rows are named ``group_<g>_day_<d>_subject_<s>_video_<path>``. Until the
        tree published video paths, selecting a row made that id the active zone
        video, and the zones got stored under it — a key no video ever looks up.
        The keys are normalized paths, so the id survives with the project folder
        prefixed (``<cwd>/group_..._video_<path>``).
        """
        return _TREE_ROW_KEY_RE.search(str(key).replace("\\", "/")) is not None

    @staticmethod
    def drop_tree_row_zone_keys(project_data: dict) -> list[str]:
        """Remove the ``zones_by_video`` entries keyed by a tree row id; return the keys."""
        zones_map = project_data.get("zones_by_video")
        if not isinstance(zones_map, dict):
            return []
        bogus = [key for key in zones_map if ZoneManager.is_tree_row_zone_key(key)]
        for key in bogus:
            del zones_map[key]
        return bogus

    @staticmethod
    def zone_data_to_dict(zone_data: ZoneData | None) -> dict:
        """Serialize ZoneData into a JSON-friendly dictionary.

        Args:
            zone_data: ZoneData object to serialize

        Returns:
            Dictionary with serialized zone data
        """
        if not zone_data:
            return {
                "polygon": [],
                "roi_polygons": [],
                "roi_names": [],
                "roi_colors": [],
                "metadata": {},
            }

        serialized = {
            "polygon": [list(point) for point in (zone_data.polygon or [])],
            "roi_polygons": [
                [list(point) for point in polygon] for polygon in (zone_data.roi_polygons or [])
            ],
            "roi_names": list(zone_data.roi_names or []),
            "roi_colors": [list(color) for color in (zone_data.roi_colors or [])],
            "metadata": dict(getattr(zone_data, "metadata", {}) or {}),
        }
        return serialized

    @staticmethod
    def zone_data_from_dict(data: dict | None) -> ZoneData:
        """Deserialize zone data stored in JSON back into ZoneData.

        Args:
            data: Dictionary with zone data

        Returns:
            ZoneData object
        """
        if not data:
            return ZoneData()

        polygon = [list(point) for point in data.get("polygon", [])]
        roi_polygons = []
        for polygon_points in data.get("roi_polygons", []):
            roi_polygons.append([list(point) for point in polygon_points])

        roi_names = list(data.get("roi_names", []))
        roi_colors = [tuple(color) for color in data.get("roi_colors", [])]
        metadata = dict(data.get("metadata", {}) or {})

        return ZoneData(
            polygon=polygon,
            roi_polygons=roi_polygons,
            roi_names=roi_names,
            roi_colors=roi_colors,
            metadata=metadata,
        )

    def resolve_zone_entry(
        self, project_data: dict, video_path: Path | str | None
    ) -> tuple[str | None, dict | None]:
        """Locate a stored zone entry matching the provided video path.

        Args:
            project_data: The project data dictionary to search
            video_path: Video path to look up

        Returns:
            Tuple of (key, zone_data_dict) where key is the storage key
            and zone_data_dict is the stored data, or (None, None) if not found
        """
        if not video_path:
            return None, None
        video_path = Path(video_path) if isinstance(video_path, str) else video_path

        self.ensure_zone_structures(project_data)
        zones_map = project_data.get("zones_by_video", {})
        normalized = self.normalize_video_path(video_path)

        if normalized and normalized in zones_map:
            return normalized, zones_map[normalized]

        video_path_str = str(video_path)
        if video_path_str in zones_map:
            return video_path_str, zones_map[video_path_str]

        if normalized:
            for key, value in zones_map.items():
                if self.normalize_video_path(key) == normalized:
                    return key, value

        return normalized or video_path_str, None

    @staticmethod
    def deduplicate_zone_keys(project_data: dict, preferred_key: str | None) -> None:
        """Remove duplicate zone entries that resolve to the same canonical path.

        Args:
            project_data: The project data dictionary to modify
            preferred_key: The preferred key to keep
        """
        if not preferred_key:
            return

        zones_map = project_data.get("zones_by_video", {})
        normalized = ZoneManager.normalize_video_path(preferred_key)
        if not normalized:
            return

        for key in list(zones_map.keys()):
            if key == preferred_key:
                continue
            if ZoneManager.normalize_video_path(key) == normalized:
                del zones_map[key]

    @staticmethod
    def update_video_zone_flags(
        project_data: dict,
        video_path: Path | str,
        zone_data: ZoneData | MultiAquariumZoneData | None,
    ) -> None:
        """Update has_arena/has_rois flags for a given video entry.

        Args:
            project_data: The project data dictionary to modify
            video_path: Path to the video to update
            zone_data: Zone data to determine flags from
        """
        video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)

        if not project_data or not video_path_str:
            return

        has_arena = False
        has_rois = False

        from zebtrack.core.detection import MultiAquariumZoneData

        if isinstance(zone_data, MultiAquariumZoneData):
            for aq in zone_data.aquariums:
                if aq.polygon:
                    has_arena = True
                if aq.roi_polygons:
                    has_rois = True
        elif zone_data:
            has_arena = bool(zone_data.polygon)
            has_rois = bool(zone_data.roi_polygons)

        normalized_target = ZoneManager.normalize_video_path(video_path_str)
        log.info(
            "zone_manager.update_flags.debug",
            target=normalized_target,
            has_arena=has_arena,
            has_rois=has_rois,
            is_multi=isinstance(zone_data, MultiAquariumZoneData),
        )

        root_videos = project_data.get("videos")
        log.info(
            "zone_manager.update_flags.debug_keys",
            root_videos_keys=list(root_videos.keys())
            if isinstance(root_videos, dict)
            else "list/none",
            batch_count=len(project_data.get("batches", [])),
        )

        # Strategy 1: Search in root 'videos' (Single Video Mode or Legacy)
        if root_videos:
            # If dict (id -> entry) using values
            iterator = root_videos.values() if isinstance(root_videos, dict) else root_videos
            for video in iterator:
                candidate_path = video.get("path")
                if not candidate_path:
                    continue
                if ZoneManager.normalize_video_path(candidate_path) == normalized_target:
                    video["has_arena"] = has_arena
                    video["has_rois"] = has_rois
                    video["zones_finalized"] = False  # Re-open for edit logic
                    log.info(
                        "zone_manager.update_flags.updated_root",
                        video=candidate_path,
                        has_arena=has_arena,
                    )
                    return

        # Strategy 2: Search in batches (Standard Project)
        for batch in project_data.get("batches", []):
            for video in batch.get("videos", []):
                candidate_path = video.get("path")
                if not candidate_path:
                    continue
                if ZoneManager.normalize_video_path(candidate_path) == normalized_target:
                    video["has_arena"] = has_arena
                    video["has_rois"] = has_rois
                    video["zones_finalized"] = False
                    log.info(
                        "zone_manager.update_flags.updated_batch",
                        video=candidate_path,
                        has_arena=has_arena,
                    )
                    return

        # If we reached here, no match found.
        batches = project_data.get("batches", [])

        # Strategy 3: Live Projects - Save flags directly in project root
        # Live projects don't have video entries since videos don't exist yet
        # Check this BEFORE the single-video mode check
        project_type = project_data.get("project_type")
        if project_type == "live":
            project_data["has_arena"] = has_arena
            project_data["has_rois"] = has_rois
            log.info(
                "zone_manager.update_flags.updated_live_project",
                project_type=project_type,
                has_arena=has_arena,
                has_rois=has_rois,
            )
            return

        # Check if project is empty (Single Video Mode) to avoid noise
        if not root_videos and not batches:
            log.debug("zone_manager.update_flags.single_video_mode_skip", target=normalized_target)
            return

        log.warning(
            "zone_manager.update_flags.no_match_found",
            target=normalized_target,
            hint="Video has zone data but is not registered in project batches. "
            "This may cause 'video not in project' errors during processing.",
        )

    def refresh_last_zone_source(
        self, project_data: dict, removed_path: Path | str | None = None
    ) -> None:
        """Refresh cache for last zone source video when data changes.

        Args:
            project_data: The project data dictionary
            removed_path: Optional path that was removed
        """
        if removed_path is not None:
            removed_path = Path(removed_path) if isinstance(removed_path, str) else removed_path
        zones_map = project_data.get("zones_by_video", {})

        if removed_path and self._last_zone_source_video:
            normalized_removed = self.normalize_video_path(removed_path)
            if normalized_removed:
                current_normalized = self.normalize_video_path(self._last_zone_source_video)
                if current_normalized == normalized_removed:
                    self._last_zone_source_video = None

        if self._last_zone_source_video:
            normalized_last = self.normalize_video_path(self._last_zone_source_video)
            for key in zones_map.keys():
                if self.normalize_video_path(key) == normalized_last:
                    self._last_zone_source_video = key
                    return
            self._last_zone_source_video = None

        # Pick the most recently inserted entry in zones_by_video
        if zones_map:
            self._last_zone_source_video = next(reversed(zones_map.keys()))
        else:
            self._last_zone_source_video = None

    def reset_active_context(self) -> None:
        """Forget which video's zones are active.

        ``_active_zone_video`` and ``_last_zone_source_video`` are INSTANCE
        state, so they outlive ``ProjectManager.load_project`` — which swaps
        ``project_path`` and ``project_data`` but never touches the zone
        manager. Opening a project therefore inherited the pointer left by
        whatever ran before it, most damagingly an ad-hoc single-video session:
        ``get_active_zone_video()`` still named that video, and
        ``ProjectLifecycleCoordinator`` fed its zones straight into
        ``DetectorService.configure_zones`` for the newly opened project.

        A project that was just opened has no active video by definition, so the
        correct value is None — the first selection sets it again.
        """
        self._active_zone_video = None
        self._last_zone_source_video = None

    def set_active_zone_video(self, project_data: dict, video_path: Path | str | None) -> None:
        """Set the video whose zones should be considered active in memory.

        Args:
            project_data: The project data dictionary to modify
            video_path: Path to the video to set as active, or None to clear
        """
        self.ensure_zone_structures(project_data)

        if video_path is None:
            self._active_zone_video = None
            return

        video_path = Path(video_path) if isinstance(video_path, str) else video_path
        normalized_path = self.normalize_video_path(video_path)
        key, stored = self.resolve_zone_entry(project_data, video_path)
        zones_map = project_data.get("zones_by_video", {})
        preferred_key = normalized_path or key or str(video_path)

        if stored:
            zone_copy = self.zone_data_from_dict(stored)
            project_data["detection_zones"] = self.zone_data_to_dict(zone_copy)

            if key and key != preferred_key:
                zones_map[preferred_key] = stored
                del zones_map[key]
            elif preferred_key not in zones_map:
                zones_map[preferred_key] = stored

            self.deduplicate_zone_keys(project_data, preferred_key)
            self._last_zone_source_video = preferred_key
        else:
            project_data["detection_zones"] = self.zone_data_to_dict(ZoneData())
            self.deduplicate_zone_keys(project_data, preferred_key)

        self._active_zone_video = preferred_key

    def get_active_zone_video(self) -> str | None:
        """Return the currently active video for zone operations.

        Returns:
            Path to active video or None
        """
        return self._active_zone_video

    def get_last_zone_video(self, project_data: dict, exclude: str | None = None) -> str | None:
        """Return the last video that had zones saved, excluding optional target.

        Args:
            project_data: The project data dictionary
            exclude: Optional video path to exclude from results

        Returns:
            Path to last zone video or None
        """
        zones_map = project_data.get("zones_by_video", {})
        normalized_exclude = self.normalize_video_path(exclude) if exclude else None

        if self._last_zone_source_video:
            normalized_last = self.normalize_video_path(self._last_zone_source_video)
            if normalized_last and normalized_last != normalized_exclude:
                for key in zones_map.keys():
                    if self.normalize_video_path(key) == normalized_last:
                        return key

        for path in reversed(list(zones_map.keys())):
            if self.normalize_video_path(path) != normalized_exclude:
                return path

        return None

    def has_zone_data(self, project_data: dict, video_path: Path | str | None) -> bool:
        """Check whether the given video currently stores arena or ROI data.

        Args:
            project_data: The project data dictionary
            video_path: Video path to check

        Returns:
            True if video has zone data, False otherwise
        """
        if not video_path:
            return False

        video_path = Path(video_path) if isinstance(video_path, str) else video_path
        self.ensure_zone_structures(project_data)
        _key, stored = self.resolve_zone_entry(project_data, video_path)

        if not stored:
            return False

        zone_data = self.zone_data_from_dict(stored)
        return bool(zone_data.polygon or zone_data.roi_polygons)

    @staticmethod
    def roi_names_in_project(project_data: Mapping[str, Any]) -> list[str]:
        """Every ROI name the project defines, in order of first appearance.

        Reads the global zones (``detection_zones``), every video's own zones
        (``zones_by_video``) and every aquarium of every multi-aquarium video
        (``multi_aquarium_zones``). The global entry alone is not enough: a
        pre-recorded project keeps its ROIs per video and no longer mirrors them
        into ``detection_zones`` (:meth:`should_mirror_to_global`), so it would
        report none. Read-only — unlike :meth:`ensure_zone_structures`, it never
        adds keys — and malformed entries are skipped rather than raised.
        """
        entries: list[Any] = [project_data.get("detection_zones")]
        for key in ("zones_by_video", "multi_aquarium_zones"):
            stored = project_data.get(key)
            if isinstance(stored, Mapping):
                entries.extend(stored.values())

        names: list[str] = []

        def collect(entry: Any) -> None:
            if not isinstance(entry, Mapping):
                return
            for raw in entry.get("roi_names") or ():
                name = str(raw)
                if name.strip() and name not in names:
                    names.append(name)

        for entry in entries:
            collect(entry)
            if isinstance(entry, Mapping):
                for aquarium in entry.get("aquariums") or ():
                    collect(aquarium)
        return names

    @staticmethod
    def should_mirror_to_global(project_data: dict, target_video: Path | str | None) -> bool:
        """Whether saving zones for *target_video* also rewrites ``detection_zones``.

        ``detection_zones`` is the project-wide default that
        ``get_zone_data(fallback_to_global=True)`` serves to any video without
        zones of its own. Mirroring EVERY per-video save into it is what turns
        one video's arena into every other video's arena: draw (or import) an
        arena for video A, open video B, and B silently inherits A's geometry —
        the analysis then runs, and reports, against the wrong region.

        Who genuinely needs the mirror:

        - **A save with no target video.** That call *is* the global save; there
          is nothing else for it to write.
        - **Live projects.** One camera, one arena, defined once for the whole
          project. Zones live under the ``live_camera_reference_frame.png`` key
          while the recorded ``.mp4`` files have no key at all, so the global is
          the only place several readers can find them — see
          ``ZoneContextService``, ``ValidationManager`` (planned-session
          placeholders) and ``MultiAquariumCoordinator.save_manual_arena``.
          Removing the mirror here would make a live project forget its
          calibration.
        - **Anything with no declared project type.** The single-video workflow
          and the ad-hoc live flow (``is_live_like = live or not has_project``)
          run with an empty ``project_data``. They have always relied on the
          mirror and are not what this rule is aimed at, so they keep the legacy
          behaviour rather than being silently changed.

        Only a project that positively declares itself non-live — ``batch`` or
        ``pre-recorded`` — is excluded, which is exactly the case where zones are
        per video. ``ZoneEditor.is_awaiting_video_selection`` already documents
        the same asymmetry from the UI side.
        """
        if not target_video:
            return True

        project_type = project_data.get("project_type")
        if not isinstance(project_type, str) or not project_type.strip():
            return True

        return project_type.strip().lower() == "live"

    # ------------------------------------------------------------------
    # Summaries measured on the previous zones
    # ------------------------------------------------------------------

    @staticmethod
    def _recorded_zones(entry: dict, path: Path | str) -> ZoneData:
        """The zones saved in the video's own results folder; empty when there are none.

        A live recording has no zones of its own in the project: they are in the files
        the session wrote beside its trajectory.
        """
        folder = ZoneManager._results_folder(entry, path)
        found = {
            kind: next(iter(sorted(folder.glob(pattern))), None)
            for kind, pattern in (
                ("arena", "1_ProcessingArea_*.parquet"),
                ("rois", "2_AreasOfInterest_*.parquet"),
            )
        }
        if not any(found.values()):
            return ZoneData()
        recorded = ZoneManager.load_zones_from_parquet(
            {"path": path, "parquet_files": {k: str(v) if v else None for k, v in found.items()}}
        )
        return recorded or ZoneData()

    @staticmethod
    def _results_folder(entry: dict, path: Path | str) -> Path:
        """Where the video's results are: recorded folder, trajectory's, else the video's."""
        from zebtrack.core.project.output_registration_manager import resolve_entry_results_dir

        return resolve_entry_results_dir(
            path, entry, resolve_results_directory_fn=lambda **_kwargs: Path(path).parent
        )

    def _summary_owners(
        self, project_data: dict, video_path: Path | str | None
    ) -> list[tuple[dict, str]]:
        """``(owner, fingerprint of its zones now)`` of each summary of the video.

        The owner is the video entry, or each aquarium output of a multi-aquarium
        video. The zones are the ones a summary would be measured with now: the
        video's own, else the ones recorded in its results folder. Never the global
        ``detection_zones``: the summary path activates the video first, which empties
        the global of a video without zones of its own (``set_active_zone_video``), so
        a new global arena changes no summary.
        """
        from zebtrack.core.project.video_manager import VideoManager

        path = str(video_path) if video_path else ""
        entry = VideoManager.find_video_entry(project_data, path=path) if path else None
        if entry is None:
            return []

        outputs = entry.get("multi_aquarium_outputs")
        if outputs:
            multi = self.get_multi_aquarium_zone_data(project_data, path)
            drawn = {str(a.id): a for a in multi.aquariums} if multi else {}
            return [
                (out, self._fingerprint(drawn.get(str(aquarium_id))))
                for aquarium_id, out in outputs.items()
                if isinstance(out, dict)
                and self._aquarium_has_summary(out, self._summary_stem(entry, path), aquarium_id)
            ]

        if not self._has_summary(entry, path):
            return []
        _key, stored = self.resolve_zone_entry(project_data, path)
        zones = self.zone_data_from_dict(stored)
        if not (zones.polygon or zones.roi_polygons):
            zones = self._recorded_zones(entry, path)
        return [(entry, self._fingerprint(zones))]

    @staticmethod
    def _has_summary(entry: dict, path: Path | str) -> bool:
        """The entry registers a summary, or one is where the unified report looks for it."""
        if (entry.get("parquet_files") or {}).get("summary"):
            return True
        name = f"{ZoneManager._summary_stem(entry, path)}_summary.parquet"
        video_folder = Path(path).parent
        folders = (ZoneManager._results_folder(entry, path), video_folder, video_folder.parent)
        return any((folder / name).exists() for folder in folders)

    @staticmethod
    def _summary_stem(entry: dict, path: Path | str) -> str:
        return str(entry.get("experiment_id") or Path(path).stem)

    @staticmethod
    def _aquarium_has_summary(output: dict, stem: str, aquarium_id: Any) -> bool:
        """The aquarium registers a summary, or has one where the unified report looks."""
        if (output.get("parquet_files") or {}).get("summary"):
            return True
        folder = output.get("results_dir")
        if not folder or not str(aquarium_id).isdigit():
            return False
        return (Path(folder) / f"{stem}_aq{int(aquarium_id) + 1}_summary.parquet").exists()

    @staticmethod
    def _fingerprint(zones: ZoneData | AquariumData | None) -> str:
        if zones is None:
            return zones_fingerprint(None, None, None)
        return zones_fingerprint(zones.polygon, zones.roi_polygons, zones.roi_names)

    @contextmanager
    def recording_zone_change(
        self, project_data: dict, video_path: Path | str | None
    ) -> Iterator[None]:
        """Wrap a change of the video's zones: note the summaries it outdates.

        Every writer of ``zones_by_video`` or ``multi_aquarium_zones`` for a real video
        goes through it. The first change records the zones the summary was measured
        with; drawing them again removes the record (``analysis.summary_zones``).
        """
        for owner, measured in self._summary_owners(project_data, video_path):
            owner.setdefault(SUMMARY_ZONES_KEY, measured)
        try:
            yield
        finally:
            for owner, current in self._summary_owners(project_data, video_path):
                if not summary_zones_outdated(owner, current):
                    owner.pop(SUMMARY_ZONES_KEY, None)

    def summaries_of_other_zones(self, project_data: dict, video_path: Path | str) -> bool:
        """Whether a summary of the video was measured with other zones than its own now."""
        return any(
            summary_zones_outdated(owner, current)
            for owner, current in self._summary_owners(project_data, video_path)
        )

    def save_zone_data(
        self,
        project_data: dict,
        zone_data: ZoneData,
        video_path: Path | str | None = None,
        *,
        persist_callback: Callable[[], None] | None = None,
    ) -> None:
        """Persist zone data for the active video and project defaults.

        Args:
            project_data: The project data dictionary to modify
            zone_data: ZoneData to save
            video_path: Optional video path to save for (uses active if None)
            persist_callback: Optional callback to persist project after save
        """
        if video_path is not None:
            video_path = Path(video_path) if isinstance(video_path, str) else video_path
        self.ensure_zone_structures(project_data)

        target_video = video_path if video_path is not None else self._active_zone_video

        # Determine serialization method based on data type
        if hasattr(zone_data, "aquariums"):
            # Multi-Aquarium Data
            # Cast for type checker since we just checked hasattr
            from zebtrack.core.detection import MultiAquariumZoneData

            mq_data = cast(MultiAquariumZoneData, zone_data)
            # Store in dedicated multi-aquarium section if applicable
            self.save_multi_aquarium_zone_data(project_data, target_video or "", mq_data)
            # We return early because save_multi_aquarium_zone_data handles persistence
            if persist_callback:
                persist_callback()
            return

        serialized = self.zone_data_to_dict(zone_data)
        if self.should_mirror_to_global(project_data, target_video):
            project_data["detection_zones"] = serialized

        if target_video:
            normalized = self.normalize_video_path(target_video)
            existing_key, _entry = self.resolve_zone_entry(project_data, target_video)
            # Ensure store_key is always a string (not Path object) for JSON serialization
            store_key = normalized or existing_key or str(Path(target_video).as_posix())

            with self.recording_zone_change(project_data, target_video):
                project_data["zones_by_video"][store_key] = serialized
                self.deduplicate_zone_keys(project_data, store_key)

            self._last_zone_source_video = store_key
            self.update_video_zone_flags(project_data, target_video, zone_data)

        if persist_callback:
            persist_callback()

    def clear_zone_data_for_video(
        self,
        project_data: dict,
        video_path: Path | str,
        *,
        persist_callback: Callable[[], None] | None = None,
    ) -> None:
        """Remove stored zone data for a specific video.

        Args:
            project_data: The project data dictionary to modify
            video_path: Video path to clear zones for
            persist_callback: Optional callback to persist project after clear
        """
        video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)

        self.ensure_zone_structures(project_data)

        key, _entry = self.resolve_zone_entry(project_data, video_path_str)
        if key and key in project_data["zones_by_video"]:
            with self.recording_zone_change(project_data, video_path_str):
                del project_data["zones_by_video"][key]

        normalized_target = self.normalize_video_path(video_path_str)
        if self._active_zone_video and normalized_target == self._active_zone_video:
            project_data["detection_zones"] = self.zone_data_to_dict(ZoneData())

        self.update_video_zone_flags(project_data, video_path_str, None)
        self.refresh_last_zone_source(project_data, removed_path=video_path_str)

        if persist_callback:
            persist_callback()

    def clone_zone_data_from_video(self, project_data: dict, video_path: Path | str) -> ZoneData:
        """Return a deep copy of zone data stored for another video.

        Args:
            project_data: The project data dictionary
            video_path: Video path to clone zones from

        Returns:
            ZoneData object (deep copy)
        """
        video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)

        _key, stored = self.resolve_zone_entry(project_data, video_path_str)
        return self.zone_data_from_dict(stored)

    def get_zone_data(
        self,
        project_data: dict,
        video_path: Path | str | None = None,
        *,
        fallback_to_global: bool = True,
    ) -> ZoneData:
        """Retrieve zone data for a specific video or fallback to project defaults.

        Args:
            project_data: The project data dictionary
            video_path: Optional video path to get zones for (uses active if None)
            fallback_to_global: Whether to fall back to global zones if video has none

        Returns:
            ZoneData object
        """
        if video_path is not None:
            video_path = Path(video_path) if isinstance(video_path, str) else video_path
        self.ensure_zone_structures(project_data)

        target_video = video_path if video_path is not None else self._active_zone_video
        _key, stored = self.resolve_zone_entry(project_data, target_video)

        if stored:
            return self.zone_data_from_dict(stored)

        if target_video and not fallback_to_global:
            return ZoneData()

        return self.zone_data_from_dict(project_data.get("detection_zones"))

    def update_main_polygon(
        self, project_data: dict, points: list, persist_callback: Callable[[], None] | None = None
    ) -> None:
        """Update or define the main polygon in project data.

        Args:
            project_data: The project data dictionary to modify
            points: List of polygon points
            persist_callback: Optional callback to persist project after update
        """
        log.info(
            "zone_manager.polygon.updating",
            points_count=len(points),
            has_project_data=bool(project_data),
        )

        try:
            # Validation
            if not project_data:
                log.error("zone_manager.polygon.no_project_data")
                raise ValueError(_("Project data not initialised"))

            # Get current zone data
            zone_data = self.get_zone_data(project_data)
            log.debug(
                "zone_manager.polygon.zone_data_loaded",
                current_polygon_exists=bool(zone_data.polygon),
                current_roi_count=len(zone_data.roi_polygons),
            )

            # Update polygon
            old_polygon = zone_data.polygon
            zone_data.polygon = points
            log.info(
                "zone_manager.polygon.polygon_updated",
                old_points=len(old_polygon) if old_polygon else 0,
                new_points=len(points),
            )

            # Persist changes
            self.save_zone_data(project_data, zone_data, persist_callback=persist_callback)
            log.debug("zone_manager.polygon.data_structure_updated")

            log.info("zone_manager.polygon.saved_successfully")

        # except Exception justified: polygon update + data mutation — re-raises after logging
        except Exception as e:
            log.error(
                "zone_manager.polygon.update_failed",
                error=str(e),
                error_type=type(e).__name__,
            )
            raise

    @staticmethod
    def load_zones_from_parquet(video_info: dict) -> ZoneData | None:
        """
        Load zone data (arena and ROIs) from existing parquet files.

        Args:
            video_info: Dictionary returned by scan_input_paths containing
                       'parquet_files' with paths to arena and ROI files.

        Returns:
            ZoneData object with loaded zones, or None if loading failed.
        """
        import pandas as pd  # Lazy import to avoid loading pandas during startup

        parquet_files = video_info.get("parquet_files", {})
        arena_path = parquet_files.get("arena")
        rois_path = parquet_files.get("rois")

        if not arena_path and not rois_path:
            log.warning(
                "zone_manager.load_zones.no_files",
                video=video_info.get("path"),
            )
            return None

        zone_data = ZoneData()

        try:
            # Load arena polygon
            if arena_path and os.path.exists(arena_path):
                arena_df = pd.read_parquet(arena_path)
                if not arena_df.empty and "x" in arena_df.columns and "y" in arena_df.columns:
                    polygon_points = arena_df[["x", "y"]].values.tolist()
                    zone_data.polygon = polygon_points
                    log.info(
                        "zone_manager.load_zones.arena_loaded",
                        path=arena_path,
                        points=len(polygon_points),
                    )
                else:
                    log.warning(
                        "zone_manager.load_zones.arena_empty",
                        path=arena_path,
                    )

            # Load ROIs
            if rois_path and os.path.exists(rois_path):
                rois_df = pd.read_parquet(rois_path)
                if not rois_df.empty:
                    required_cols = {"roi_name", "point_index", "x", "y"}
                    if required_cols.issubset(rois_df.columns):
                        # Group by ROI name and reconstruct polygons
                        roi_polygons = []
                        roi_names = []

                        for roi_name in rois_df["roi_name"].unique():
                            roi_df = rois_df[rois_df["roi_name"] == roi_name].sort_values(
                                "point_index"
                            )
                            roi_points = roi_df[["x", "y"]].values.tolist()
                            roi_polygons.append(roi_points)
                            roi_names.append(roi_name)

                        zone_data.roi_polygons = roi_polygons
                        zone_data.roi_names = roi_names

                        # Generate default colors if not provided
                        # (actual colors are not stored in parquet, using defaults)
                        default_colors = [
                            (0, 128, 0),  # Dark Green (was 0, 255, 0)
                            (255, 0, 0),  # Red
                            (0, 0, 255),  # Blue
                            (0, 204, 204),  # Darker Yellow (was 0, 255, 255)
                            (255, 0, 255),  # Magenta
                            (0, 255, 255),  # Cyan
                        ]
                        zone_data.roi_colors = [
                            default_colors[i % len(default_colors)] for i in range(len(roi_names))
                        ]

                        log.info(
                            "zone_manager.load_zones.rois_loaded",
                            path=rois_path,
                            count=len(roi_names),
                            names=roi_names,
                        )
                    else:
                        log.warning(
                            "zone_manager.load_zones.rois_invalid_schema",
                            path=rois_path,
                            columns=list(rois_df.columns),
                        )
                else:
                    log.warning(
                        "zone_manager.load_zones.rois_empty",
                        path=rois_path,
                    )

            return zone_data

        # except Exception justified: pandas parquet zone loading — heterogeneous data errors
        except Exception as e:
            log.error(
                "zone_manager.load_zones.error",
                video=video_info.get("path"),
                error=str(e),
                exc_info=True,
            )
            return None

    # =========================================================================
    # Multi-Aquarium Support Methods (Phase 2)
    # =========================================================================

    @staticmethod
    def multi_aquarium_zone_data_to_dict(data: MultiAquariumZoneData | None) -> dict:
        """Serialize MultiAquariumZoneData into a JSON-friendly dictionary.

        Args:
            data: MultiAquariumZoneData object to serialize

        Returns:
            Dictionary with serialized multi-aquarium zone data
        """
        if not data:
            return {
                "aquariums": [],
                "video_width": 0,
                "video_height": 0,
                "sequential_processing": False,
            }

        aquariums_serialized = []
        for aquarium in data.aquariums:
            aquarium_dict = {
                "id": aquarium.id,
                "polygon": [list(point) for point in (aquarium.polygon or [])],
                "roi_polygons": [
                    [list(point) for point in polygon] for polygon in (aquarium.roi_polygons or [])
                ],
                "roi_names": list(aquarium.roi_names or []),
                "roi_colors": [list(color) for color in (aquarium.roi_colors or [])],
                "group": aquarium.group,
                "subject_id": aquarium.subject_id,
                "day": aquarium.day,
                "roi_mode": aquarium.roi_mode,
                "roi_data": dict(aquarium.roi_data or {}),
            }
            aquariums_serialized.append(aquarium_dict)

        return {
            "aquariums": aquariums_serialized,
            "video_width": data.video_width,
            "video_height": data.video_height,
            "sequential_processing": data.sequential_processing,
        }

    @staticmethod
    def multi_aquarium_zone_data_from_dict(data: dict | None) -> MultiAquariumZoneData:
        """Deserialize multi-aquarium zone data from JSON back into MultiAquariumZoneData.

        Args:
            data: Dictionary with multi-aquarium zone data

        Returns:
            MultiAquariumZoneData object
        """
        if not data:
            return MultiAquariumZoneData()

        aquariums = []
        for aquarium_dict in data.get("aquariums", []):
            polygon = [list(point) for point in aquarium_dict.get("polygon", [])]
            roi_polygons = [
                [list(point) for point in poly] for poly in aquarium_dict.get("roi_polygons", [])
            ]
            roi_names = list(aquarium_dict.get("roi_names", []))
            roi_colors = [tuple(color) for color in aquarium_dict.get("roi_colors", [])]

            aquarium = AquariumData(
                id=aquarium_dict.get("id", 0),
                polygon=polygon,
                roi_polygons=roi_polygons,
                roi_names=roi_names,
                roi_colors=roi_colors,
                group=aquarium_dict.get("group", ""),
                subject_id=aquarium_dict.get("subject_id", ""),
                day=aquarium_dict.get("day", 0),
                roi_mode=aquarium_dict.get("roi_mode", ""),
                roi_data=dict(aquarium_dict.get("roi_data", {}) or {}),
            )
            aquariums.append(aquarium)

        return MultiAquariumZoneData(
            aquariums=aquariums,
            video_width=data.get("video_width", 0),
            video_height=data.get("video_height", 0),
            sequential_processing=data.get("sequential_processing", True),
        )

    def save_multi_aquarium_zone_data(
        self,
        project_data: dict,
        video_path: Path | str,
        data: MultiAquariumZoneData,
        *,
        persist_callback: Callable[[], None] | None = None,
    ) -> bool:
        """Save multi-aquarium zone data for a video.

        Args:
            project_data: The project data dictionary to modify
            video_path: Video path to save zones for
            data: MultiAquariumZoneData to save
            persist_callback: Optional callback to persist project after save

        Returns:
            True if saved successfully, False otherwise
        """
        try:
            video_path = Path(video_path) if isinstance(video_path, str) else video_path
            self.ensure_zone_structures(project_data)

            # Ensure multi_aquarium_zones structure exists
            if "multi_aquarium_zones" not in project_data:
                project_data["multi_aquarium_zones"] = {}

            normalized = self.normalize_video_path(video_path)
            store_key = normalized or str(video_path.as_posix())

            serialized = self.multi_aquarium_zone_data_to_dict(data)
            with self.recording_zone_change(project_data, video_path):
                project_data["multi_aquarium_zones"][store_key] = serialized

                # Also update standard zones_by_video with first aquarium for compatibility
                if data.aquariums:
                    first_aquarium_zone = data.to_zone_data(0)
                    project_data["zones_by_video"][store_key] = self.zone_data_to_dict(
                        first_aquarium_zone
                    )
            if data.aquariums:
                self.update_video_zone_flags(project_data, video_path, data)

            log.info(
                "zone_manager.multi_aquarium.saved",
                video=store_key,
                aquarium_count=len(data.aquariums),
            )

            if persist_callback:
                persist_callback()

            return True

        # except Exception justified: multi-aquarium zone persistence — parquet + project save
        except Exception as e:
            log.error(
                "zone_manager.multi_aquarium.save_failed",
                video=str(video_path),
                error=str(e),
            )
            return False

    def get_multi_aquarium_zone_data(
        self,
        project_data: dict,
        video_path: Path | str,
    ) -> MultiAquariumZoneData | None:
        """Retrieve multi-aquarium zone data for a specific video.

        Args:
            project_data: The project data dictionary
            video_path: Video path to get zones for

        Returns:
            MultiAquariumZoneData object if found, None otherwise
        """
        video_path = Path(video_path) if isinstance(video_path, str) else video_path
        self.ensure_zone_structures(project_data)

        multi_zones = project_data.get("multi_aquarium_zones", {})
        if not multi_zones:
            return None

        normalized = self.normalize_video_path(video_path)

        # Try normalized path first
        if normalized and normalized in multi_zones:
            return self.multi_aquarium_zone_data_from_dict(multi_zones[normalized])

        # Try original path
        video_path_str = str(video_path)
        if video_path_str in multi_zones:
            return self.multi_aquarium_zone_data_from_dict(multi_zones[video_path_str])

        # Try matching by normalized comparison
        if normalized:
            for key, value in multi_zones.items():
                if self.normalize_video_path(key) == normalized:
                    return self.multi_aquarium_zone_data_from_dict(value)

        return None

    def get_aquarium_count(self, project_data: dict, video_path: Path | str) -> int:
        """Return the number of aquariums configured for a video.

        Args:
            project_data: The project data dictionary
            video_path: Video path to check

        Returns:
            Number of aquariums (0 if not multi-aquarium, 1 for standard, 2 for multi)
        """
        multi_data = self.get_multi_aquarium_zone_data(project_data, video_path)
        if multi_data and multi_data.aquariums:
            return len(multi_data.aquariums)

        # Check if has standard zone data
        if self.has_zone_data(project_data, video_path):
            return 1

        return 0

    def is_multi_aquarium_video(self, project_data: dict, video_path: Path | str) -> bool:
        """Check if a video is configured for multi-aquarium mode.

        Args:
            project_data: The project data dictionary
            video_path: Video path to check

        Returns:
            True if video has multi-aquarium configuration, False otherwise
        """
        multi_data = self.get_multi_aquarium_zone_data(project_data, video_path)
        return multi_data is not None and multi_data.is_multi_aquarium

    def clear_multi_aquarium_zone_data(
        self,
        project_data: dict,
        video_path: Path | str,
        *,
        persist_callback: Callable[[], None] | None = None,
    ) -> None:
        """Remove multi-aquarium zone data for a specific video.

        Args:
            project_data: The project data dictionary to modify
            video_path: Video path to clear zones for
            persist_callback: Optional callback to persist project after clear
        """
        video_path = Path(video_path) if isinstance(video_path, str) else video_path
        self.ensure_zone_structures(project_data)

        multi_zones = project_data.get("multi_aquarium_zones", {})
        normalized = self.normalize_video_path(video_path)

        # Find and remove the key
        key_to_remove = None
        if normalized and normalized in multi_zones:
            key_to_remove = normalized
        else:
            video_path_str = str(video_path)
            if video_path_str in multi_zones:
                key_to_remove = video_path_str
            elif normalized:
                for key in multi_zones.keys():
                    if self.normalize_video_path(key) == normalized:
                        key_to_remove = key
                        break

        if key_to_remove:
            with self.recording_zone_change(project_data, video_path):
                del multi_zones[key_to_remove]
            log.info("zone_manager.multi_aquarium.cleared", video=key_to_remove)

        # Also clear standard zone data
        self.clear_zone_data_for_video(project_data, video_path)

        if persist_callback:
            persist_callback()
