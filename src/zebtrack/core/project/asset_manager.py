"""Asset management module for DRerio LogAI projects.

Handles all asset-related operations including:
- ROI template management (save, load, import, list)
- Analysis profile management
- Asset removal (arena, ROIs, trajectory, summary, video)
- File deletion operations

This module was extracted from ProjectManager during Phase 2 refactoring
to reduce the God Object pattern and improve maintainability.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import unicodedata
from collections.abc import Callable, Iterable
from copy import deepcopy
from pathlib import Path
from typing import Any, ClassVar, Literal, cast

import structlog

from zebtrack.core.detection import ZoneData
from zebtrack.core.project.roi_template_manager import ROITemplateManager
from zebtrack.core.project.types import AssetType
from zebtrack.core.services.aquarium_folder_ownership import (
    entry_stems,
    foreign_results,
    own_video_output,
    split_by_ownership,
    unambiguous_video_output,
    videos_in_folder,
)
from zebtrack.i18n import _

log = structlog.get_logger()

# Zone parquet prefixes a video can have next to it: the arena, the ROIs, and the ROI
# prefix older versions wrote. Matched by exact name with the video stem, never globbed.
ZONE_PARQUET_PREFIXES: tuple[str, ...] = ("1_ProcessingArea_", "2_AreasOfInterest_", "2_ZonasROI_")


class AssetManager:
    """Manages asset-related operations for DRerio LogAI projects.

    Responsibilities:
    - ROI template persistence and retrieval
    - Analysis profile matching and resolution
    - Asset validation and removal
    - File deletion operations

    This class operates on project_data dictionaries and uses
    ROITemplateManager for low-level template operations.
    """

    _PROFILE_SYNONYMS: ClassVar[dict[str, tuple[str, ...]]] = {
        "group": (
            "group",
            "group_id",
            "group_name",
            "group_display_name",
        ),
        "day": (
            "day",
            "day_id",
            "day_label",
            "day_display_name",
        ),
        "subject": (
            "subject",
            "subject_id",
            "subject_label",
            "individual",
            "individuo",
            "animal",
            "animal_id",
            "cobaia",
        ),
        "experiment_id": ("experiment_id", "video_name"),
    }

    def __init__(self):
        """Initialize AssetManager with ROITemplateManager."""
        self.roi_template_manager = ROITemplateManager()
        #: Folders the LAST removal left holding files another video may own, and the
        #: folders it could not read. Reset by every ``remove_video_entry`` /
        #: ``remove_aquarium_subject_data`` call. What they hold is read from disk
        #: when the notice is built, never remembered: a later step of the same
        #: cascade can delete what an earlier one kept.
        self.kept_folders: dict[str, None] = {}
        self.unreadable_notices: list[str] = []

    @property
    def removal_notices(self) -> list[str]:
        """What the last removal left on disk and why (translated, one text per folder)."""
        return [*self.unreadable_notices, *self.kept_notices(self.kept_folders)]

    @staticmethod
    def kept_notices(folders: Iterable[str]) -> list[str]:
        """One notice per folder that still holds something, listing what holds NOW."""
        notices: list[str] = []
        for folder in folders:
            try:
                names = sorted(path.name for path in Path(folder).iterdir())
            except OSError:
                continue
            if names:
                notices.append(AssetManager._kept_notice(folder, names))
        return notices

    @staticmethod
    def _slugify(value: str) -> str:
        """Convert a string into a URL-friendly slug.

        Args:
            value: String to slugify

        Returns:
            Slugified string
        """
        normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
        normalized = re.sub(r"[^a-zA-Z0-9_-]+", "-", normalized).strip("-")
        return normalized.lower() or "template"

    def list_roi_templates(
        self,
        project_data: dict,
        *,
        include_global: bool = True,
    ) -> list[dict[str, Any]]:
        """List all available ROI templates (project + global).

        Args:
            project_data: The project data dictionary
            include_global: Whether to include global templates

        Returns:
            List of template metadata dictionaries
        """
        # Ensure zone structures exist
        if "roi_templates" not in project_data or not isinstance(
            project_data.get("roi_templates"), list
        ):
            project_data["roi_templates"] = []

        aggregated: list[dict[str, Any]] = []

        for item in project_data.get("roi_templates", []):
            if not isinstance(item, dict):
                continue

            entry = deepcopy(item)
            entry.setdefault("location", "project")
            entry.setdefault("includes_arena", True)
            entry.setdefault("includes_rois", True)
            aggregated.append(entry)

        if include_global:
            try:
                global_entries = self.roi_template_manager.list_global_templates()
            except Exception as exc:
                log.warning(
                    "asset_manager.roi_templates.global_list_failed",
                    error=str(exc),
                )
                global_entries = []

            for item in global_entries:
                if not isinstance(item, dict):
                    continue
                entry = dict(item)
                entry.setdefault("location", "global")
                entry.setdefault("includes_arena", True)
                entry.setdefault("includes_rois", True)
                aggregated.append(entry)

        def _sort_key(template: dict[str, Any]) -> tuple[int, str]:
            location = template.get("location", "project")
            priority = 0 if location == "project" else 1
            name = str(template.get("name", "")).lower()
            return priority, name

        return sorted(aggregated, key=_sort_key)

    @staticmethod
    def _resolve_roi_template_entry(
        project_data: dict, name: str
    ) -> tuple[int, dict[str, Any]] | tuple[None, None]:
        """Find a ROI template entry by name in project data.

        Args:
            project_data: The project data dictionary
            name: Template name to search for

        Returns:
            Tuple of (index, entry_dict) if found, (None, None) otherwise
        """
        templates = project_data.get("roi_templates", [])
        for idx, entry in enumerate(templates):
            if not isinstance(entry, dict):
                continue
            if entry.get("name") == name:
                return idx, entry
        return None, None

    def save_roi_template(
        self,
        project_data: dict,
        project_path: Path | str,
        name: str,
        zone_data: ZoneData,
        *,
        save_arena: bool = True,
        save_rois: bool = True,
        save_location: Literal["project", "global", "custom"] | None = "project",
        custom_path: str | Path | None = None,
        overwrite: bool = True,
        persist_callback: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Save a ROI template to project or global storage.

        Serialisation is ``ROITemplateManager.save_template``'s job; this method
        takes no converter of its own.

        Args:
            project_data: The project data dictionary to modify
            project_path: Path to the project directory
            name: Template name
            zone_data: ZoneData to save
            save_arena: Whether to include arena polygon
            save_rois: Whether to include ROIs
            save_location: Where to save ("project", "global", "custom")
            custom_path: Custom path for custom location
            overwrite: Whether to overwrite existing template
            persist_callback: Optional callback to persist project after save

        Returns:
            Template metadata dictionary

        Raises:
            ValueError: If validation fails
        """
        normalized_name = (name or "").strip()
        if not normalized_name:
            raise ValueError(_("The template name cannot be empty."))

        if zone_data is None:
            raise ValueError(_("Invalid zone data for saving the template."))

        if not save_arena and not save_rois:
            raise ValueError(_("Select at least the arena or the ROIs to save."))

        target_location: Literal["project", "global", "custom"]
        target_location = save_location or "project"

        if target_location == "project":
            if not project_path:
                raise ValueError(
                    _("Cannot save the template into the current project: no project loaded.")
                )

            # Ensure zone structures
            if "roi_templates" not in project_data or not isinstance(
                project_data.get("roi_templates"), list
            ):
                project_data["roi_templates"] = []

            existing_index, existing_entry = self._resolve_roi_template_entry(
                project_data, normalized_name
            )
            if existing_entry and not overwrite:
                raise ValueError(
                    _("Template '{name}' already exists.").format(name=normalized_name)
                )

            if existing_entry:
                slug = existing_entry.get("slug") or self._slugify(normalized_name)
            else:
                slug = self._slugify(normalized_name)
                collision = any(
                    entry.get("slug") == slug
                    for entry in project_data.get("roi_templates", [])
                    if isinstance(entry, dict)
                )
                counter = 2
                base_slug = slug
                while collision:
                    slug = f"{base_slug}-{counter}"
                    collision = any(
                        entry.get("slug") == slug
                        for entry in project_data.get("roi_templates", [])
                        if isinstance(entry, dict)
                    )
                    counter += 1

            metadata = self.roi_template_manager.save_template(
                normalized_name,
                zone_data,
                slug=slug,
                save_arena=save_arena,
                save_rois=save_rois,
                save_location="project",
                project_path=str(project_path) if project_path else None,
                overwrite=overwrite,
            )

            project_path_obj = Path(project_path)
            metadata["file"] = os.path.relpath(metadata["file"], project_path_obj)
            metadata["location"] = "project"
            metadata.setdefault("includes_arena", save_arena)
            metadata.setdefault("includes_rois", save_rois)

            if existing_entry:
                metadata["created_at"] = existing_entry.get(
                    "created_at", metadata.get("created_at")
                )

            stored_metadata = {
                "name": metadata.get("name", normalized_name),
                "slug": metadata.get("slug"),
                "file": metadata.get("file"),
                "roi_count": metadata.get("roi_count", 0),
                "updated_at": metadata.get("updated_at"),
                "created_at": metadata.get("created_at"),
                "location": metadata.get("location", "project"),
                "includes_arena": metadata.get("includes_arena", True),
                "includes_rois": metadata.get("includes_rois", True),
            }

            templates = project_data.setdefault("roi_templates", [])
            if existing_index is not None:
                templates[existing_index] = stored_metadata
            else:
                templates.append(stored_metadata)

            if persist_callback:
                persist_callback()

            return deepcopy(stored_metadata)

        metadata = self.roi_template_manager.save_template(
            normalized_name,
            zone_data,
            save_arena=save_arena,
            save_rois=save_rois,
            save_location=target_location,
            project_path=str(project_path) if project_path else None,
            custom_path=custom_path,
            overwrite=overwrite,
        )
        metadata["location"] = target_location
        return metadata

    def import_roi_template(
        self,
        project_data: dict,
        project_path: Path | str | None,
        file_path: Path | str,
        zone_data_from_dict_fn: Callable[[dict], ZoneData],
        *,
        name: str | None = None,
        persist_callback: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Import a ROI template from a JSON file.

        Args:
            project_data: The project data dictionary to modify
            project_path: Path to the project directory (None if no project loaded)
            file_path: Path to the template JSON file
            zone_data_from_dict_fn: Function to deserialize ZoneData
            name: Optional custom name for imported template
            persist_callback: Optional callback to persist project after import

        Returns:
            Template metadata dictionary

        Raises:
            FileNotFoundError: If file_path doesn't exist
            ValueError: If file is invalid
        """
        file_path = Path(file_path) if isinstance(file_path, str) else file_path
        if not file_path.exists():
            raise FileNotFoundError(str(file_path))

        with open(file_path, encoding="utf-8") as handle:
            payload = json.load(handle)

        data_block = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data_block, dict):
            raise ValueError(_("Invalid template file: the 'data' block is missing."))

        zone_data = zone_data_from_dict_fn(data_block)
        template_name = name or payload.get("name") or file_path.stem

        has_arena = bool(zone_data.polygon)
        has_rois = bool(zone_data.roi_polygons)

        project_available = bool(project_path)
        target_location: Literal["project", "global"] = "project" if project_available else "global"
        effective_persist_callback = persist_callback if project_available else None

        return self.save_roi_template(
            project_data=project_data,
            project_path=project_path or "",
            name=template_name,
            zone_data=zone_data,
            save_arena=has_arena,
            save_rois=has_rois,
            save_location=target_location,
            persist_callback=effective_persist_callback,
        )

    def load_roi_template(
        self,
        project_data: dict,
        project_path: Path | str | None,
        name: str,
        zone_data_from_dict_fn: Callable[[dict], ZoneData],
        *,
        location: Literal["project", "global", "custom"] | None = None,
        file_path: str | Path | None = None,
    ) -> ZoneData:
        """Load a ROI template by name from project or global storage.

        Args:
            project_data: The project data dictionary
            project_path: Path to the project directory
            name: Template name to load
            zone_data_from_dict_fn: Function to deserialize ZoneData
            location: Where to look ("project", "global", "custom", or None for both)
            file_path: Optional custom file path

        Returns:
            ZoneData object

        Raises:
            ValueError: If template not found or invalid
            FileNotFoundError: If template file doesn't exist
        """
        if location in (None, "project"):
            _index, entry = self._resolve_roi_template_entry(project_data, name)
            if entry:
                relative_file = entry.get("file")
                if not relative_file:
                    raise ValueError(_("The template file is not registered in the project."))

                template_path = (
                    Path(project_path) / relative_file if project_path else Path(relative_file)
                )
                if not template_path.exists():
                    raise FileNotFoundError(str(template_path))

                with open(template_path, encoding="utf-8") as handle:
                    payload = json.load(handle)

                data_block = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(data_block, dict):
                    raise ValueError(_("Invalid template content."))

                return zone_data_from_dict_fn(data_block)

            if location == "project":
                raise ValueError(
                    _("ROI template '{name}' not found in the project.").format(name=name)
                )

        template_path = Path(file_path) if file_path else None

        if template_path is None and location in (None, "global"):
            for entry in self.roi_template_manager.list_global_templates():
                if entry.get("name") == name:
                    file_candidate = entry.get("file")
                    if file_candidate:
                        template_path = Path(file_candidate)
                        break

        if template_path is None:
            raise ValueError(
                _("ROI template '{name}' not found for the requested context.").format(name=name)
            )

        if not template_path.exists():
            raise FileNotFoundError(str(template_path))

        with open(template_path, encoding="utf-8") as handle:
            payload = json.load(handle)

        data_block = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data_block, dict):
            raise ValueError(_("Invalid template content."))

        return zone_data_from_dict_fn(data_block)

    # ------------------------------------------------------------------
    # Analysis Profile Management
    # ------------------------------------------------------------------

    @staticmethod
    def _default_analysis_profile() -> dict:
        """Return the default analysis profile.

        Returns:
            Default profile dictionary
        """
        return {
            "name": "default",
            "criteria": {},
            "track_ids": [],
            "social": {"enabled": False, "radius_cm": 5.0},
        }

    def get_analysis_profiles(self, project_data: dict) -> list[dict]:
        """Get all analysis profiles from project data.

        Args:
            project_data: The project data dictionary

        Returns:
            List of analysis profile dictionaries
        """
        profiles = project_data.get("analysis_profiles")
        if not profiles:
            profiles = [self._default_analysis_profile()]
            project_data["analysis_profiles"] = profiles
        return deepcopy(profiles)

    def resolve_analysis_profile(self, project_data: dict, metadata: dict | None) -> dict:
        """Resolve which analysis profile to use based on metadata.

        Args:
            project_data: The project data dictionary
            metadata: Video metadata to match against

        Returns:
            Matched profile dictionary (or default fallback)
        """
        metadata = metadata or {}
        profiles = self.get_analysis_profiles(project_data)

        fallback = profiles[0] if profiles else self._default_analysis_profile()
        for profile in profiles:
            criteria = profile.get("criteria") or {}
            if not criteria:
                fallback = profile
                continue
            if self._profile_matches(criteria, metadata):
                return profile

        return fallback

    def _profile_matches(self, criteria: dict, metadata: dict) -> bool:
        """Check if metadata matches profile criteria.

        Args:
            criteria: Profile criteria dictionary
            metadata: Video metadata dictionary

        Returns:
            True if all criteria match, False otherwise
        """
        for key, expected_values in criteria.items():
            if expected_values in (None, [], ()):
                continue

            expected_set = {
                str(value).strip().lower()
                for value in (
                    expected_values
                    if isinstance(expected_values, list | tuple | set)
                    else [expected_values]
                )
                if value not in (None, "")
            }
            if not expected_set:
                continue

            keys_to_check = [key]
            if key in self._PROFILE_SYNONYMS:
                keys_to_check.extend(self._PROFILE_SYNONYMS[key])

            match_found = False
            for metadata_key in keys_to_check:
                if metadata_key not in metadata:
                    continue
                value = metadata.get(metadata_key)
                if value in (None, ""):
                    continue
                if isinstance(value, list | tuple | set):
                    candidates = [str(item).strip().lower() for item in value]
                else:
                    candidates = [str(value).strip().lower()]
                if any(candidate in expected_set for candidate in candidates):
                    match_found = True
                    break

            if not match_found:
                return False

        return True

    # ------------------------------------------------------------------
    # Asset Removal
    # ------------------------------------------------------------------

    @staticmethod
    def delete_file_if_exists(path: Path | str | None) -> bool:
        """Delete a file if it exists.

        Args:
            path: Path to the file to delete

        Returns:
            True if file was deleted, False otherwise
        """
        if not path:
            return False

        path = Path(path) if isinstance(path, str) else path
        try:
            os.remove(path)
            log.info("asset_manager.file_deleted", path=str(path))
            return True
        except FileNotFoundError:
            log.debug("asset_manager.file_missing", path=str(path))
            return False
        except Exception as exc:
            log.warning(
                "asset_manager.file_delete_failed",
                path=str(path),
                error=str(exc),
            )
            return False

    @staticmethod
    def video_has_asset(video_entry: dict, asset: AssetType) -> bool:
        """Check if a video entry has a specific asset type.

        Args:
            video_entry: Video entry dictionary
            asset: Asset type to check for

        Returns:
            True if asset exists, False otherwise

        Raises:
            ValueError: If asset type is unknown
        """
        parquet_files = video_entry.get("parquet_files") or {}
        multi_outputs = video_entry.get("multi_aquarium_outputs") or {}

        if asset == "arena":
            return bool(video_entry.get("has_arena") or parquet_files.get("arena"))
        if asset == "rois":
            return bool(video_entry.get("has_rois") or parquet_files.get("rois"))
        if asset == "trajectory":
            return bool(
                video_entry.get("has_trajectory")
                or parquet_files.get("trajectory")
                or any(
                    (aq.get("parquet_files") or {}).get("trajectory")
                    for aq in multi_outputs.values()
                )
            )
        if asset == "summary":
            return bool(
                video_entry.get("has_summary")
                or parquet_files.get("summary")
                or parquet_files.get("summary_excel")
                or parquet_files.get("report_docx")
                or any(
                    (aq.get("parquet_files") or {}).get("summary")
                    or (aq.get("parquet_files") or {}).get("summary_excel")
                    or (aq.get("parquet_files") or {}).get("report_docx")
                    for aq in multi_outputs.values()
                )
            )
        if asset == "video":
            return bool(video_entry.get("path"))

        raise ValueError(f"Asset type '{asset}' desconhecido.")

    @staticmethod
    def video_has_asset_for_aquarium(
        video_entry: dict | None,
        aquarium_id: int,
        asset: Literal["trajectory", "summary"],
    ) -> bool:
        """Check if a specific aquarium exposes the requested analysis asset."""
        if not video_entry:
            return False

        multi_outputs = video_entry.get("multi_aquarium_outputs") or {}
        if not multi_outputs:
            return AssetManager.video_has_asset(video_entry, asset)

        aq_data = multi_outputs.get(aquarium_id) or multi_outputs.get(str(aquarium_id)) or {}
        parquet_files = aq_data.get("parquet_files") if isinstance(aq_data, dict) else {}
        parquet_files = parquet_files if isinstance(parquet_files, dict) else {}

        if asset == "trajectory":
            return bool(parquet_files.get("trajectory"))
        if asset == "summary":
            return bool(
                parquet_files.get("summary")
                or parquet_files.get("summary_excel")
                or parquet_files.get("report_docx")
            )

        # Names a code-level asset type, never shown to the operator.
        raise ValueError(f"Unknown asset type '{asset}' for aquarium.")

    def can_remove_asset(self, video_entry: dict, asset: AssetType) -> tuple[bool, str | None]:
        """Check if an asset can be removed (dependency validation).

        Args:
            video_entry: Video entry dictionary
            asset: Asset type to check

        Returns:
            Tuple of (can_remove, error_message)
        """
        has_summary_outputs = self.video_has_asset(video_entry, "summary")

        if asset in {"arena", "rois", "trajectory"}:
            if has_summary_outputs:
                return (
                    False,
                    _(
                        "Remove the reports and summaries before deleting the arena, "
                        "the ROIs or the trajectory."
                    ),
                )
            if not self.video_has_asset(video_entry, asset):
                # One COMPLETE sentence per asset instead of splicing a noun
                # into a template: the Portuguese original had to agree in
                # gender with the spliced word ("registrada"), which no
                # substitution-based phrasing can guarantee in translation.
                missing = {
                    "arena": _("There is no arena recorded for this video."),
                    "rois": _("There are no ROIs recorded for this video."),
                    "trajectory": _("There is no trajectory recorded for this video."),
                }
                return False, missing.get(
                    asset, _("There is no {asset} recorded for this video.").format(asset=asset)
                )

        if asset == "summary" and not has_summary_outputs:
            return False, _("There are no reports or summaries to remove.")

        if asset == "video":
            if has_summary_outputs:
                return False, _("Remove the reports and summaries before deleting the video.")
            if any(
                self.video_has_asset(video_entry, cast(AssetType, dependency))
                for dependency in ("trajectory", "rois", "arena")
            ):
                return (
                    False,
                    _(
                        "Remove the arena, the ROIs and the trajectory before deleting "
                        "the video from the project."
                    ),
                )

        return True, None

    def remove_summary_asset(
        self,
        video_entry: dict,
        delete_files: bool,
    ) -> bool:
        """Remove summary assets from a video entry.

        Args:
            video_entry: Video entry dictionary to modify
            delete_files: Whether to delete the physical files

        Returns:
            True if any changes were made, False otherwise
        """
        changed = False
        parquet_files = video_entry.get("parquet_files") or {}

        for key in ("summary", "summary_excel", "report_docx"):
            file_path = parquet_files.pop(key, None)
            if file_path:
                changed = True
                if delete_files:
                    self.delete_file_if_exists(file_path)

        if video_entry.get("has_summary"):
            video_entry["has_summary"] = False
            changed = True

        return changed

    def remove_trajectory_asset(
        self,
        video_entry: dict,
        delete_files: bool,
    ) -> bool:
        """Remove trajectory assets from a video entry.

        Args:
            video_entry: Video entry dictionary to modify
            delete_files: Whether to delete the physical files

        Returns:
            True if any changes were made, False otherwise
        """
        changed = False

        parquet_files = video_entry.get("parquet_files") or {}
        trajectory_path = parquet_files.pop("trajectory", None)
        if trajectory_path:
            changed = True
            if delete_files:
                self.delete_file_if_exists(trajectory_path)

        if video_entry.get("has_trajectory"):
            video_entry["has_trajectory"] = False
            changed = True

        # Refresh complete flag
        video_entry["has_complete_data"] = bool(
            video_entry.get("has_arena")
            and video_entry.get("has_rois")
            and video_entry.get("has_trajectory")
        )

        return changed

    # ------------------------------------------------------------------
    # Phase 4.2: Additional asset removal methods
    # Extracted from ProjectManager
    # ------------------------------------------------------------------

    def remove_arena_asset(
        self,
        video_path: Path | str,
        video_entry: dict,
        delete_files: bool,
        *,
        clear_zone_data_fn: Callable[[str], None],
    ) -> bool:
        """Remove arena asset from a video entry.

        Args:
            video_path: String path to the video.
            video_entry: Video entry dictionary to modify.
            delete_files: Whether to delete physical files.
            clear_zone_data_fn: Callback to clear zone data for the video.

        Returns:
            True if any changes were made, False otherwise.
        """
        changed = False

        clear_zone_data_fn(str(video_path))
        parquet_files = video_entry.get("parquet_files") or {}

        for key in ("arena", "rois"):
            file_path = parquet_files.pop(key, None)
            if file_path:
                changed = True
                if delete_files:
                    self.delete_file_if_exists(file_path)

        if video_entry.get("has_arena"):
            video_entry["has_arena"] = False
            changed = True
        if video_entry.get("has_rois"):
            video_entry["has_rois"] = False
            changed = True

        self._refresh_complete_flag_static(video_entry)

        return changed

    def remove_rois_asset(
        self,
        video_path: Path | str,
        video_entry: dict,
        delete_files: bool,
        *,
        get_zone_data_fn: Callable[..., Any],
        save_zone_data_fn: Callable[..., None],
    ) -> bool:
        """Remove ROIs asset from a video entry.

        Args:
            video_path: String path to the video.
            video_entry: Video entry dictionary to modify.
            delete_files: Whether to delete physical files.
            get_zone_data_fn: Callback to get zone data for the video.
            save_zone_data_fn: Callback to save zone data for the video.

        Returns:
            True if any changes were made, False otherwise.
        """
        changed = False

        zone_data = get_zone_data_fn(video_path, fallback_to_global=False)
        if zone_data and zone_data.roi_polygons:
            zone_data.roi_polygons = []
            zone_data.roi_names = []
            zone_data.roi_colors = []
            save_zone_data_fn(zone_data, video_path=video_path, persist=False)
            changed = True

        parquet_files = video_entry.get("parquet_files") or {}
        roi_path = parquet_files.pop("rois", None)
        if roi_path:
            changed = True
            if delete_files:
                self.delete_file_if_exists(roi_path)

        if video_entry.get("has_rois"):
            video_entry["has_rois"] = False
            changed = True

        self._refresh_complete_flag_static(video_entry)

        return changed

    def remove_video_entry(  # noqa: C901
        self,
        video_path: Path | str,
        video_entry: dict,
        delete_files: bool,
        *,
        project_data: dict[str, Any],
        clear_zone_data_fn: Callable[[str], None],
        refresh_last_zone_source_fn: Callable[..., None],
    ) -> bool:
        """Remove a video entry and associated files from the project.

        Args:
            video_path: String path to the video.
            video_entry: Video entry dictionary.
            delete_files: Whether to delete physical files.
            project_data: The project data dictionary.
            clear_zone_data_fn: Callback to clear zone data for the video.
            refresh_last_zone_source_fn: Callback to refresh zone source after removal.

        Returns:
            True if any changes were made, False otherwise.
        """
        normalized_video_path = str(video_path).replace("\\", "/").lower()
        changed = False
        self.kept_folders = {}
        self.unreadable_notices = []

        parquet_files = dict(video_entry.get("parquet_files") or {})
        registered = self._registered_videos(project_data)
        stems = entry_stems(video_entry)
        if delete_files:
            # Delete associated parquet/output files: the ones in a folder another video
            # shares only when the name rule says they are this video's own.
            self._delete_registered_files(
                parquet_files.values(), video_path, registered, extra_stems=stems
            )
            # Delete the video file itself
            if self.delete_file_if_exists(video_path):
                changed = True

            # Delete results_dir if registered. It can be an aquarium's design folder
            # that another video shares, so it goes through the same ownership rule as
            # the aquarium folders below; a folder that is entirely this video's own is
            # removed whole, as always.
            results_dir = video_entry.get("results_dir")
            if results_dir:
                results_path = Path(results_dir)
                if results_path.exists() and results_path.is_dir():
                    try:
                        if self._remove_aquarium_folder(
                            results_path,
                            video_path,
                            registered,
                            remove_tree=lambda folder: shutil.rmtree(folder, ignore_errors=True),
                            extra_stems=stems,
                        ):
                            log.info(
                                "project_manager.results_dir_deleted",
                                results_dir=str(results_path),
                            )
                        changed = True
                    except OSError as e:
                        log.warning(
                            "project_manager.results_dir_delete_failed",
                            results_dir=str(results_path),
                            error=str(e),
                        )

            # Delete THIS video's zone parquets next to it, then the folder only if
            # nothing else is left in it. A pre-recorded project registers videos where
            # they already are, so one folder usually holds several videos (or is the
            # project root): an rmtree here deleted every sibling (F2-P-001). A live
            # session folder is removed above through its registered results_dir.
            video_dir = Path(video_path).parent
            if video_dir.exists():
                stem = Path(video_path).stem
                for prefix in ZONE_PARQUET_PREFIXES:
                    if self.delete_file_if_exists(video_dir / f"{prefix}{stem}.parquet"):
                        changed = True

                try:
                    if video_dir.is_dir() and not any(video_dir.iterdir()):
                        video_dir.rmdir()
                        log.info("project_manager.video_folder_deleted", folder=str(video_dir))
                        changed = True
                except OSError as e:
                    log.warning("project_manager.folder_cleanup_failed", error=str(e))

                # Clean empty ancestor directories (day → group) up to
                # project root to avoid accumulating empty folders.
                project_path = project_data.get("project_path")
                if project_path:
                    project_root = Path(project_path)
                    parent = video_dir.parent
                    while parent != project_root and parent != parent.parent:
                        try:
                            if parent.exists() and parent.is_dir() and not any(parent.iterdir()):
                                parent.rmdir()
                                log.info(
                                    "project_manager.empty_ancestor_deleted",
                                    folder=str(parent),
                                )
                            else:
                                break
                        except OSError:
                            break
                        parent = parent.parent

            # Delete multi-aquarium output directories if present
            # An aquarium's folder follows its DESIGN, not the video, so another video
            # can keep its results there: delete only this video's own files, and the
            # folder only if it ends up empty (TASK-089 S1b).
            multi_aq_outputs = video_entry.get("multi_aquarium_outputs", {})
            if multi_aq_outputs:
                for aq_key, aq_data in multi_aq_outputs.items():
                    aq_results_dir = aq_data.get("results_dir")
                    if aq_results_dir:
                        aq_results_path = Path(aq_results_dir)
                        if aq_results_path.exists() and aq_results_path.is_dir():
                            try:
                                if self._remove_aquarium_folder(
                                    aq_results_path,
                                    video_path,
                                    registered,
                                    remove_tree=lambda folder: shutil.rmtree(
                                        folder, ignore_errors=True
                                    ),
                                    extra_stems=stems,
                                ):
                                    log.info(
                                        "project_manager.multi_aquarium_results_dir_deleted",
                                        aquarium=aq_key,
                                        results_dir=str(aq_results_path),
                                    )
                            except OSError as e:
                                log.warning(
                                    "project_manager.multi_aquarium_results_dir_delete_failed",
                                    aquarium=aq_key,
                                    results_dir=str(aq_results_path),
                                    error=str(e),
                                )
                    # Also delete individual parquet files
                    self._delete_registered_files(
                        (aq_data.get("parquet_files") or {}).values(),
                        video_path,
                        registered,
                        extra_stems=stems,
                    )

        clear_zone_data_fn(str(video_path))

        for batch in project_data.get("batches", []):
            original_count = len(batch.get("videos", []))
            batch["videos"] = [
                item
                for item in batch.get("videos", [])
                if item.get("path", "").replace("\\", "/").lower() != normalized_video_path
            ]
            if len(batch["videos"]) != original_count:
                changed = True

        if changed:
            refresh_last_zone_source_fn(removed_path=video_path)

        return changed

    @staticmethod
    def _refresh_complete_flag_static(video_entry: dict) -> None:
        """Refresh complete data flag on a video entry."""
        video_entry["has_complete_data"] = bool(
            video_entry.get("has_arena")
            and video_entry.get("has_rois")
            and video_entry.get("has_trajectory")
        )

    # ====================================================================
    # Hierarchy cascade deletion helpers (Phase 3C.2)
    # ====================================================================

    def remove_aquarium_subject_data(
        self,
        video_entry: dict,
        aquarium_id: int,
        delete_files: bool,
        *,
        other_entries: Iterable[dict] | None = None,
    ) -> bool:
        """Remove one aquarium's data from a multi-subject video entry.

        Deletes the aquarium's results and parquet files, removes the key from
        ``multi_aquarium_outputs``, and refreshes status flags.  Does **not**
        remove the video entry itself.

        The aquarium's folder follows its DESIGN, so another video (or another
        aquarium of this one) can keep its results there: only this aquarium's own
        files are deleted, and the folder only if it ends up empty. What cannot be
        attributed is kept and named in ``removal_notices``.

        Args:
            video_entry: The video entry dictionary (mutated in place).
            aquarium_id: Integer aquarium ID to remove.
            delete_files: Whether to delete physical files on disk.
            other_entries: The project's other video entries, to tell a folder
                another video records its results in; without them only the files
                on disk tell.

        Returns:
            ``True`` if any change was made.
        """
        self.kept_folders = {}
        self.unreadable_notices = []
        ma_outputs: dict | None = video_entry.get("multi_aquarium_outputs")
        if not ma_outputs:
            return False

        # Normalize key lookup (int or str)
        aq_data = ma_outputs.get(aquarium_id) or ma_outputs.get(str(aquarium_id))
        if aq_data is None:
            return False

        # Determine canonical key for deletion
        aq_key: int | str = aquarium_id if aquarium_id in ma_outputs else str(aquarium_id)

        if delete_files:
            results_dir = aq_data.get("results_dir")
            if results_dir and os.path.isdir(results_dir):
                shares_folder = any(
                    other is not aq_data
                    and isinstance(other, dict)
                    and other.get("results_dir")
                    and os.path.normcase(os.path.abspath(str(other["results_dir"])))
                    == os.path.normcase(os.path.abspath(str(results_dir)))
                    for other in ma_outputs.values()
                )
                self._remove_aquarium_folder(
                    Path(results_dir),
                    video_entry.get("path") or "",
                    list(other_entries or []),
                    aquarium_id=aquarium_id if shares_folder else None,
                    remove_tree=self._rmtree_safe,
                    extra_stems=entry_stems(video_entry),
                )

            self._delete_registered_files(
                (aq_data.get("parquet_files") or {}).values(),
                video_entry.get("path") or "",
                list(other_entries or []),
                extra_stems=entry_stems(video_entry),
            )

        # Remove the aquarium key
        ma_outputs.pop(aq_key, None)
        # Also pop the alternative representation
        ma_outputs.pop(
            str(aquarium_id) if isinstance(aq_key, int) else int(aq_key),
            None,
        )

        # If no aquariums left, clean up multi-aquarium mode entirely
        if not ma_outputs:
            video_entry.pop("multi_aquarium_outputs", None)
            video_entry.pop("multi_aquarium_mode", None)

        # Refresh status flags based on remaining aquariums
        self._refresh_multi_aquarium_flags(video_entry)
        return True

    @staticmethod
    def _registered_videos(project_data: dict[str, Any]) -> list[dict[str, Any]]:
        """Every video entry the project's batches register."""
        return [
            video
            for batch in project_data.get("batches", []) or []
            for video in batch.get("videos", []) or []
            if isinstance(video, dict)
        ]

    def _delete_registered_files(
        self,
        paths: Iterable[Any],
        video_path: Path | str,
        registered: list[dict[str, Any]],
        *,
        extra_stems: Iterable[str] = (),
    ) -> None:
        """Delete the files an entry registers; in a folder another video shares, only its own.

        A registered path is no proof of ownership: two homonyms in one design folder
        register the same trajectory. In a shared folder a file is deleted only when
        the video's unambiguous name rule claims it; the rest is kept and named in
        ``removal_notices``. A folder nobody else uses loses its registered files as
        always.
        """
        rules: dict[str, re.Pattern[str] | None] = {}
        kept: dict[str, list[str]] = {}
        for raw in paths:
            if not raw:
                continue
            path = Path(str(raw))
            key = os.path.normcase(os.path.abspath(str(path.parent)))
            if key not in rules:
                rules[key] = self._shared_folder_rule(
                    path.parent, video_path, registered, extra_stems=extra_stems
                )
            rule = rules[key]
            if rule is not None and not rule.fullmatch(path.name):
                kept.setdefault(str(path.parent), []).append(path.name)
                continue
            self.delete_file_if_exists(path)
        for folder, names in kept.items():
            log.warning(
                "asset_manager.registered_file.shared_kept",
                folder=folder,
                video=str(video_path),
                kept=names,
            )
            self.kept_folders[folder] = None

    @staticmethod
    def _kept_notice(folder: Path | str, names: list[str]) -> str:
        return _(
            "Not deleted from '{folder}': {files}. The folder is shared with another "
            "video's results, and these files cannot be attributed to the video that "
            "was removed."
        ).format(folder=folder, files=", ".join(names))

    @staticmethod
    def _shared_folder_rule(
        folder: Path,
        video_path: Path | str,
        registered: list[dict[str, Any]],
        *,
        aquarium_id: int | None = None,
        extra_stems: Iterable[str] = (),
    ) -> re.Pattern[str] | None:
        """``None`` for a folder only this video uses, else what only this video can claim."""
        if not folder.is_dir():
            return None
        own = own_video_output(video_path, aquarium_id=aquarium_id, extra_stems=extra_stems)
        try:
            if not foreign_results(folder, video_path, registered, own=own):
                return None
        except OSError:
            return re.compile(r"(?!)")
        return unambiguous_video_output(
            video_path,
            videos_in_folder(folder, video_path, registered),
            aquarium_id=aquarium_id,
            extra_stems=extra_stems,
        )

    def _remove_aquarium_folder(
        self,
        folder: Path,
        video_path: Path | str,
        other_entries: Iterable[dict[str, Any]],
        *,
        remove_tree: Callable[[Path], object],
        aquarium_id: int | None = None,
        extra_stems: Iterable[str] = (),
    ) -> bool:
        """Delete a video's results from an aquarium folder, never another video's.

        A folder that holds nothing of another video (no foreign trajectory, no
        other registered video recording there) goes whole through ``remove_tree``,
        as it always did. A shared one loses only the files this video wrote (the
        name rule is :mod:`~zebtrack.core.services.aquarium_folder_ownership`) and
        is removed only if that empties it; what is left is named in
        ``removal_notices``. A folder that cannot be read is left alone.

        Args:
            folder: The aquarium's results folder (it exists).
            video_path: The video whose results are removed.
            other_entries: The other video entries of the project.
            remove_tree: How to delete an unshared folder.
            aquarium_id: Restrict "own" to this aquarium's files (two aquariums of
                one video can share a folder); ``None`` = every aquarium's.
            extra_stems: Other names the video's outputs carry (its ``experiment_id``).

        Returns:
            ``True`` when the folder is gone.
        """
        own = own_video_output(video_path, aquarium_id=aquarium_id, extra_stems=extra_stems)
        try:
            foreign = foreign_results(folder, video_path, other_entries, own=own)
            if not foreign:
                remove_tree(folder)
                return True
            exclusive = unambiguous_video_output(
                video_path,
                videos_in_folder(folder, video_path, other_entries),
                aquarium_id=aquarium_id,
                extra_stems=extra_stems,
            )
            mine = split_by_ownership(folder, exclusive)[0]
        except OSError as exc:
            log.warning(
                "asset_manager.aquarium_folder.unreadable", folder=str(folder), error=str(exc)
            )
            self.unreadable_notices.append(
                _("Nothing was deleted from '{folder}': it could not be read ({error}).").format(
                    folder=folder, error=str(exc) or type(exc).__name__
                )
            )
            return False

        for path in mine:
            self.delete_file_if_exists(path)
        try:
            names = sorted(path.name for path in folder.iterdir())
            if not names:
                folder.rmdir()
                return True
        except OSError as exc:
            log.warning(
                "asset_manager.aquarium_folder.cleanup_failed", folder=str(folder), error=str(exc)
            )
            return False
        log.warning(
            "asset_manager.aquarium_folder.shared_kept",
            folder=str(folder),
            video=str(video_path),
            foreign=foreign,
            kept=names,
        )
        self.kept_folders[str(folder)] = None
        return False

    def _refresh_multi_aquarium_flags(self, video_entry: dict) -> None:
        """Update has_trajectory / has_summary from remaining aquariums."""
        ma_outputs = video_entry.get("multi_aquarium_outputs")
        if not ma_outputs:
            video_entry["has_trajectory"] = False
            video_entry["has_summary"] = False
        else:
            video_entry["has_trajectory"] = any(
                (aq.get("parquet_files") or {}).get("trajectory") for aq in ma_outputs.values()
            )
            video_entry["has_summary"] = any(
                (aq.get("parquet_files") or {}).get("summary") for aq in ma_outputs.values()
            )
        self._refresh_complete_flag_static(video_entry)

    @staticmethod
    def _resolve_aquarium_entry(
        video_entry: dict,
        aquarium_id: int,
    ) -> tuple[int | str | None, dict | None]:
        """Resolve normalized aquarium key and data from multi-aquarium outputs."""
        ma_outputs: dict | None = video_entry.get("multi_aquarium_outputs")
        if not ma_outputs:
            return None, None

        if aquarium_id in ma_outputs:
            return aquarium_id, ma_outputs.get(aquarium_id)
        key_str = str(aquarium_id)
        if key_str in ma_outputs:
            return key_str, ma_outputs.get(key_str)
        return None, None

    def reset_analysis_data(
        self,
        video_entry: dict,
        *,
        delete_files: bool,
        aquarium_id: int | None = None,
    ) -> bool:
        """Reset analysis artifacts while preserving arena/ROIs and aquarium drawings."""
        ma_outputs = video_entry.get("multi_aquarium_outputs") or {}
        if ma_outputs:
            if aquarium_id is None:
                target_keys = list(ma_outputs.keys())
            else:
                key, aq_data = self._resolve_aquarium_entry(video_entry, aquarium_id)
                if key is None or aq_data is None:
                    return False
                target_keys = [key]

            changed = False
            for key in target_keys:
                aq_data = ma_outputs.get(key)
                if not isinstance(aq_data, dict):
                    continue
                parquet_files = aq_data.get("parquet_files") or {}
                for field in ("trajectory", "summary", "summary_excel", "report_docx"):
                    file_path = parquet_files.pop(field, None)
                    if file_path is not None:
                        changed = True
                        if delete_files:
                            self.delete_file_if_exists(file_path)

            if changed:
                self._refresh_multi_aquarium_flags(video_entry)
            return changed

        changed_summary = self.remove_summary_asset(video_entry, delete_files)
        changed_trajectory = self.remove_trajectory_asset(video_entry, delete_files)
        return changed_summary or changed_trajectory

    def clear_aquarium_subject_binding(
        self,
        video_entry: dict,
        aquarium_id: int,
        *,
        delete_analysis_data: bool,
        delete_files: bool,
    ) -> bool:
        """Clear subject binding for one aquarium while preserving aquarium geometry."""
        key, aq_data = self._resolve_aquarium_entry(video_entry, aquarium_id)
        if key is None or aq_data is None:
            return False

        changed = False
        if delete_analysis_data:
            changed = (
                self.reset_analysis_data(
                    video_entry,
                    delete_files=delete_files,
                    aquarium_id=aquarium_id,
                )
                or changed
            )

        if aq_data.get("subject_id"):
            aq_data["subject_id"] = ""
            changed = True

        metadata = video_entry.get("metadata")
        if isinstance(metadata, dict):
            subject_entries = metadata.get("subject_entries")
            if isinstance(subject_entries, list):
                for entry in subject_entries:
                    if not isinstance(entry, dict):
                        continue
                    raw_aq = entry.get("aquarium_id")
                    if raw_aq is None:
                        continue
                    if int(raw_aq) == int(aquarium_id) and entry.get("subject"):
                        entry["subject"] = ""
                        changed = True

        return changed

    @staticmethod
    def _rmtree_safe(path: str | Path, retries: int = 3) -> bool:
        """``shutil.rmtree`` with OneDrive-safe retry and chmod unlock."""
        import shutil
        import stat
        import time

        def _on_rm_error(func: Any, fpath: str | Path, _exc_info: Any) -> None:
            try:
                os.chmod(fpath, stat.S_IWRITE)
                func(fpath)
            except OSError:
                pass

        for attempt in range(retries):
            try:
                shutil.rmtree(path, onerror=_on_rm_error)
                return True
            except OSError:
                if attempt < retries - 1:
                    time.sleep(0.5)
        log.warning("asset_manager.rmtree_failed", path=str(path))
        return False
