"""Project management module for DRerio LogAI.

Provides the ProjectManager class for handling project lifecycle operations including
creation, loading, configuration management, and asset tracking for zebrafish behavioral analysis.
"""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Literal

import structlog

from zebtrack.core.detection import MultiAquariumZoneData, ZoneData
from zebtrack.core.exceptions import ProjectInvalidError
from zebtrack.core.project.asset_manager import AssetManager
from zebtrack.core.project.metadata_manager import MetadataManager
from zebtrack.core.project.output_registration_manager import (
    OutputRegistrationManager,
    should_use_per_video_results_dir,
)
from zebtrack.core.project.parquet_io_manager import ParquetIOManager
from zebtrack.core.project.project_lifecycle_manager import ProjectLifecycleManager
from zebtrack.core.project.project_service import ProjectService
from zebtrack.core.project.types import AssetType
from zebtrack.core.project.video_manager import VideoManager
from zebtrack.core.project.zone_manager import ZoneManager
from zebtrack.core.project.zone_orchestration_manager import ZoneOrchestrationManager
from zebtrack.core.services import trial_policy
from zebtrack.core.services.live_trial import TrialScan
from zebtrack.core.state_manager import StateManager
from zebtrack.i18n import _

# Re-export for backward compatibility — external code imports ProjectInvalidError from here
__all__ = ["ProjectInvalidError", "ProjectManager"]


CONFIG_FILE_NAME = "project_config.json"

log = structlog.get_logger()


# Task 2.2: Thread-safe decorator for ProjectManager methods
def _threadsafe(method):
    """Decorator to make ProjectManager methods thread-safe using instance lock.

    Task 2.2: Prevents race conditions in concurrent load/save operations.
    """
    from functools import wraps

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class ProjectManager:
    """Manages project lifecycle, configuration, and asset tracking.

    Handles project creation, loading, saving, asset management, zone data,
    video metadata, and configuration persistence for zebrafish tracking projects.
    """

    def __init__(self, state_manager: StateManager | None = None, settings_obj=None):
        """Initialize ProjectManager with dependency injection.

        Args:
            state_manager: StateManager for state propagation
            settings_obj: Settings instance (injected dependency, optional for tests)
        """
        # Phase 1, Step 3: Delegate file I/O to ProjectService
        self.project_service = ProjectService()

        # Phase 2, Step 4: Optional StateManager reference for state propagation
        self.state_manager = state_manager

        # Settings dependency (injected)
        self.settings = settings_obj

        # Task 2.2: Thread safety for concurrent load/save operations
        self._lock = threading.RLock()

        # Phase 2 Task 2.3: Specialized managers for different responsibilities
        self.video_manager = VideoManager()
        self.zone_manager = ZoneManager()
        self.asset_manager = AssetManager()
        #: What removals kept because another video may own it (see ``AssetManager``),
        #: gathered across a cascade until ``take_removal_notices`` hands them over.
        #: Folders, not texts: the texts are built from the disk at the end.
        self._removal_kept_folders: dict[str, None] = {}
        self._removal_unreadable: list[str] = []

        # Phase 4.2: New specialized managers
        self.parquet_io_manager = ParquetIOManager()
        self.output_registration_manager = OutputRegistrationManager()
        self.metadata_manager = MetadataManager()
        self.lifecycle_manager = ProjectLifecycleManager()

        # In-memory project state
        self.project_path: Path | str | None = None
        self.project_data: dict[str, Any] = {}
        self.metadata = None  # Will hold the DataFrame for metadata.csv
        # Compatibility: keep roi_template_manager reference for legacy code
        self.roi_template_manager = self.asset_manager.roi_template_manager

        # Cache for get_available_groups (performance optimization)
        self._groups_cache: list[str] | None = None
        self._groups_cache_valid: bool = False

    # ------------------------------------------------------------------
    # Internal helpers for zone management
    # ------------------------------------------------------------------

    def _resolve_zone_entry(self, video_path: Path | str | None) -> tuple[str | None, dict | None]:
        """Locate a stored zone entry for the provided video path."""
        return self.zone_manager.resolve_zone_entry(self.project_data, video_path)

    def list_roi_templates(
        self,
        *,
        include_global: bool = True,
    ) -> list[dict[str, Any]]:
        """List all ROI templates. Delegates to AssetManager."""
        return self.asset_manager.list_roi_templates(
            self.project_data, include_global=include_global
        )

    def save_roi_template(
        self,
        name: str,
        zone_data: ZoneData,
        *,
        save_arena: bool = True,
        save_rois: bool = True,
        save_location: Literal["project", "global", "custom"] | None = "project",
        custom_path: str | Path | None = None,
        overwrite: bool = True,
        persist: bool = True,
    ) -> dict[str, Any]:
        """Save an ROI template. Delegates to AssetManager."""
        persist_callback = self.save_project if persist else None
        if save_location in (None, "project") and self.project_path is None:
            raise ValueError(
                _("Cannot save the template into the current project: no project loaded.")
            )
        return self.asset_manager.save_roi_template(
            project_data=self.project_data,
            project_path=self.project_path or "",
            name=name,
            zone_data=zone_data,
            save_arena=save_arena,
            save_rois=save_rois,
            save_location=save_location,
            custom_path=custom_path,
            overwrite=overwrite,
            persist_callback=persist_callback,
        )

    def import_roi_template(
        self,
        file_path: Path | str,
        *,
        name: str | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        """Import an ROI template from file. Delegates to AssetManager."""
        persist_callback = self.save_project if persist and self.project_path else None
        return self.asset_manager.import_roi_template(
            project_data=self.project_data,
            project_path=self.project_path,
            file_path=file_path,
            zone_data_from_dict_fn=self._zone_data_from_dict,
            name=name,
            persist_callback=persist_callback,
        )

    def load_roi_template(
        self,
        name: str,
        *,
        location: Literal["project", "global", "custom"] | None = None,
        file_path: str | Path | None = None,
    ) -> ZoneData:
        """Load an ROI template. Delegates to AssetManager."""
        return self.asset_manager.load_roi_template(
            project_data=self.project_data,
            project_path=self.project_path,
            name=name,
            zone_data_from_dict_fn=self._zone_data_from_dict,
            location=location,
            file_path=file_path,
        )

    def _zone_data_from_dict(self, data: dict | None) -> ZoneData:
        """Deserialize zone data stored in JSON back into ZoneData. Delegates to ZoneManager."""
        return ZoneManager.zone_data_from_dict(data)

    def _update_video_zone_flags(
        self,
        video_path: Path | str,
        zone_data: ZoneData | None,
    ) -> None:
        """Update has_arena/has_rois flags for a given video entry. Delegates to ZoneManager."""
        ZoneManager.update_video_zone_flags(self.project_data, video_path, zone_data)

    def _refresh_last_zone_source(self, removed_path: Path | str | None = None) -> None:
        """Refresh cache for last zone source video when data changes. Delegates to ZoneManager."""
        self.zone_manager.refresh_last_zone_source(self.project_data, removed_path)

    # ------------------------------------------------------------------
    # Public helpers for zone lifecycle
    # ------------------------------------------------------------------

    def set_active_zone_video(self, video_path: Path | str | None) -> None:
        """Set the video whose zones should be considered active in memory.

        Robustly attempts to load zone data from the project structure if
        in-memory data is incomplete (delegate to ZoneOrchestrationManager).
        """
        if video_path:
            video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)
            ZoneOrchestrationManager.sync_active_zone_video(
                video_path_str,
                find_video_entry_fn=self.find_video_entry,
                resolve_results_directory_fn=self.resolve_results_directory,
                load_zones_from_parquet_fn=self.load_zones_from_parquet,
                get_zone_data_fn=lambda vp, **kw: self.zone_manager.get_zone_data(
                    self.project_data, vp, **kw
                ),
                save_zone_data_fn=self.save_zone_data,
            )

        # Delegate to manager to set the active pointer
        self.zone_manager.set_active_zone_video(self.project_data, video_path)

    def get_active_zone_video(self) -> str | None:
        """Return the currently active video for zone operations. Delegates to ZoneManager."""
        return self.zone_manager.get_active_zone_video()

    def get_last_zone_video(self, exclude: str | None = None) -> str | None:
        """Return the last video that had zones saved, excluding optional target."""
        return self.zone_manager.get_last_zone_video(self.project_data, exclude)

    def has_zone_data(self, video_path: Path | str | None) -> bool:
        """Check whether the given video currently stores arena or ROI data."""
        return self.zone_manager.has_zone_data(self.project_data, video_path)

    def _has_asset(self, video_path: Path | str | None, asset: AssetType) -> bool:
        entry = self.find_video_entry(path=video_path)
        return AssetManager.video_has_asset(entry, asset) if entry else False

    def has_arena_data(self, video_path: Path | str | None) -> bool:
        """Check if arena data exists for the given video."""
        return self._has_asset(video_path, "arena")

    def has_roi_data(self, video_path: Path | str | None) -> bool:
        """Check if ROI data exists for the given video."""
        return self._has_asset(video_path, "rois")

    def has_trajectory_data(self, video_path: Path | str | None) -> bool:
        """Check if trajectory data exists for the given video."""
        return self._has_asset(video_path, "trajectory")

    def has_summary_data(self, video_path: Path | str | None) -> bool:
        """Check if summary data exists for the given video."""
        return self._has_asset(video_path, "summary")

    def get_aquarium_asset_flags(
        self,
        video_path: Path | str | None,
        aquarium_id: int,
    ) -> dict[str, bool]:
        """Return arena/ROI/trajectory/summary availability for one aquarium."""
        empty_flags = {
            "has_arena": False,
            "has_rois": False,
            "has_trajectory": False,
            "has_summary": False,
            "has_complete_data": False,
        }
        if video_path is None:
            return empty_flags

        video_entry = self.find_video_entry(path=video_path)
        multi_data = self.get_multi_aquarium_zone_data(video_path)
        aquarium = multi_data.get_aquarium(aquarium_id) if multi_data else None

        has_arena = bool(aquarium and aquarium.polygon and len(aquarium.polygon) >= 3)
        has_rois = bool(aquarium and aquarium.roi_polygons)

        if aquarium is None and not self.is_multi_aquarium_video(video_path):
            has_arena = self.has_arena_data(video_path)
            has_rois = self.has_roi_data(video_path)

        has_trajectory = AssetManager.video_has_asset_for_aquarium(
            video_entry, aquarium_id, "trajectory"
        )
        has_summary = AssetManager.video_has_asset_for_aquarium(video_entry, aquarium_id, "summary")

        return {
            "has_arena": has_arena,
            "has_rois": has_rois,
            "has_trajectory": has_trajectory,
            "has_summary": has_summary,
            "has_complete_data": bool(has_arena and has_rois and has_trajectory),
        }

    def save_zone_data(
        self,
        zone_data: ZoneData,
        video_path: Path | str | None = None,
        *,
        persist: bool = True,
    ) -> None:
        """Persist zone data for the active video and project defaults."""
        self.zone_manager.save_zone_data(
            self.project_data, zone_data, video_path=video_path, persist_callback=None
        )

        if persist:
            target_video = video_path or self.get_active_zone_video()
            ZoneOrchestrationManager.persist_zone_data(
                zone_data,
                target_video=str(target_video) if target_video else None,
                project_path=Path(self.project_path) if self.project_path else None,
                update_video_zone_flags_fn=self._update_video_zone_flags,
                export_zones_to_parquet_fn=self.export_zones_to_parquet,
                find_video_entry_fn=self.find_video_entry,
                save_project_fn=self.save_project,
            )

    def clear_zone_data_for_video(
        self,
        video_path: Path | str,
        *,
        persist: bool = True,
    ) -> None:
        """Remove stored zone data for a specific video."""
        video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)
        ZoneOrchestrationManager.clear_zone_data_for_video(
            video_path_str,
            self.project_data,
            get_active_zone_video_fn=self.get_active_zone_video,
            save_project_fn=self.save_project if persist else None,
        )

    def clone_zone_data_from_video(self, video_path: Path | str) -> ZoneData:
        """Return a deep copy of zone data stored for another video."""
        video_path = str(Path(video_path) if isinstance(video_path, str) else video_path)

        _key, stored = self._resolve_zone_entry(video_path)
        return self._zone_data_from_dict(stored)

    def export_zones_to_parquet(
        self,
        video_path: Path | str,
        zone_data: ZoneData,
    ) -> dict[str, str]:
        """Export zone data (arena and ROIs) to parquet files. Delegates to ParquetIOManager."""
        return self.parquet_io_manager.export_zones_to_parquet(
            video_path,
            zone_data,
            project_path=self.project_path,
            find_video_entry_fn=self.find_video_entry,
            resolve_results_directory_fn=self.resolve_results_directory,
        )

    def copy_zone_parquet_files(
        self,
        source_video_path: Path | str,
        target_video_path: Path | str,
        *,
        persist: bool = True,
    ) -> dict[str, str]:
        """Copy arena/ROI parquet files from one video to another. Delegates to ParquetIOManager.

        The copy activates the SOURCE video to sync its files; the target is made
        active again afterwards. Left on the source, the redraw and any edit that
        follow the copy drew and saved the source video's zones over the target's
        frame.
        """
        try:
            return self.parquet_io_manager.copy_zone_parquet_files(
                source_video_path,
                target_video_path,
                project_path=self.project_path,
                set_active_zone_video_fn=self.set_active_zone_video,
                persist=persist,
                scan_input_paths_fn=self.scan_input_paths,
                find_video_entry_fn=self.find_video_entry,
                resolve_results_directory_fn=self.resolve_results_directory,
                save_project_fn=self.save_project,
            )
        finally:
            if target_video_path:
                self.set_active_zone_video(target_video_path)

    def resolve_zone_parquet_candidates(self, video_path: Path | str) -> dict[str, str]:
        """Parquets de zona que existem em disco para *video_path*.

        Delegates to ParquetIOManager. Não lê nem importa nada — serve para que
        ``decide_zone_autoimport`` julgue a procedência dos arquivos antes de
        qualquer efeito colateral.
        """
        return self.parquet_io_manager.resolve_zone_parquet_candidates(
            video_path,
            project_path=self.project_path,
            find_video_entry_fn=self.find_video_entry,
            resolve_results_directory_fn=self.resolve_results_directory,
        )

    def import_zone_data_from_video_parquets(
        self,
        video_path: Path | str,
        *,
        candidates: dict[str, str] | None = None,
    ) -> bool:
        """Importa zonas dos parquets já existentes do próprio vídeo.

        Delegates to ParquetIOManager. Retorna True quando arena e/ou ROIs
        foram carregadas para o registro de zonas do vídeo.

        Importa INCONDICIONALMENTE: a permissão é de quem chama, via
        ``decide_zone_autoimport``.
        """
        return self.parquet_io_manager.import_zone_data_from_video_parquets(
            video_path,
            project_path=self.project_path,
            find_video_entry_fn=self.find_video_entry,
            resolve_results_directory_fn=self.resolve_results_directory,
            get_zone_data_fn=self.get_zone_data,
            save_zone_data_fn=self.save_zone_data,
            candidates=candidates,
        )

    @staticmethod
    def scan_input_paths(paths: list[str]) -> list[dict]:
        """Scan input paths for videos. Delegates to VideoManager."""
        return VideoManager.scan_input_paths(paths)

    @classmethod
    def clear_scan_cache(cls, target_path: Path | str | None = None) -> None:
        """Clear video scan cache. Delegates to VideoManager."""
        VideoManager.clear_scan_cache(target_path)

    @staticmethod
    def load_zones_from_parquet(video_info: dict) -> ZoneData | None:
        """Load zone data (arena/ROIs) from parquet files in video_info."""
        parquet_files = video_info.get("parquet_files", {})
        if not parquet_files.get("arena") and not parquet_files.get("rois"):
            log.warning("project_manager.load_zones.no_files", video=video_info.get("path"))
            return None
        return ZoneManager.load_zones_from_parquet(video_info)

    def import_parquets_from_wizard(
        self,
        import_config: list[dict],
        roi_merge_strategy: str = "replace",
        scanned_videos: list[dict] | None = None,
    ) -> bool:
        """Import parquets from wizard configuration. Delegates to ParquetIOManager."""
        return self.parquet_io_manager.import_parquets_from_wizard(
            import_config,
            roi_merge_strategy=roi_merge_strategy,
            scanned_videos=scanned_videos,
            project_data=self.project_data,
            project_path=self.project_path,
            get_zone_data_fn=self.get_zone_data,
            save_zone_data_fn=self.save_zone_data,
            resolve_results_directory_fn=self.resolve_results_directory,
            save_project_fn=self.save_project,
        )

    # ------------------------------------------------------------------
    # Phase 4.2 delegates → ProjectLifecycleManager
    # ------------------------------------------------------------------

    def _save_settings_snapshot(self):
        """Save a snapshot of the current settings to the project directory."""
        return ProjectLifecycleManager.save_settings_snapshot(
            project_path=Path(self.project_path) if self.project_path else None,
            settings_obj=self.settings,
        )

    def create_new_project(
        self,
        project_path: Path | str,
        project_type: str,
        **kwargs: Any,
    ):
        """Initialize a new project. Delegates to ProjectLifecycleManager.

        Accepts all keyword arguments defined by ``ProjectLifecycleManager.create_new_project``
        (e.g. use_openvino, num_aquariums, etc.), plus ``video_files``: the
        initial batch, which this method adds itself before saving.
        """
        project_path = Path(project_path) if isinstance(project_path, str) else project_path
        self.project_path = project_path
        video_files = kwargs.pop("video_files", None)

        self.project_data = ProjectLifecycleManager.create_new_project(
            project_path=project_path,
            project_type=project_type,
            settings_obj=self.settings,
            default_analysis_profile_fn=self.asset_manager._default_analysis_profile,
            **kwargs,
        )

        # Handle initial video batch and persist
        if video_files:
            self.add_video_batch(video_files, save_project=False)
        self.save_project()

    def add_video_batch(self, video_files: list[dict], save_project: bool = True):
        """Add a new batch of videos to the project (delegate)."""
        ProjectLifecycleManager.add_video_batch(self.project_data, video_files)
        self.invalidate_groups_cache()
        if save_project:
            self.save_project()

    def _apply_project_migrations(
        self, loaded_data: dict, log_context: Any
    ) -> tuple[dict, bool, list[str]]:
        """Apply backward compatibility migrations (delegate)."""
        return ProjectLifecycleManager.apply_project_migrations(
            loaded_data=loaded_data,
            log_context=log_context,
            settings_obj=self.settings,
            default_analysis_profile_fn=self.asset_manager._default_analysis_profile,
        )

    @_threadsafe
    def load_project(self, project_path: Path | str) -> None:
        """Load project data from disk (thread-safe). Delegates to ProjectLifecycleManager."""
        project_path = Path(project_path) if isinstance(project_path, str) else project_path
        loaded_data, migration_applied, _fields = ProjectLifecycleManager.load_project_data(
            project_path,
            load_config_fn=self.project_service.load_project_config,
            apply_migrations_fn=self._apply_project_migrations,
        )
        # Drop the previous session's active-video pointer BEFORE installing
        # the new data: the pointer is instance state on ZoneManager and would
        # otherwise make the freshly opened project answer with the zones of
        # whatever video was last selected — including an ad-hoc single-video
        # run that has nothing to do with this project.
        self.zone_manager.reset_active_context()
        self.project_path = project_path
        self.project_data = loaded_data
        if migration_applied:
            self.save_project()
        self._sync_multi_aquarium_flags()
        self.load_metadata()
        self.invalidate_groups_cache()

    def _sync_multi_aquarium_flags(self) -> None:
        """Synchronize has_arena/has_rois flags for multi-aquarium videos (delegate)."""
        ZoneOrchestrationManager.sync_multi_aquarium_flags(
            iter_project_videos_fn=self._iter_project_videos,
            get_multi_aquarium_zone_data_fn=self.get_multi_aquarium_zone_data,
        )

    @_threadsafe
    def save_project(self) -> None:
        """Save project data to disk (thread-safe). Delegates to ProjectLifecycleManager."""
        ProjectLifecycleManager.save_project_data(
            self.project_path,
            self.project_data,
            save_config_fn=self.project_service.save_project_config,
        )

    def get_analysis_profiles(self) -> list[dict]:
        """Get analysis profiles."""
        return self.asset_manager.get_analysis_profiles(self.project_data)

    def resolve_analysis_profile(self, metadata: dict | None) -> dict:
        """Resolve analysis profile for metadata."""
        return self.asset_manager.resolve_analysis_profile(self.project_data, metadata)

    def update_video_status(self, video_path: Path | str, new_status) -> bool:
        """Update the status of a specific video. Delegates to VideoManager."""
        # Pass POSIX path since project_data stores paths in POSIX format
        video_path = Path(video_path) if isinstance(video_path, str) else video_path
        changed = VideoManager.update_video_status(
            self.project_data, video_path.as_posix(), new_status
        )
        if changed and self.project_path:
            self.save_project()
        return changed

    @staticmethod
    def _metadata_set_value(metadata: dict[str, Any], key: str, value: Any) -> bool:
        if metadata.get(key) == value:
            return False
        metadata[key] = value
        return True

    @staticmethod
    def _metadata_remove_value(metadata: dict[str, Any], key: str) -> bool:
        if key not in metadata:
            return False
        metadata.pop(key, None)
        return True

    @staticmethod
    def _parse_positive_day(raw_day: Any) -> int | None:
        try:
            day = int(raw_day)
        except (TypeError, ValueError):
            return None
        return day if day > 0 else None

    @classmethod
    def _normalize_subject_entries(cls, entries: Any) -> list[dict[str, Any]]:
        normalized_entries: list[dict[str, Any]] = []
        for index, entry in enumerate(entries or []):
            if not isinstance(entry, dict):
                continue
            normalized_entries.append(
                {
                    "group": str(entry.get("group") or "").strip(),
                    "day": cls._parse_positive_day(entry.get("day")),
                    "subject": str(entry.get("subject") or "").strip(),
                    "aquarium_id": entry.get("aquarium_id", index),
                }
            )
        return normalized_entries

    def _apply_video_group_metadata(
        self,
        video_entry: dict[str, Any],
        metadata: dict[str, Any],
        metadata_updates: dict[str, Any],
    ) -> bool:
        if "group" not in metadata_updates:
            return False
        group = str(metadata_updates.get("group") or "").strip()
        if group:
            changed = self._metadata_set_value(metadata, "group", group)
            changed |= self._metadata_set_value(metadata, "group_id", group)
            video_entry["group"] = group
            return changed

        changed = self._metadata_remove_value(metadata, "group")
        changed |= self._metadata_remove_value(metadata, "group_id")
        video_entry.pop("group", None)
        return changed

    def _apply_video_day_metadata(
        self,
        video_entry: dict[str, Any],
        metadata: dict[str, Any],
        metadata_updates: dict[str, Any],
    ) -> bool:
        if "day" not in metadata_updates:
            return False
        day = self._parse_positive_day(metadata_updates.get("day"))
        if day is not None:
            changed = self._metadata_set_value(metadata, "day", day)
            video_entry["day"] = day
            return changed

        changed = self._metadata_remove_value(metadata, "day")
        video_entry.pop("day", None)
        return changed

    def _apply_video_subject_entries_metadata(
        self,
        video_entry: dict[str, Any],
        metadata: dict[str, Any],
        metadata_updates: dict[str, Any],
    ) -> bool:
        if "subject_entries" not in metadata_updates:
            return False
        entries = self._normalize_subject_entries(metadata_updates.get("subject_entries"))
        if entries:
            changed = self._metadata_set_value(metadata, "subject_entries", entries)
            is_multi_subject = len(entries) > 1
            changed |= self._metadata_set_value(metadata, "is_multi_subject", is_multi_subject)
            video_entry["subject_entries"] = entries
            video_entry["is_multi_subject"] = is_multi_subject
            return changed

        changed = self._metadata_remove_value(metadata, "subject_entries")
        changed |= self._metadata_remove_value(metadata, "is_multi_subject")
        video_entry.pop("subject_entries", None)
        video_entry.pop("is_multi_subject", None)
        return changed

    def _apply_video_subject_metadata(
        self,
        video_entry: dict[str, Any],
        metadata: dict[str, Any],
        metadata_updates: dict[str, Any],
    ) -> bool:
        if "subject" not in metadata_updates and not metadata.get("subject_entries"):
            return False

        subject_entries = metadata.get("subject_entries") or []
        if subject_entries:
            subject_value = (
                str(subject_entries[0].get("subject") or "").strip()
                if len(subject_entries) == 1
                else ""
            )
        else:
            subject_value = str(metadata_updates.get("subject") or "").strip()

        if subject_value:
            changed = self._metadata_set_value(metadata, "subject", subject_value)
            video_entry["subject"] = subject_value
            return changed

        changed = self._metadata_remove_value(metadata, "subject")
        video_entry.pop("subject", None)
        return changed

    @staticmethod
    def _filter_video_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
        return {
            key: value
            for key, value in metadata.items()
            if value is not None
            and (value != "" or isinstance(value, int | float | bool | list | dict))
        }

    def update_video_metadata(
        self,
        video_path: Path | str,
        metadata_updates: dict[str, Any],
        *,
        save_project: bool = True,
    ) -> bool:
        """Update persisted metadata for a project video.

        Normalizes the metadata contract used across import, hierarchy display,
        and output registration so existing videos can be edited safely.
        """
        video_path = Path(video_path) if isinstance(video_path, str) else video_path
        video_entry = self.find_video_entry(path=video_path.as_posix())
        if not video_entry:
            log.warning("project_manager.metadata.video_missing", path=video_path.as_posix())
            return False

        metadata = dict(video_entry.get("metadata") or {})
        changed = self._apply_video_group_metadata(video_entry, metadata, metadata_updates)
        changed |= self._apply_video_day_metadata(video_entry, metadata, metadata_updates)
        changed |= self._apply_video_subject_entries_metadata(
            video_entry, metadata, metadata_updates
        )
        changed |= self._apply_video_subject_metadata(video_entry, metadata, metadata_updates)

        filtered_metadata = self._filter_video_metadata(metadata)
        if filtered_metadata != video_entry.get("metadata"):
            video_entry["metadata"] = filtered_metadata
            changed = True

        if not changed:
            return False

        self.invalidate_groups_cache()

        group = filtered_metadata.get("group")
        day = filtered_metadata.get("day")
        if save_project and self.project_path:
            if group and day is not None:
                try:
                    MetadataManager.save_last_session_details(
                        int(day),
                        str(group),
                        project_data=self.project_data,
                        project_path=self.project_path,
                        save_project_fn=self.save_project,
                    )
                    return True
                except (TypeError, ValueError):
                    log.debug(
                        "project_manager.metadata.last_session_skip",
                        group=group,
                        day=day,
                    )
            self.save_project()

        return True

    def update_batch_video_metadata(
        self,
        video_paths: Sequence[Path | str],
        metadata_updates: dict[str, Any],
    ) -> int:
        """Apply the same metadata update to multiple project videos."""
        unique_paths: list[Path] = []
        seen_paths: set[str] = set()
        for video_path in video_paths:
            normalized_path = Path(video_path) if isinstance(video_path, str) else video_path
            posix_path = normalized_path.as_posix()
            if posix_path in seen_paths:
                continue
            seen_paths.add(posix_path)
            unique_paths.append(normalized_path)

        changed_count = 0
        for video_path in unique_paths:
            if self.update_video_metadata(video_path, metadata_updates, save_project=False):
                changed_count += 1

        if not changed_count or not self.project_path:
            return changed_count

        group = metadata_updates.get("group")
        day = self._parse_positive_day(metadata_updates.get("day"))
        if group and day is not None:
            MetadataManager.save_last_session_details(
                day,
                str(group),
                project_data=self.project_data,
                project_path=self.project_path,
                save_project_fn=self.save_project,
            )
        else:
            self.save_project()

        return changed_count

    def reset_all_video_statuses(self, to_status: str = "pending") -> bool:
        """Reset every video status. Delegates to VideoManager."""
        changed = VideoManager.reset_all_video_statuses(self.project_data, to_status)
        if changed:
            self.save_project()
        return changed

    def get_all_videos(self) -> list[dict]:
        """Return a flat list of all videos from all batches. Delegates to VideoManager."""
        return VideoManager.get_all_videos(self.project_data)

    def _iter_project_videos(self) -> Iterator[tuple[dict, dict]]:
        """Yield (batch_dict, video_dict) pairs for every registered video."""
        return VideoManager.iter_project_videos(self.project_data)

    def can_remove_asset(self, video_path: Path | str, asset: AssetType) -> tuple[bool, str | None]:
        """Check if an asset can be removed. Delegates to AssetManager."""
        video_path = str(Path(video_path) if isinstance(video_path, str) else video_path)
        video_entry = self.find_video_entry(path=video_path)
        if not video_entry:
            return False, _("Video not found in the project.")
        return self.asset_manager.can_remove_asset(video_entry, asset)

    def remove_asset(
        self,
        video_path: Path | str,
        asset: AssetType,
        *,
        delete_files: bool = True,
    ) -> bool:
        """Remove an asset from a video entry. Delegates to AssetManager."""
        video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)
        video_entry = self.find_video_entry(path=video_path_str)
        if not video_entry:
            log.warning("project_manager.asset.remove_video_missing", path=video_path_str)
            return False

        if asset == "arena":
            changed = self.asset_manager.remove_arena_asset(
                video_path_str,
                video_entry,
                delete_files,
                clear_zone_data_fn=lambda vp: self.clear_zone_data_for_video(vp, persist=False),
            )
        elif asset == "rois":
            changed = self.asset_manager.remove_rois_asset(
                video_path_str,
                video_entry,
                delete_files,
                get_zone_data_fn=self.get_zone_data,
                save_zone_data_fn=self.save_zone_data,
            )
        elif asset == "trajectory":
            changed = self.asset_manager.remove_trajectory_asset(video_entry, delete_files)
        elif asset == "summary":
            changed = self.asset_manager.remove_summary_asset(video_entry, delete_files)
        elif asset == "video":
            changed = self.asset_manager.remove_video_entry(
                video_path_str,
                video_entry,
                delete_files,
                project_data=self.project_data,
                clear_zone_data_fn=lambda vp: self.clear_zone_data_for_video(vp, persist=False),
                refresh_last_zone_source_fn=self._refresh_last_zone_source,
            )
            self._collect_removal_notices()
        else:
            raise ValueError(f"Asset type '{asset}' desconhecido.")

        if changed:
            if asset == "video":
                self.invalidate_groups_cache()
            self.save_project()

        return changed

    def _collect_removal_notices(self) -> None:
        """Keep what the removal just done left on disk, to be shown to the user."""
        # One folder can be visited twice by one removal (the entry's results dir
        # and an aquarium's design folder): it is one key, so it is said once.
        self._removal_kept_folders.update(self.asset_manager.kept_folders)
        if self.asset_manager.removal_notices:
            log.info(
                "project_manager.removal.kept_files", notices=self.asset_manager.removal_notices
            )
        for notice in self.asset_manager.unreadable_notices:
            if notice not in self._removal_unreadable:
                self._removal_unreadable.append(notice)

    def take_removal_notices(self) -> list[str]:
        """The notices of the removals since the last call, and forget them.

        Each is a translated sentence naming files a removal did not delete
        because they may belong to another video. They are built NOW from what is
        left on disk, so a file a later step of the same cascade deleted is not
        named, and a folder the cascade emptied is not reported. The caller shows them.
        """
        notices = [
            *self._removal_unreadable,
            *self.asset_manager.kept_notices(self._removal_kept_folders),
        ]
        self._removal_kept_folders = {}
        self._removal_unreadable = []
        return notices

    # ====================================================================
    # Hierarchy cascade deletion  (Phase 3C.2)
    # ====================================================================

    def remove_subject(
        self,
        group_id: str,
        day_id: str,
        subject_id: str,
        *,
        delete_files: bool = True,
    ) -> tuple[int, int]:
        """Remove all data belonging to a single subject.

        For multi-aquarium videos the aquarium entry is removed but the
        video itself survives if other aquariums remain.  For
        single-subject videos the entire video entry is removed.

        Returns:
            ``(removed_count, failed_count)``
        """
        removed = 0
        failed = 0

        for video_entry in list(self.get_all_videos()):
            meta = video_entry.get("metadata") or {}
            if meta.get("group") != group_id or str(meta.get("day")) != str(day_id):
                continue
            if str(meta.get("subject", "")) != str(subject_id):
                continue

            ma_outputs = video_entry.get("multi_aquarium_outputs")
            if ma_outputs and len(ma_outputs) > 1:
                # Multi-subject: remove only this subject's aquarium
                aq_id = self._find_aquarium_for_subject(video_entry, subject_id)
                if aq_id is not None:
                    ok = self.asset_manager.remove_aquarium_subject_data(
                        video_entry,
                        aq_id,
                        delete_files,
                        other_entries=self.get_all_videos(),
                    )
                    self._collect_removal_notices()
                    if ok:
                        removed += 1
                    else:
                        failed += 1
                else:
                    failed += 1
            else:
                # Single-subject (or last subject): full video removal
                video_path = video_entry.get("path", "")
                ok = self.asset_manager.remove_video_entry(
                    video_path,
                    video_entry,
                    delete_files,
                    project_data=self.project_data,
                    clear_zone_data_fn=lambda vp: self.clear_zone_data_for_video(vp, persist=False),
                    refresh_last_zone_source_fn=self._refresh_last_zone_source,
                )
                self._collect_removal_notices()
                if ok:
                    removed += 1
                else:
                    failed += 1

        if removed:
            self.invalidate_groups_cache()
            self.save_project()

        return removed, failed

    @_threadsafe
    def remove_aquarium_scope(
        self,
        video_path: Path | str,
        aquarium_id: int,
        *,
        delete_files: bool = True,
        delete_zone: bool = True,
    ) -> bool:
        """Remove one aquarium scope from a multi-aquarium video."""
        video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)
        video_entry = self.find_video_entry(path=video_path_str)
        if not video_entry:
            log.warning(
                "project_manager.aquarium.remove_video_missing",
                path=video_path_str,
                aquarium_id=aquarium_id,
            )
            return False

        changed = self.asset_manager.remove_aquarium_subject_data(
            video_entry,
            aquarium_id,
            delete_files,
            other_entries=self.get_all_videos(),
        )
        self._collect_removal_notices()

        if delete_zone:
            multi_data = self.get_multi_aquarium_zone_data(video_path_str)
            if multi_data:
                original_count = len(multi_data.aquariums)
                multi_data.aquariums = [
                    aquarium
                    for aquarium in multi_data.aquariums
                    if int(aquarium.id) != int(aquarium_id)
                ]
                if len(multi_data.aquariums) != original_count:
                    changed = True
                    if multi_data.aquariums:
                        self.zone_manager.save_multi_aquarium_zone_data(
                            self.project_data,
                            video_path_str,
                            multi_data,
                            persist_callback=None,
                        )
                    else:
                        self.zone_manager.clear_multi_aquarium_zone_data(
                            self.project_data,
                            video_path_str,
                            persist_callback=None,
                        )

        if changed:
            self.invalidate_groups_cache()
            self.save_project()
        return changed

    @_threadsafe
    def clear_aquarium_subject(
        self,
        video_path: Path | str,
        aquarium_id: int,
        *,
        delete_analysis_data: bool = True,
        delete_files: bool = True,
    ) -> bool:
        """Clear subject binding from one aquarium while preserving aquarium geometry."""
        video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)
        video_entry = self.find_video_entry(path=video_path_str)
        if not video_entry:
            log.warning(
                "project_manager.aquarium.clear_subject.video_missing",
                path=video_path_str,
                aquarium_id=aquarium_id,
            )
            return False

        changed = self.asset_manager.clear_aquarium_subject_binding(
            video_entry,
            aquarium_id,
            delete_analysis_data=delete_analysis_data,
            delete_files=delete_files,
        )

        multi_data = self.get_multi_aquarium_zone_data(video_path_str)
        if multi_data:
            for aquarium in multi_data.aquariums:
                if int(aquarium.id) == int(aquarium_id):
                    if aquarium.subject_id:
                        aquarium.subject_id = ""
                        changed = True
                    break
            if changed:
                self.zone_manager.save_multi_aquarium_zone_data(
                    self.project_data,
                    video_path_str,
                    multi_data,
                    persist_callback=None,
                )

        if changed:
            self.invalidate_groups_cache()
            self.save_project()
        return changed

    @_threadsafe
    def reset_analysis_data(
        self,
        video_path: Path | str,
        *,
        aquarium_id: int | None = None,
        delete_files: bool = True,
    ) -> bool:
        """Reset analysis artifacts while preserving arena/ROIs and aquarium drawings."""
        video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)
        video_entry = self.find_video_entry(path=video_path_str)
        if not video_entry:
            log.warning(
                "project_manager.analysis_reset.video_missing",
                path=video_path_str,
                aquarium_id=aquarium_id,
            )
            return False

        changed = self.asset_manager.reset_analysis_data(
            video_entry,
            delete_files=delete_files,
            aquarium_id=aquarium_id,
        )

        if changed:
            self.save_project()
        return changed

    def remove_day(
        self,
        group_id: str,
        day_id: str,
        *,
        delete_files: bool = True,
    ) -> tuple[int, int]:
        """Remove all subjects/videos belonging to a given day."""
        subjects = {
            str(v.get("metadata", {}).get("subject", ""))
            for v in self.get_all_videos()
            if v.get("metadata", {}).get("group") == group_id
            and str(v.get("metadata", {}).get("day")) == str(day_id)
        }
        total_removed = 0
        total_failed = 0
        for subj in subjects:
            r, f = self.remove_subject(group_id, day_id, subj, delete_files=delete_files)
            total_removed += r
            total_failed += f
        return total_removed, total_failed

    def remove_group(
        self,
        group_id: str,
        *,
        delete_files: bool = True,
    ) -> tuple[int, int]:
        """Remove all days/subjects/videos in a group."""
        days = {
            str(v.get("metadata", {}).get("day"))
            for v in self.get_all_videos()
            if v.get("metadata", {}).get("group") == group_id
        }
        total_removed = 0
        total_failed = 0
        for day in days:
            r, f = self.remove_day(group_id, day, delete_files=delete_files)
            total_removed += r
            total_failed += f
        return total_removed, total_failed

    @staticmethod
    def _find_aquarium_for_subject(video_entry: dict, subject_id: str) -> int | None:
        """Find the aquarium_id whose subject matches *subject_id*."""
        ma_outputs = video_entry.get("multi_aquarium_outputs") or {}
        for aq_key, aq_data in ma_outputs.items():
            if str(aq_data.get("subject_id", "")) == str(subject_id):
                return int(aq_key)

        # Fallback: assume subject index equals aquarium id
        # (convention: aquarium_id * 1000 + local_track_id)
        for aq_key in ma_outputs:
            if str(aq_key) == str(subject_id):
                return int(aq_key)
        return None

    def find_video_entry(
        self,
        *,
        path: Path | str | None = None,
        experiment_id: str | None = None,
    ) -> dict | None:
        """Return the project entry for a given video path or experiment id."""
        path_str = str(path) if path is not None else None
        return VideoManager.find_video_entry(
            self.project_data, path=path_str, experiment_id=experiment_id
        )

    @staticmethod
    def resolve_group_name(regex_value: str, available_groups: list[str]) -> str:
        """Resolve raw regex value to match project group names."""
        return OutputRegistrationManager.resolve_group_name(regex_value, available_groups)

    def derive_processing_metadata(
        self,
        experiment_id: str,
        video_path: Path | str | None = None,
    ) -> dict:
        """Construct metadata for processing. Delegates to OutputRegistrationManager."""
        return self.output_registration_manager.derive_processing_metadata(
            experiment_id,
            video_path,
            project_data=self.project_data,
            find_video_entry_fn=self.find_video_entry,
            get_available_groups_fn=self.get_available_groups,
        )

    def resolve_results_directory(
        self,
        experiment_id: str,
        *,
        video_path: str | None = None,
        metadata: dict | None = None,
    ) -> Path:
        """Compute the destination directory for analysis artifacts."""
        return self.output_registration_manager.resolve_results_directory(
            experiment_id,
            project_path=self.project_path,
            video_path=video_path,
            metadata=metadata,
            get_metadata_for_experiment_fn=self.get_metadata_for_experiment,
            derive_processing_metadata_fn=self.derive_processing_metadata,
            per_video_fallback=should_use_per_video_results_dir(self.project_data),
            sibling_video_paths_fn=self._registered_video_paths,
            project_data=self.project_data,
            find_video_entry_fn=self.find_video_entry,
        )

    def _registered_video_paths(self) -> list[str]:
        """Every video path registered in the project (homonym check of the resolver)."""
        return [str(video["path"]) for video in self.get_all_videos() if video.get("path")]

    def register_processing_outputs(
        self,
        video_path: Path | str,
        *,
        results_dir: str | None = None,
        trajectory_path: str | None = None,
        summary_parquet: str | None = None,
        summary_excel: str | None = None,
        report_path: str | None = None,
        experiment_id: str | None = None,
        group: str | None = None,
        day: str | None = None,
        subject_id: str | None = None,
        polygon_source: str | None = None,
        trial: int | None = None,
    ) -> bool:
        """Update project metadata with analysis artifacts (``trial``: TASK-089, live)."""
        return self.output_registration_manager.register_processing_outputs(
            video_path,
            project_path=self.project_path,
            find_video_entry_fn=self.find_video_entry,
            add_video_batch_fn=self.add_video_batch,
            get_zone_data_fn=self.get_zone_data,
            save_project_fn=self.save_project,
            results_dir=results_dir,
            trajectory_path=trajectory_path,
            summary_parquet=summary_parquet,
            summary_excel=summary_excel,
            report_path=report_path,
            experiment_id=experiment_id,
            group=group,
            day=day,
            subject_id=subject_id,
            polygon_source=polygon_source,
            trial=trial,
        )

    # =========================================================================
    # Multi-Aquarium Support Methods (Phase 8) — delegates
    # =========================================================================

    def resolve_multi_aquarium_results_directories(
        self,
        experiment_id: str,
        aquarium_configs: list[dict],
        *,
        video_path: str | None = None,
    ) -> dict[int, Path]:
        """Resolve results directories for multiple aquariums.

        With ``video_path``, a project with trials puts each aquarium under the
        video's ``Tentativa_N`` (CONTRACTS 3.4): the entry is found by PATH, and
        ``trial_policy.resolve_entry_trial`` applies stored > pattern > ``1``.
        """
        trial = None
        if video_path:
            entry = self.find_video_entry(path=video_path) or {"path": video_path}
            trial = trial_policy.resolve_entry_trial(entry, self.project_data)
        return self.output_registration_manager.resolve_multi_aquarium_results_directories(
            experiment_id,
            aquarium_configs,
            project_path=self.project_path,
            trial=trial,
        )

    def register_multi_aquarium_outputs(
        self,
        video_path: Path | str,
        outputs_by_aquarium: dict[int, dict],
    ) -> bool:
        """Register outputs from multiple aquariums. Delegates to OutputRegistrationManager."""
        return self.output_registration_manager.register_multi_aquarium_outputs(
            video_path,
            outputs_by_aquarium,
            project_path=self.project_path,
            find_video_entry_fn=self.find_video_entry,
            save_project_fn=self.save_project,
        )

    def get_multi_aquarium_outputs(
        self,
        video_path: Path | str,
    ) -> dict[int, dict] | None:
        """Get multi-aquarium outputs for a video. Delegates to OutputRegistrationManager."""
        return self.output_registration_manager.get_multi_aquarium_outputs(
            video_path,
            find_video_entry_fn=self.find_video_entry,
        )

    @_threadsafe
    def register_batch_outputs(
        self,
        batch_id: str,
        unified_excel: str,
        session_count: int,
        group: str | None = None,
        day: str | None = None,
        subject_id: str | None = None,
    ) -> bool:
        """Register unified batch report outputs. Delegates to OutputRegistrationManager."""
        return self.output_registration_manager.register_batch_outputs(
            batch_id,
            unified_excel,
            session_count,
            project_data=self.project_data,
            project_path=self.project_path,
            save_project_fn=self.save_project,
            group=group,
            day=day,
            subject_id=subject_id,
        )

    def get_batch_reports(self) -> dict[str, dict]:
        """Get all registered batch reports. Delegates to OutputRegistrationManager."""
        return OutputRegistrationManager.get_batch_reports(self.project_data)

    def get_next_video(self) -> str | None:
        """Return the path of the next video with 'pending' status."""
        return VideoManager.get_next_video(self.project_data)

    def get_project_name(self) -> str:
        """Return the project name, or 'N/A' if not set."""
        return self.project_data.get("project_name", "N/A")

    def get_available_groups(self) -> list[str]:
        """Collect all unique group names used in the project. Delegates to MetadataManager."""
        # Return cached result if valid
        if self._groups_cache_valid and self._groups_cache is not None:
            return self._groups_cache

        self._groups_cache = MetadataManager.get_available_groups(
            self.project_data,
            self.metadata,
            self.get_all_videos,
        )
        self._groups_cache_valid = True
        return self._groups_cache

    def invalidate_groups_cache(self) -> None:
        """Invalidate the groups cache."""
        self._groups_cache_valid = False
        self._groups_cache = None

    def get_project_type(self) -> str | None:
        """Return the project type (e.g. 'batch' or 'live'), or None."""
        return self.project_data.get("project_type")

    def get_zone_data(
        self,
        video_path: Path | str | None = None,
        *,
        fallback_to_global: bool = True,
    ) -> ZoneData:
        """Retrieve zone data for a specific video or fallback to project defaults."""
        return self.zone_manager.get_zone_data(
            self.project_data, video_path=video_path, fallback_to_global=fallback_to_global
        )

    # ------------------------------------------------------------------
    # Convenience arena/ROI accessors
    # ------------------------------------------------------------------

    def get_multi_aquarium_zone_data(
        self,
        video_path: Path | str | None,
    ) -> MultiAquariumZoneData | None:
        """Retrieve multi-aquarium zone data for a specific video."""
        if video_path is None:
            return None
        return self.zone_manager.get_multi_aquarium_zone_data(self.project_data, video_path)

    def save_multi_aquarium_zone_data(
        self,
        video_path: Path | str | None,
        multi_data: MultiAquariumZoneData,
        *,
        persist: bool = True,
    ) -> None:
        """Save multi-aquarium zone data for a specific video."""
        if video_path is None:
            return

        self.zone_manager.save_multi_aquarium_zone_data(
            self.project_data,
            video_path,
            multi_data,
            persist_callback=None,
        )

        ZoneOrchestrationManager.persist_multi_aquarium_zone_data(
            str(Path(video_path) if isinstance(video_path, str) else video_path),
            multi_data,
            Path(self.project_path) if self.project_path else None,
            export_zones_to_parquet_fn=self.export_zones_to_parquet,
            find_video_entry_fn=self.find_video_entry,
            add_video_batch_fn=self.add_video_batch,
            save_project_fn=self.save_project,
            persist=persist,
        )

    def is_multi_aquarium_video(self, video_path: Path | str | None) -> bool:
        """Check if a video has multi-aquarium configuration."""
        if video_path is None:
            return False

        # Check zone data first (preferred source of truth)
        if self.zone_manager.is_multi_aquarium_video(self.project_data, video_path):
            return True

        # Fallback: check if multi-aquarium outputs are registered
        video_entry = self.find_video_entry(path=video_path)
        if video_entry:
            outputs = video_entry.get("multi_aquarium_outputs", {})
            if len(outputs) >= 2:
                return True

        return False

    def get_aquarium_count(self, video_path: Path | str | None) -> int:
        """Get the number of aquariums configured for a video (1 or 2)."""
        if video_path is None:
            return 1
        return self.zone_manager.get_aquarium_count(self.project_data, video_path)

    def clear_multi_aquarium_zone_data(
        self,
        video_path: Path | str | None,
        *,
        persist: bool = True,
    ) -> None:
        """Clear multi-aquarium zone data for a video."""
        if video_path is None:
            return

        persist_callback = self.save_project if persist else None
        self.zone_manager.clear_multi_aquarium_zone_data(
            self.project_data,
            video_path,
            persist_callback=persist_callback,
        )

    def update_main_polygon(self, points: list) -> None:
        """Update or set the main polygon in project data."""
        self.zone_manager.update_main_polygon(
            self.project_data, points, persist_callback=self.save_project
        )

    def load_metadata(self) -> None:
        """Load the metadata.csv file from the project root. Delegates to MetadataManager."""
        self.metadata = MetadataManager.load_metadata(self.project_path)

    def get_metadata_for_experiment(
        self, experiment_id: str | None, video_path: Path | str | None = None
    ) -> dict:
        """Retrieve metadata for an experiment. Delegates to MetadataManager."""
        return MetadataManager.get_metadata_for_experiment(
            experiment_id,
            video_path,  # type: ignore[arg-type]
            metadata_df=self.metadata,
            project_data=self.project_data,
            find_video_entry_fn=self.find_video_entry,
        )

    def save_detector_state(self, detector_config: dict) -> bool:
        """Save detector configuration to project data. Delegates to MetadataManager."""
        return MetadataManager.save_detector_state(
            detector_config,
            project_data=self.project_data,
            project_path=self.project_path,
            save_project_fn=self.save_project,
        )

    def get_detector_state(self) -> dict:
        """Retrieve detector configuration from project data. Delegates to MetadataManager."""
        return MetadataManager.get_detector_state(self.project_data)

    @staticmethod
    def _normalize_detector_thresholds(detector_config: dict | None) -> dict[str, float]:
        """Normalize detector threshold keys. Delegates to MetadataManager."""
        return MetadataManager._normalize_detector_thresholds(detector_config)

    def get_completed_sessions(self) -> set[tuple[int, str, str]]:
        """Scan project for completed session folders. Delegates to MetadataManager.

        Canonicaliza o nome do grupo de volta ao nome do projeto: a pasta de
        resultados sanitiza o grupo (espaços/caracteres especiais viram ``_``),
        então um grupo como ``"Tratamento 1"`` é gravado como
        ``Grupo_Tratamento_1`` e o scan devolve ``"Tratamento_1"``. Sem este
        mapeamento, a grade "Progresso do Experimento" e o diálogo de bloco —
        que comparam contra os nomes de grupo do projeto — nunca reconhecem
        como concluídas as sessões de grupos com espaço/caractere especial.
        """
        raw = MetadataManager.get_completed_sessions(
            self.project_path, project_data=self.project_data
        )
        canonical = self._canonical_group_names()
        if not canonical:
            return raw
        return {(d, canonical.get(g, g), s) for (d, g, s) in raw}

    def get_completed_trials(self) -> set[tuple[int, str, str, int]]:
        """Every trial with a session, ``(day, group, subject, trial)`` (TASK-089, C§3.6).

        Delegates to MetadataManager; the group is canonicalised back to the
        project's name like ``get_completed_sessions`` does.
        """
        return set(self.scan_completed_trials().done)

    def scan_completed_trials(self) -> TrialScan:
        """:meth:`get_completed_trials` plus whether every folder could be read.

        ``readable=False`` means the answer may be missing trials: a decision such as
        "which trial is next" must not take it as "nothing recorded" (TASK-089 S5).
        """
        scan = MetadataManager.scan_completed_trials(self.project_path)
        canonical = self._canonical_group_names()
        if not canonical:
            return scan
        return dataclasses.replace(
            scan,
            done=frozenset((d, canonical.get(g, g), s, t) for (d, g, s, t) in scan.done),
            unknown_cells=frozenset(
                (canonical.get(prefix[0], prefix[0]), *prefix[1:]) if prefix else prefix
                for prefix in scan.unknown_cells
            ),
        )

    def _canonical_group_names(self) -> dict[str, str]:
        """Sanitised folder name -> the project's group name (empty without groups)."""
        groups = (self.project_data or {}).get("groups") or []
        if not groups:
            return {}

        from zebtrack.core.project.output_registration_manager import (
            OutputRegistrationManager,
        )

        sanitize = OutputRegistrationManager._sanitize_path_component
        return {sanitize(g, fallback=str(g)): g for g in groups}

    def save_last_session_details(self, day: int, group: str) -> None:
        """Save last selected day and group. Delegates to MetadataManager."""
        MetadataManager.save_last_session_details(
            day,
            group,
            project_data=self.project_data,
            project_path=self.project_path,
            save_project_fn=self.save_project,
        )

    def get_last_session_details(self) -> tuple[int | None, str | None]:
        """Retrieve last selected day and group. Delegates to MetadataManager."""
        return MetadataManager.get_last_session_details(self.project_data)
