"""Validation logic for ApplicationGUI.

Extracted from gui.py to reduce God Object complexity.
Handles field validation, form validation, requirement checks, pre-conditions,
data preparation, and formatting helpers.
"""

from __future__ import annotations

import copy
import os
import re
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from zebtrack.core.detection import ZoneData
from zebtrack.core.services import trial_policy, trial_view
from zebtrack.i18n import _
from zebtrack.settings import Settings
from zebtrack.ui.sentinels import (
    day_prefix,
    no_day_label,
    no_group_label,
    not_reported_label,
)
from zebtrack.ui.terminology import animal_model_of_gui, term
from zebtrack.utils.report_files import find_block_partial_report_files

if TYPE_CHECKING:
    from zebtrack.ui.components.dialog_manager import DialogManager

log = structlog.get_logger()

# Status symbols and metadata (shared constants)
STATUS_SYMBOLS = {
    "arena": "\U0001f3df",  # 🏟
    "rois": "\U0001f3af",  # 🎯
    "trajectory": "\U0001f9ed",  # 🧭
    "summary": "\u03a3",  # Σ
}


def project_status_meta() -> dict[str, tuple[str, str]]:
    """Status key -> (icon, displayed label) for the project overview.

    A function, not a module constant: a dict built at import time would
    freeze the labels before a language is installed. ``gui.py`` used to
    carry a byte-identical copy of this table; it now imports this one.
    """
    return {
        "pending": ("⏳", _("Pending")),
        "processing": ("🔁", _("Processing")),
        "processed": ("📦", _("With data")),
        "complete": ("✅", _("Completed")),
        "failed": ("⚠️", _("Failed")),
    }


class ValidationManager:
    """Manages validation logic for ApplicationGUI."""

    def __init__(
        self,
        gui,
        settings_obj: Settings | None = None,
        *,
        dialog_manager: DialogManager | None = None,
    ):
        """Initialize ValidationManager.

        Args:
            gui: Reference to ApplicationGUI instance
            settings_obj: Settings instance for dependency injection
            dialog_manager: Optional DialogManager for dependency injection.
        """
        self.gui = gui
        self._settings = settings_obj
        self._dialog_manager = dialog_manager

    @property
    def dialog_manager(self) -> DialogManager:
        """Return injected DialogManager or fall back to gui.dialog_manager."""
        return self._dialog_manager or self.gui.dialog_manager

    # ========================================================================
    # Main Validation and Preparation Methods
    # ========================================================================

    @staticmethod
    def _deep_merge_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        """Deep merge two dictionaries.

        Args:
            base: Base dictionary
            override: Override dictionary

        Returns:
            Merged dictionary
        """
        result = copy.deepcopy(base)
        for key, value in override.items():
            if isinstance(value, dict) and key in result and isinstance(result[key], dict):
                result[key] = ValidationManager._deep_merge_dicts(result[key], value)
            else:
                result[key] = value
        return result

    def prepare_overview_hierarchy_for_widget(self, all_videos: list[dict]) -> dict:
        """Prepare hierarchy data in the format expected by ProjectOverviewWidget.

        Args:
            all_videos: List of video dictionaries with metadata

        Returns:
            Dictionary with 'groups' list containing formatted hierarchy
        """
        hierarchy = self._build_video_hierarchy_data(all_videos, "")
        animal = animal_model_of_gui(self.gui)
        trial_data = self.trial_project_data()
        trial_warnings = trial_view.collect_trial_warnings(all_videos, trial_data)

        groups_list = []

        for group_id, group_data in sorted(
            hierarchy.items(), key=lambda item: str(item[1]["display"]).lower()
        ):
            days_dict = group_data.get("days") or {}
            # Flatten: days_dict is {day_id: {subject_id: [videos]}}
            group_entries = [
                entry
                for subjects in days_dict.values()
                for videos in subjects.values()
                for entry in videos or []
            ]
            if not group_entries:
                continue

            # Calculate group-level summaries
            group_counts: Counter = Counter(
                (str(entry.get("status") or "pending")).strip().lower() for entry in group_entries
            )
            status_summary = self.format_status_summary(group_counts)
            data_summary = self.summarize_batch_data(group_entries)

            # Prepare days list for this group
            days_list = []
            for day_id, subjects_dict in sorted(
                days_dict.items(), key=lambda item: self._video_sort_key(item[0])
            ):
                subjects_dict = subjects_dict or {}
                if not subjects_dict:
                    continue

                # Flatten day entries for summary
                day_entries = [entry for videos in subjects_dict.values() for entry in videos or []]
                if not day_entries:
                    continue

                # Calculate day-level summaries
                day_counts: Counter = Counter(
                    (str(entry.get("status") or "pending")).strip().lower() for entry in day_entries
                )
                day_status = self.format_status_summary(day_counts)
                day_data = self.summarize_batch_data(day_entries)
                sample_metadata = day_entries[0].get("metadata") if day_entries else None
                day_title = self._build_day_title(day_id, sample_metadata)

                # Prepare subjects list for this day
                subjects_list = []
                for subject_id, entries in sorted(
                    subjects_dict.items(),
                    key=lambda item: self._video_sort_key(item[0]),
                ):
                    entries = entries or []
                    if not entries:
                        continue

                    subject_label = self.format_subject_label(subject_id)

                    # Calculate subject-level summaries
                    subj_counts: Counter = Counter(
                        (str(e.get("status") or "pending")).strip().lower() for e in entries
                    )
                    subj_status = self.format_status_summary(subj_counts)
                    subj_data = self.summarize_batch_data(entries)
                    subj_status = self._with_trial_progress(subj_status, entries, trial_data)

                    # Prepare videos list for this subject
                    videos_list = []
                    # The Trial level (empty without trials): which video ids and entries
                    # belong to each trial, so the widget can hang them under its node.
                    trial_video_ids: dict[int, list[str]] = {}
                    trial_entries: dict[int, list[dict]] = {}
                    for entry in sorted(
                        entries,
                        key=self._trial_then_filename,
                    ):
                        path = entry.get("path") or ""
                        filename = entry.get("filename") or (
                            os.path.basename(path) if path else _("(no file)")
                        )
                        metadata = entry.get("metadata") or {}
                        meta_snippet = self.format_video_metadata(metadata)
                        entry_trial = entry.get("resolved_trial")
                        if entry_trial is not None:
                            meta_snippet = f"{meta_snippet} T:{entry_trial}".strip()

                        display_name = f"🎬 {filename}"
                        if meta_snippet:
                            display_name = f"{display_name} [{meta_snippet}]"
                        display_name += self.trial_warning_suffix(path, trial_warnings)

                        status_key = str(entry.get("status") or "pending").strip().lower()
                        status_display = self.format_status_label(status_key)
                        data_badges = self.format_data_badges(entry)

                        # Generate unique video ID
                        is_multi_subject_entry = entry.get("is_multi_subject_entry", False)
                        multi_subject_index = entry.get("multi_subject_index", 0)
                        if path:
                            if is_multi_subject_entry:
                                video_id = f"video_{path}_sub_{multi_subject_index}"
                            else:
                                video_id = f"video_{path}"
                        else:
                            video_id = (
                                f"video_{group_id}_{day_id}_{subject_id}"
                                f"_{len(self.gui._overview_video_index)}"
                            )

                        videos_list.append(
                            {
                                "id": video_id,
                                "display_name": display_name,
                                "status": status_display,
                                "data_badges": data_badges,
                                "path": path,
                            }
                        )

                        # Store in video index for lookups
                        if path:
                            self.gui._overview_video_index[path] = dict(entry)

                        if entry_trial is not None:
                            trial_video_ids.setdefault(entry_trial, []).append(video_id)
                            trial_entries.setdefault(entry_trial, []).append(entry)

                    subject_node: dict[str, Any] = {
                        "id": subject_id,
                        "label": term("subject.label", animal, label=subject_label),
                        "status": subj_status,
                        "data": subj_data,
                        "videos": videos_list,
                    }
                    if trial_entries:
                        subject_node["trials"] = self._overview_trial_nodes(
                            trial_entries, trial_video_ids
                        )
                    subjects_list.append(subject_node)

                partial_reports = []
                project_path = getattr(self.gui.controller.project_manager, "project_path", None)
                if project_path:
                    group_candidates = {
                        str(group_id).strip(),
                        str(group_data["display"]).strip(),
                    }
                    partial_report_files = find_block_partial_report_files(
                        project_path,
                        day_id=day_id,
                        group_candidates=group_candidates,
                    )
                    partial_reports = [
                        {
                            "id": f"partial_{group_id}_{day_id}_{index}",
                            "label": (
                                f"📊 {file_path.name}"
                                if file_path.suffix.lower() == ".xlsx"
                                else f"📝 {file_path.name}"
                            ),
                            "file_name": file_path.name,
                            "file_path": str(file_path),
                        }
                        for index, file_path in enumerate(partial_report_files)
                    ]

                # Add day to list
                days_list.append(
                    {
                        "id": day_id,
                        "title": day_title,
                        "status": day_status,
                        "data": day_data,
                        "subjects": subjects_list,
                        "partial_reports": partial_reports,
                    }
                )

            # Add group to list
            groups_list.append(
                {
                    "id": group_id,
                    "display": group_data["display"],
                    "status_summary": status_summary,
                    "data_summary": data_summary,
                    "days": days_list,
                }
            )

        # The animal model rides along so the overview widget (which knows no project)
        # words its fallback subject label with the right emoji.
        return {"groups": groups_list, "terms_model": animal.value}

    def check_live_project_calibration(self) -> None:
        """Check if Live project needs calibration and prompt user automatically.

        This is called when opening a Live project to ensure zone configuration
        is set up before analysis.
        """
        if self.gui.controller.project_manager.get_project_type() != "live":
            return

        zone_data = self.get_zone_data_for_active_context()
        if not zone_data or not zone_data.polygon:
            log.info("ui.live_calibration.auto_prompt")

            response = self.dialog_manager.ask_ok_cancel(
                _("Automatic Calibration"),
                term("zones.no_arena_live_prompt", animal_model_of_gui(self.gui)),
            )

            if response:
                log.info("ui.live_calibration.auto_accepted")
                # Switch to zone configuration tab
                if hasattr(self.gui, "notebook") and hasattr(self.gui, "zone_tab_frame"):
                    self.gui.notebook.select(self.gui.zone_tab_frame)

                # Show guidance message
                self.dialog_manager.show_info(
                    _("Main Arena Configuration"),
                    term("zones.no_arena_live_steps", animal_model_of_gui(self.gui)),
                )
            else:
                log.info("ui.live_calibration.auto_declined")

    def compose_single_video_runtime_config(self) -> dict | None:
        """Collect the latest single-video settings before starting processing.

        Validates that intervals are positive integers.

        Returns:
            Configuration dictionary, or None if validation fails
        """
        if not self.gui.pending_single_video_config:
            return None

        config = dict(self.gui.pending_single_video_config)

        # Prefer values from the new zone controls component when available
        zone_controls = getattr(self.gui, "zone_controls", None)
        if zone_controls:
            analysis_var = zone_controls.analysis_interval_var.get()
            stabilization_var = zone_controls.stabilization_frames_var.get()
        else:
            analysis_var = self.gui.analysis_interval_var.get()
            stabilization_var = self.gui.stabilization_frames_var.get()

        try:
            analysis_interval = int(analysis_var)
            if analysis_interval <= 0:
                raise ValueError
            stabilization_frames = int(stabilization_var)
            if stabilization_frames <= 0:
                raise ValueError
        except (TypeError, ValueError):
            self.dialog_manager.show_error(
                _("Error"),
                _("The intervals must be positive integers (analysis and stabilisation)."),
            )
            return None

        config["analysis_interval_frames"] = analysis_interval
        # The preview redraws on the frames that were analysed — one number, not
        # two. Written explicitly so a stale ``display_interval_var`` (the field
        # is no longer editable) cannot reach the pipeline.
        config["display_interval_frames"] = analysis_interval
        config["stabilization_frames"] = stabilization_frames

        return config

    # ========================================================================
    # Zone and Template Validation
    # ========================================================================

    # ========================================================================
    # Zone and Template Validation
    # ========================================================================

    def has_zones(self, video_path: str | Path) -> bool:
        """Check if a video has defined zones.

        Args:
            video_path: Path to the video file.

        Returns:
            True if zones exist, False otherwise.
        """
        if not self.gui.project_manager:
            return False

        return self.gui.project_manager.has_arena_data(video_path)

    def get_zone_data_for_active_context(self) -> ZoneData:
        """Get zone data for the currently active context (video or global).

        Returns:
            ZoneData object, potentially empty if no zone data exists
        """
        pm = getattr(self.gui.controller, "project_manager", None)
        if pm is None:
            return ZoneData()

        active_video = pm.get_active_zone_video()
        if not active_video:
            pending_video = getattr(self.gui, "pending_single_video_path", None)
            active_video = pending_video

        # v2.3.1: For Live projects, always fallback to global detection_zones
        # since zones are defined once for the entire project, not per-video
        is_live_project = pm.get_project_type() == "live"

        if active_video:
            try:
                zone_data = pm.get_zone_data(
                    video_path=active_video,
                    fallback_to_global=is_live_project,  # v2.3.1: Fallback for Live projects
                )
            except (OSError, ValueError, KeyError):
                log.warning("validation.get_zone_data.fallback", video=str(active_video))
                zone_data = ZoneData()

            if zone_data and (zone_data.polygon or zone_data.roi_polygons):
                return zone_data

        return pm.get_zone_data()

    # ========================================================================
    # Formatting and Display Methods
    # ========================================================================

    def format_status_label(self, status_key: str) -> str:
        """Format status key into display label with icon.

        Args:
            status_key: Status identifier

        Returns:
            Formatted status string with icon
        """
        icon, label = self._get_status_meta(status_key)
        return f"{icon} {label}"

    def format_status_summary(self, counts: Counter) -> str:
        """Format status counts into summary string.

        Args:
            counts: Counter of items by status

        Returns:
            Formatted summary string
        """
        status_meta = project_status_meta()
        parts: list[str] = []
        for key, (icon, _label) in status_meta.items():
            value = counts.get(key, 0)
            if value:
                parts.append(f"{icon} {value}")

        others = sum(count for status, count in counts.items() if status not in status_meta)
        if others:
            parts.append(f"+ {others}")

        return " | ".join(parts) if parts else "-"

    @staticmethod
    def format_status_ratio(symbol_key: str, completed: int, total: int) -> str:
        """Format completion ratio with status symbol.

        Args:
            symbol_key: Key for STATUS_SYMBOLS
            completed: Number completed
            total: Total number

        Returns:
            Formatted ratio string
        """
        symbol = STATUS_SYMBOLS[symbol_key]
        safe_total = max(total, 0)
        clamped_completed = max(0, min(completed, safe_total)) if safe_total else 0
        if safe_total:
            return f"{symbol} {clamped_completed}/{safe_total}"
        return f"{symbol} 0/0"

    def summarize_batch_data(self, videos: list[dict]) -> str:
        """Summarize data availability across a batch of videos.

        Args:
            videos: List of video dictionaries

        Returns:
            Formatted summary string with data badges
        """
        if not videos:
            return "-"

        total = len(videos)
        arena_count = sum(1 for video in videos if video.get("has_arena"))
        roi_count = sum(1 for video in videos if video.get("has_rois"))
        traj_count = sum(1 for video in videos if video.get("has_trajectory"))
        complete_count = sum(
            1
            for video in videos
            if video.get("has_complete_data")
            or (video.get("has_arena") and video.get("has_rois") and video.get("has_trajectory"))
        )

        return (
            f"{self.format_status_ratio('arena', arena_count, total)}    "
            f"{self.format_status_ratio('rois', roi_count, total)}    "
            f"{self.format_status_ratio('trajectory', traj_count, total)}    "
            f"{self.format_status_ratio('summary', complete_count, total)}"
        )

    def format_data_badges(self, video: dict) -> str:
        """Format data availability badges for a video.

        Args:
            video: Video dictionary with data flags

        Returns:
            Formatted badges string
        """
        has_arena = bool(video.get("has_arena"))
        has_rois = bool(video.get("has_rois"))
        has_trajectory = bool(video.get("has_trajectory"))
        has_complete = bool(video.get("has_complete_data")) or (
            has_arena and has_rois and has_trajectory
        )

        markers = [
            self.format_status_token(has_arena, "arena"),
            self.format_status_token(has_rois, "rois"),
            self.format_status_token(has_trajectory, "trajectory"),
            self.format_status_token(has_complete, "summary"),
        ]
        return "    ".join(markers)

    def format_video_metadata(self, metadata: dict) -> str:
        """Format video metadata into compact display string.

        Args:
            metadata: Metadata dictionary

        Returns:
            Formatted metadata string (e.g., "G:1 D:03 S:05")
        """
        if not metadata:
            return ""

        parts: list[str] = []
        group = metadata.get("group")
        if group not in (None, ""):
            parts.append(f"G:{group}")

        day = metadata.get("day")
        if day not in (None, ""):
            day_display = metadata.get("day_label") or self._format_day_display(day)
            parts.append(f"D:{day_display or day}")

        subject = metadata.get("subject")
        if subject not in (None, ""):
            parts.append(f"S:{self.format_subject_label(subject)}")

        return " ".join(parts)

    # ========================================================================
    # Trials (TASK-089): what the views say about the fourth dimension
    # ========================================================================

    def trial_project_data(self) -> Mapping[str, Any] | None:
        """The open project's data when it declares trials, else ``None``.

        ``None`` is how every view below reads "no trials": it draws exactly what it
        drew before the dimension existed. Anything that is not a mapping (a view
        built before a project is open) also reads as no trials.
        """
        controller = getattr(self.gui, "controller", None)
        project_manager = getattr(controller, "project_manager", None) if controller else None
        project_data = getattr(project_manager, "project_data", None)
        if isinstance(project_data, Mapping) and trial_policy.trials_enabled(project_data):
            return project_data
        return None

    def _overview_trial_nodes(
        self,
        trial_entries: dict[int, list[dict]],
        trial_video_ids: dict[int, list[str]],
    ) -> list[dict[str, Any]]:
        """One overview node per trial of a subject, in numeric order.

        ``video_ids`` points into the subject's flat ``videos`` list (which stays whole,
        so a reader that knows nothing of trials still sees every video); the widget
        uses it to hang each video under its trial. A subject in a project without
        trials never reaches this method.
        """
        return [
            {
                "id": trial,
                "label": f"🔁 {trial_view.trial_title(trial)}",
                "status": self.format_status_summary(
                    Counter(
                        (str(entry.get("status") or "pending")).strip().lower()
                        for entry in trial_entries[trial]
                    )
                ),
                "data": self.summarize_batch_data(trial_entries[trial]),
                "video_ids": trial_video_ids[trial],
            }
            for trial in sorted(trial_entries)
        ]

    def _with_trial_progress(
        self, status: str, entries: list[dict], project_data: Mapping[str, Any] | None
    ) -> str:
        """Append ``Trials: done/total`` to a subject's status when it has trials.

        A trial is done when one of its videos has a trajectory. Without trials the
        status is returned untouched.
        """
        carrying = [e for e in entries if e.get("resolved_trial") is not None]
        if not carrying:
            return status
        seen = [e["resolved_trial"] for e in carrying]
        done = {e["resolved_trial"] for e in carrying if e.get("has_trajectory")}
        label = trial_view.trials_recorded_label(
            len(done), trial_view.planned_trial_count(project_data, seen)
        )
        return f"{status} | {label}" if status and status != "-" else label

    @staticmethod
    def _trial_then_filename(entry: dict) -> tuple[int, str]:
        """Sort key of a hierarchy video: its trial, then its file name.

        Without trials every video has trial ``0`` here, so the order is the file name's,
        as it always was.
        """
        return (entry.get("resolved_trial") or 0, entry.get("filename", ""))

    @staticmethod
    def trial_warning_suffix(path: object, warnings: trial_view.TrialWarnings) -> str:
        """`` ⚠️ ...`` for a video the trial warnings name, else ``""``."""
        if not path or not warnings:
            return ""
        text = str(path)
        parts: list[str] = []
        if text in warnings.defaulted_paths:
            parts.append(_("trial 1 assumed: no trial was recorded or found"))
        if text in warnings.duplicate_paths:
            parts.append(_("another video has the same trial"))
        return f" ⚠️ {'; '.join(parts)}" if parts else ""

    @staticmethod
    def format_status_token(has_parquet: bool, symbol_key: str) -> str:
        """Format status token with checkmark or X.

        Args:
            has_parquet: Whether data exists
            symbol_key: Key for STATUS_SYMBOLS

        Returns:
            Formatted token string
        """
        symbol = STATUS_SYMBOLS[symbol_key]
        return f"{symbol} ✓" if has_parquet else f"{symbol} ✗"

    @staticmethod
    def format_subject_label(value) -> str:
        """Format subject value into consistent label.

        Args:
            value: Subject identifier (int, float, or string)

        Returns:
            Formatted subject label (e.g., "05" or "??")
        """
        if value is None:
            return "??"
        if isinstance(value, int):
            return f"{value:02d}"
        if isinstance(value, float) and value.is_integer():
            return f"{int(value):02d}"
        value_str = str(value).strip()
        if not value_str:
            return "??"
        if value_str.isdigit():
            try:
                return f"{int(value_str):02d}"
            except ValueError:
                return value_str
        return value_str

    @staticmethod
    def format_day_display(value) -> str:
        """Format day value into consistent display format.

        Args:
            value: Day identifier (int, float, or string)

        Returns:
            Formatted day label (e.g., "03" or the localized "No Day")
        """
        if value in (None, ""):
            return ""
        if isinstance(value, int | float) and not isinstance(value, bool):
            try:
                return f"{int(value):02d}"
            except (TypeError, ValueError):
                return str(value)
        value_str = str(value).strip()
        if not value_str:
            return ""
        lower_value = value_str.lower()
        # "sem dia" is what existing projects and metadata already contain; it is
        # recognized on input and rendered through the localized label.
        if lower_value in ("sem dia", no_day_label().lower()):  # i18n: not-ui
            return no_day_label()
        match = re.search(r"(\d+)", value_str)
        if match:
            try:
                return f"{int(match.group(1)):02d}"
            except ValueError:
                return value_str
        return value_str

    # ========================================================================
    # Internal Helper Methods
    # ========================================================================

    @staticmethod
    def _get_status_meta(status_key: str) -> tuple[str, str]:
        """Get status icon and label for a status key.

        Args:
            status_key: Status identifier

        Returns:
            Tuple of (icon, label)
        """
        if status_key == "total":
            return "🧮", _("Total")
        if status_key == "arena":
            return STATUS_SYMBOLS["arena"], _("Arena")
        if status_key == "rois":
            return STATUS_SYMBOLS["rois"], _("ROIs")
        if status_key == "trajectory":
            return STATUS_SYMBOLS["trajectory"], _("Trajectory")
        if status_key == "summary":
            return STATUS_SYMBOLS["summary"], _("Summary")
        return project_status_meta().get(status_key, ("•", status_key.title()))

    @staticmethod
    def _video_sort_key(value):
        """Generate sort key for video/subject identifiers.

        Args:
            value: Identifier to sort

        Returns:
            Tuple of (type_priority, sort_value)
        """
        try:
            return (0, int(value))
        except (TypeError, ValueError):
            value_str = str(value) if value is not None else ""
            return (1, value_str.lower())

    def _normalize_day_id(self, value) -> str:
        """Normalize day identifier to consistent format for grouping.

        v2.3.1: Ensures all day formats are converted to "Dia_N" for consistent
        tree node grouping. Handles: "Dia_1", "Dia 1", 1, "1", etc.

        Args:
            value: Day identifier in any format

        Returns:
            Normalized day ID string (e.g., "Dia_1", "Dia_2", or "Sem Dia")
        """
        if value in (None, "", "None"):
            return "Sem Dia"

        # Already in correct format
        if isinstance(value, str) and value.startswith("Dia_"):
            return value

        # Handle integer
        if isinstance(value, int):
            return f"Dia_{value}"

        # Handle string
        value_str = str(value).strip()
        if not value_str or value_str.lower() == "sem dia":  # i18n: not-ui — day id space
            return "Sem Dia"

        # Try to extract numeric day
        match = re.search(r"(\d+)", value_str)
        if match:
            try:
                day_num = int(match.group(1))
                return f"Dia_{day_num}"
            except ValueError:
                log.debug("validation.format_day.parse_error", value=value_str, exc_info=True)

        # Fallback: use original value
        return f"Dia_{value_str}"

    def _format_day_display(self, value) -> str:
        """Format day value (wrapper for static method).

        Args:
            value: Day identifier

        Returns:
            Formatted day label
        """
        return self.format_day_display(value)

    def _build_day_title(self, day_value, metadata: dict | None = None) -> str:
        """Build day title with proper formatting.

        Args:
            day_value: Day identifier
            metadata: Optional metadata dictionary

        Returns:
            Formatted day title (e.g., "Day 03")
        """
        metadata = metadata or {}
        candidate = metadata.get("day_label") or ""
        if not candidate and metadata.get("day") is not None:
            candidate = self._format_day_display(metadata.get("day"))
        if not candidate:
            candidate = self._format_day_display(day_value)
        if not candidate:
            base_value = day_value if day_value not in (None, "") else None
            candidate = str(base_value) if base_value is not None else no_day_label()
        candidate_str = str(candidate).strip()
        if not candidate_str:
            candidate_str = no_day_label()
        if candidate_str.lower() in ("sem dia", no_day_label().lower()):  # i18n: not-ui
            return no_day_label()
        # Do not prefix twice. Both spellings are checked because existing
        # metadata may already carry a Portuguese "Dia N" day_label.
        if candidate_str.lower().startswith(("dia ", f"{day_prefix().lower()} ")):  # i18n: not-ui
            return candidate_str
        return f"{day_prefix()} {candidate_str}"

    def resolve_group_display(self, metadata: dict) -> str:
        """Resolve group display name from metadata fields.

        Args:
            metadata: Metadata dictionary containing group information

        Returns:
            Formatted group display name, or the localized "No Group" if not found
        """
        for key in (
            "group_display_name",
            "group_label",
            "group_name",
            "group_id",
            "group",
        ):
            value = metadata.get(key)
            if value not in (None, "", "None"):
                text = str(value).strip()
                if text:
                    return text
        return no_group_label()

    def resolve_day_display(self, metadata: dict) -> str:
        """Resolve day display name from metadata fields.

        Args:
            metadata: Metadata dictionary containing day information

        Returns:
            Formatted day display name, or the localized "No Day" if not found
        """
        # Both prefixes are recognized: existing metadata may already carry a
        # Portuguese "Dia N" label written by an earlier version.
        known_prefixes = ("dia", day_prefix().lower())

        for key in ("day_label", "day_display_name"):
            value = metadata.get(key)
            if value not in (None, "", "None"):
                text = str(value).strip()
                if text:
                    if text.lower().startswith(known_prefixes):
                        return text
                    return f"{day_prefix()} {text}"

        for key in ("day", "day_id", "dia"):
            value = metadata.get(key)
            if value not in (None, "", "None"):
                formatted = self._format_day_display(value)
                if formatted.lower() in ("sem dia", no_day_label().lower()):  # i18n: not-ui
                    return no_day_label()
                return f"{day_prefix()} {formatted}"

        return no_day_label()

    def _build_video_hierarchy_data(
        self,
        all_videos: list[dict],
        search_text: str,
    ) -> dict[str, dict]:
        """Build hierarchical data structure for videos grouped by group, day, and subject.

        Now supports multi-subject files by expanding them into separate entries.

        Args:
            all_videos: List of video dictionaries
            search_text: Optional search filter

        Returns:
            Nested dictionary:
            ``{group_id: {display, days: {day_id: {subject_id: [videos]}}}}``
        """
        hierarchy: dict[str, dict] = {}

        normalized = search_text.strip().lower()
        trial_data = self.trial_project_data()

        for video in all_videos:
            metadata = video.get("metadata") or {}
            # The trial belongs to the VIDEO: every subject of a multi-subject video
            # shares it. ``None`` in a project without trials (nothing is added).
            video_trial = trial_policy.resolve_entry_trial(video, trial_data)

            # Check for multi-subject video
            is_multi_subject = metadata.get("is_multi_subject", False)
            subject_entries = metadata.get("subject_entries", [])

            if is_multi_subject and len(subject_entries) > 1:
                # Expand multi-subject video into multiple entries
                for idx, entry in enumerate(subject_entries):
                    self._add_video_entry_to_hierarchy(
                        hierarchy,
                        video,
                        metadata,
                        normalized,
                        subject_override=entry.get("subject"),
                        group_override=entry.get("group"),
                        day_override=entry.get("day"),
                        is_multi_subject_entry=True,
                        multi_subject_index=idx,
                        resolved_trial=video_trial,
                    )
            else:
                # Single subject video - normal processing
                self._add_video_entry_to_hierarchy(
                    hierarchy,
                    video,
                    metadata,
                    normalized,
                    resolved_trial=video_trial,
                )

        self._add_live_planned_session_placeholders(
            hierarchy=hierarchy,
            all_videos=all_videos,
            normalized_search=normalized,
        )

        return hierarchy

    @staticmethod
    def _normalize_subject_session_key(value: Any) -> str:
        """Normalize subject values for planned-vs-recorded key matching.

        The planned placeholder is labelled ``"01"`` while a live session records
        ``"1"`` (and a project file may hold ``1`` or ``1.0``): all are one subject,
        through ``trial_policy.subject_key``, the rule the trial views and the
        reports use. Text labels still compare case-insensitively.
        """
        if value in (None, "", "None"):
            return ""
        return trial_policy.subject_key(value).lower()

    def _add_live_planned_session_placeholders(
        self,
        *,
        hierarchy: dict[str, dict],
        all_videos: list[dict],
        normalized_search: str,
    ) -> None:
        """Inject planned live sessions into hierarchy before first recordings.

        For live projects, the grid has a designed schedule (groups x days x
        subjects). The video tree previously showed only recorded videos,
        leaving users with an empty hierarchy before first capture.
        """
        controller = getattr(self.gui, "controller", None)
        pm = getattr(controller, "project_manager", None) if controller else None
        if pm is None or pm.get_project_type() != "live":
            return

        project_data = pm.project_data or {}
        groups_raw = project_data.get("groups") or []
        groups: list[str] = [str(g).strip() for g in groups_raw if str(g).strip()]
        if not groups:
            return

        try:
            total_days = int(project_data.get("experiment_days") or 0)
            subjects_per_group = int(project_data.get("subjects_per_group") or 0)
        except (TypeError, ValueError):
            return

        if total_days <= 0 or subjects_per_group <= 0:
            return

        # Live zones are GLOBAL (single camera): they are defined once for the
        # whole project (project_data["detection_zones"]), not per recorded
        # video. Reflect that project-wide arena/ROI status on every planned
        # placeholder instead of hardcoding False — otherwise the video
        # selector and the per-video grid keep showing "—" even after the user
        # concludes zone definition. Computed once here, reused for all rows.
        planned_has_arena = False
        planned_has_rois = False
        try:
            global_zone = pm.get_zone_data(fallback_to_global=True)
            planned_has_arena = bool(global_zone and global_zone.polygon)
            planned_has_rois = bool(global_zone and global_zone.roi_polygons)
        except (OSError, ValueError, KeyError, AttributeError) as exc:
            log.warning(
                "validation_manager.planned_placeholders.global_zone_lookup_failed",
                error=str(exc),
                exc_info=True,
            )

        # With trials a planned session is one per trial (``trials_per_day``); without,
        # one per subject, exactly as before.
        trial_data = self.trial_project_data()
        planned_trials: tuple[int | None, ...] = (None,)
        per_day = trial_policy.trials_per_day(trial_data)
        if per_day is not None:
            planned_trials = tuple(range(1, per_day + 1))

        recorded_keys: set[tuple[str, str, str]] = set()
        recorded_trial_keys: set[tuple[str, str, str, int]] = set()
        for video in all_videos:
            metadata = video.get("metadata") or {}
            group_value = metadata.get("group") or video.get("group")
            day_value = metadata.get("day") or video.get("day")
            subject_value = (
                metadata.get("subject") or metadata.get("subject_id") or video.get("subject")
            )

            if group_value in (None, "") or day_value in (None, ""):
                continue

            group_key = str(group_value).strip()
            day_key = self._normalize_day_id(day_value)
            subject_key = self._normalize_subject_session_key(subject_value)
            recorded_keys.add((group_key, day_key, subject_key))
            recorded_trial = trial_policy.resolve_entry_trial(video, trial_data)
            if recorded_trial is not None:
                recorded_trial_keys.add((group_key, day_key, subject_key, recorded_trial))

        # Audit Erro 3 round 3 (2026-05-25): diagnostic logging — if the
        # listbox still shows "Sessão planejada" after a successful recording,
        # compare the recorded keys against the placeholder keys built in
        # the loop below. Copilot review (PR #388, comment 3300599886) asked
        # this not bloat logs on every rebuild: emit counts at INFO and the
        # full list at DEBUG only, capped at 20 sample entries so a project
        # with hundreds of sessions doesn't serialize the world.
        log.info(
            "validation_manager.planned_placeholders.summary",
            recorded_count=len(recorded_keys),
            videos_in_batches=len(all_videos),
        )
        # Audit Erro 3 round 6 (2026-05-25): pre-existing crash from round 3 —
        # ``structlog.stdlib.BoundLogger.isEnabledFor`` forwards to the std-lib
        # logging level cache which keys on numeric levels (logging.DEBUG=10),
        # not the lowercase string "debug". Passing "debug" raised KeyError
        # then TypeError on the cache fallback, killing tab construction
        # whenever a live project was loaded — only 3 of 8 tabs ended up
        # rendering. ``log.debug`` is cheap (structlog's filter handles it
        # downstream), so just call it unconditionally; the keys_sample
        # truncation we already do bounds the payload at 20 entries.
        keys_sample = sorted(recorded_keys)[:20]
        log.debug(
            "validation_manager.planned_placeholders.recorded_keys",
            recorded_count=len(recorded_keys),
            sample_size=len(keys_sample),
            truncated=len(recorded_keys) > len(keys_sample),
            recorded_keys=keys_sample,
        )

        for day_num in range(1, total_days + 1):
            day_id = f"Dia_{day_num}"
            day_label = f"{day_prefix()} {day_num:02d}"

            for group_name in groups:
                for subject_num in range(1, subjects_per_group + 1):
                    subject_label = self.format_subject_label(subject_num)
                    subject_key = self._normalize_subject_session_key(subject_label)

                    for planned_trial in planned_trials:
                        if planned_trial is None:
                            if (group_name, day_id, subject_key) in recorded_keys:
                                continue
                        elif (group_name, day_id, subject_key, planned_trial) in (
                            recorded_trial_keys
                        ):
                            continue

                        safe_group = re.sub(r"[^\w-]+", "_", group_name).strip("_") or "grupo"
                        placeholder_id = (
                            f"planned_{safe_group}_day{day_num:02d}_subject{subject_label}"
                        )
                        if planned_trial is not None:
                            placeholder_id += f"_trial{planned_trial}"
                        placeholder_metadata = {
                            "group": group_name,
                            "group_display_name": group_name,
                            "day": day_id,
                            "day_label": day_label,
                            "subject": subject_label,
                            "subject_id": subject_label,
                            "is_planned_session": True,
                        }
                        placeholder_video = {
                            "path": placeholder_id,
                            "filename": _("Planned session"),
                            "metadata": placeholder_metadata,
                            "status": "planejado",
                            "has_arena": planned_has_arena,
                            "has_rois": planned_has_rois,
                            "has_trajectory": False,
                            "has_complete_data": False,
                            "has_summary": False,
                        }
                        if planned_trial is not None:
                            trial_policy.set_trial(placeholder_video, planned_trial)

                        self._add_video_entry_to_hierarchy(
                            hierarchy,
                            placeholder_video,
                            placeholder_metadata,
                            normalized_search,
                            subject_override=subject_label,
                            group_override=group_name,
                            day_override=day_id,
                            resolved_trial=planned_trial,
                        )

    def _add_video_entry_to_hierarchy(
        self,
        hierarchy: dict[str, dict],
        video: dict,
        metadata: dict,
        normalized_search: str,
        *,
        subject_override: str | None = None,
        group_override: str | None = None,
        day_override: str | None = None,
        is_multi_subject_entry: bool = False,
        multi_subject_index: int = 0,
        resolved_trial: int | None = None,
    ) -> None:
        """Add a single video entry to the hierarchy.

        Args:
            hierarchy: The hierarchy dictionary to update
            video: Video dictionary
            metadata: Video metadata
            normalized_search: Normalized search text
            subject_override: Override subject from multi-subject expansion
            group_override: Override group from multi-subject expansion
            day_override: Override day from multi-subject expansion
            is_multi_subject_entry: Whether this is from a multi-subject expansion
            multi_subject_index: Index in multi-subject list (for display ordering)
            resolved_trial: The trial the video belongs to
                (``trial_policy.resolve_entry_trial``); ``None`` in a project without
                trials, which adds no key to the entry.
        """
        # group_id and raw_day are GROUPING KEYS, not labels: raw_day feeds
        # _normalize_day_id, which returns values in the "Dia_N" id space. They
        # stay in their original spelling so tree grouping is stable and matches
        # what earlier versions produced; only the *_display values below are
        # localized.
        group_id = group_override or metadata.get("group") or "Sem Grupo"  # i18n: not-ui
        group_display = metadata.get("group_display_name") or (
            no_group_label() if group_id == "Sem Grupo" else group_id  # i18n: not-ui
        )
        raw_day = day_override or metadata.get("day") or "Sem Dia"

        # v2.3.1: Normalize day_id to consistent format for proper grouping
        # Extract numeric day from various formats: "Dia_1", "Dia 1", 1, "1", etc.
        day_id = self._normalize_day_id(raw_day)

        day_display = metadata.get("day_label") or self._format_day_display(raw_day)
        subject_id = subject_override or metadata.get("subject")
        filename = str(video.get("filename") or os.path.basename(video.get("path", "")))
        status_label = video.get("status", "")

        searchable_values = (
            str(group_id),
            str(group_display),
            str(day_id),
            str(day_display),
            str(subject_id) if subject_id is not None else "",
            filename,
            status_label,
        )

        if normalized_search and not any(
            normalized_search in str(value).lower() for value in searchable_values
        ):
            return

        group_data = hierarchy.setdefault(
            group_id,
            {"display": group_display, "days": {}},
        )
        days_dict = group_data["days"]

        has_arena = bool(video.get("has_arena"))
        has_rois = bool(video.get("has_rois"))
        has_trajectory = bool(video.get("has_trajectory"))
        has_complete = bool(video.get("has_complete_data")) or (
            has_arena and has_rois and has_trajectory
        )
        has_summary = bool(video.get("has_summary")) or bool(video.get("has_summary_parquet"))

        video_entry = {
            "path": video.get("path"),
            "metadata": metadata,
            "day_label": day_display,
            "has_arena": has_arena,
            "has_rois": has_rois,
            "has_trajectory": has_trajectory,
            "has_complete_data": has_complete,
            "has_summary": has_summary,
            "filename": filename,
            "status": status_label,
            "subject": subject_id,
            # Include results_dir and experiment_id for report file listing
            "results_dir": video.get("results_dir"),
            "experiment_id": video.get("experiment_id"),
            # Multi-aquarium specific fields
            "multi_aquarium_outputs": video.get("multi_aquarium_outputs"),
            "is_multi_aquarium": video.get("is_multi_aquarium"),
            "num_aquariums": video.get("num_aquariums"),
            # Multi-subject markers
            "is_multi_subject_entry": is_multi_subject_entry,
            "multi_subject_index": multi_subject_index,
        }
        if resolved_trial is not None:
            video_entry["resolved_trial"] = resolved_trial

        subject_key = str(subject_id) if subject_id is not None else "??"
        days_dict.setdefault(day_id, {}).setdefault(subject_key, []).append(video_entry)

    def build_video_hierarchy_snapshot(self) -> list[dict]:
        """Build hierarchical snapshot of videos for display."""
        controller = getattr(self.gui, "controller", None)
        if not controller or not controller.project_manager:
            return []

        pm = controller.project_manager
        all_videos = pm.get_all_videos() or []
        hierarchy = self._build_video_hierarchy_data(all_videos, "")
        animal = animal_model_of_gui(self.gui)

        snapshot: list[dict] = []
        for group_id, group_data in sorted(
            hierarchy.items(), key=lambda item: str(item[1]["display"]).lower()
        ):
            group_entry: dict[str, Any] = {
                "id": group_id,
                "label": f"🏷️ {group_data['display']} ({group_id})",
                "status_label": "",
                "filename_display": "",
                "children": [],
            }
            for day_id, subjects_dict in sorted(
                group_data["days"].items(),
                key=lambda item: self._video_sort_key(item[0]),
            ):
                # Flatten subjects to get a sample metadata for day title
                all_day_videos = [v for subj_videos in subjects_dict.values() for v in subj_videos]
                sample_metadata = all_day_videos[0].get("metadata") if all_day_videos else None
                day_title = self._build_day_title(day_id, sample_metadata)
                day_entry: dict[str, Any] = {
                    "label": f"📅 {day_title}",
                    "status_label": "",
                    "children": [],
                }
                for subject_id, videos in sorted(
                    subjects_dict.items(),
                    key=lambda item: self._video_sort_key(item[0]),
                ):
                    subject_label = self.format_subject_label(subject_id)
                    subject_entry: dict[str, Any] = {
                        "label": term("subject.label", animal, label=subject_label),
                        "status_label": "",
                        "children": [],
                    }
                    for video_entry in sorted(
                        videos,
                        key=self._trial_then_filename,
                    ):
                        has_arena = video_entry.get("has_arena", False)
                        has_rois = video_entry.get("has_rois", False)
                        has_traj = video_entry.get("has_trajectory", False)
                        status_tokens = "    ".join(
                            [
                                self.format_status_token(has_arena, "arena"),
                                self.format_status_token(has_rois, "rois"),
                                self.format_status_token(has_traj, "trajectory"),
                            ]
                        )
                        subject_entry["children"].append(
                            {
                                "path": video_entry.get("path"),
                                "label": f"🎬 {video_entry.get('filename', '')}"
                                + (
                                    f" ({trial_view.trial_title(video_entry['resolved_trial'])})"
                                    if video_entry.get("resolved_trial") is not None
                                    else ""
                                ),
                                "filename": video_entry.get("filename", ""),
                                "status_label": status_tokens,
                            }
                        )
                    day_entry["children"].append(subject_entry)
                group_entry["children"].append(day_entry)
            snapshot.append(group_entry)

        return snapshot

    def apply_roi_settings(self):
        """Apply ROI inclusion rule settings to the global settings."""
        try:
            # Validate and convert parameters
            buffer_radius = float(self.gui.roi_buffer_radius_var.get())
            overlap_ratio = float(self.gui.roi_overlap_ratio_var.get())

            # Faixas iguais às do resolvedor (e às do validador cruzado de
            # ``Settings``): o mínimo só é EXCLUSIVO para o parâmetro que a
            # regra escolhida usa. Aceitar aqui um zero que o resolvedor
            # descartaria mostraria "aplicado" para um valor não aplicado;
            # recusar um zero irrelevante barraria configuração legítima.
            rule = self.gui.roi_inclusion_rule_var.get()
            if rule == "centroid_in_on_buffered_roi" and buffer_radius <= 0:
                raise ValueError(_("Buffer radius must be greater than 0 for the dilated ROI rule"))
            if buffer_radius < 0:
                raise ValueError(_("Buffer radius cannot be negative"))
            # ``bbox_intersects`` aceita 0: é o limiar que pede sobreposição de
            # área não-nula sem fração mínima. ``seg_overlap`` não tem esse
            # caminho implementado e segue exigindo > 0.
            if rule == "seg_overlap" and not (0 < overlap_ratio <= 1):
                raise ValueError(
                    _(
                        "Overlap fraction must be greater than 0 and at most 1 "
                        "for the segmentation rule"
                    )
                )
            if not (0 <= overlap_ratio <= 1):
                raise ValueError(_("Overlap fraction must be between 0 and 1"))

            # Update settings if available
            if self.gui.controller.settings:
                # Passa pela fonte canônica: ela normaliza os parâmetros e
                # aplica na ordem que o validador cruzado de ``Settings``
                # aceita (regra × parâmetro exigido).
                from zebtrack.core.services.roi_rule_resolver import (
                    apply_roi_rule_to_settings,
                    resolve_roi_rule,
                )

                config = resolve_roi_rule(
                    {
                        "roi_settings": {
                            "roi_inclusion_rule": self.gui.roi_inclusion_rule_var.get(),
                            "roi_buffer_radius_value": buffer_radius,
                            "roi_min_bbox_overlap_ratio": overlap_ratio,
                        }
                    },
                    self.gui.controller.settings,
                )
                apply_roi_rule_to_settings(self.gui.controller.settings, config)

                # Save to project if available
                if self.gui.controller.project_manager.project_path:
                    self.gui.controller.project_manager._save_settings_snapshot()

                self.dialog_manager.show_info(
                    _("Success"),
                    _(
                        "ROI settings applied:\n"
                        "Rule: {rule}\n"
                        "Buffer radius: {radius}\n"
                        "Minimum overlap: {overlap}"
                    ).format(
                        rule=self.gui.controller.settings.roi_inclusion_rule,
                        radius=self.gui.controller.settings.roi_buffer_radius_value,
                        overlap=self.gui.controller.settings.roi_min_bbox_overlap_ratio,
                    ),
                )
            else:
                self.dialog_manager.show_warning(
                    _("Warning"), _("Settings not available. Settings were not saved.")
                )

        except ValueError as e:
            self.dialog_manager.show_error(_("Validation Error"), str(e))
        except Exception as e:  # except Exception justified: multi-step settings apply pipeline
            self.dialog_manager.show_error(
                _("Error"), _("Error applying settings: {error}").format(error=e)
            )

    def resolve_subject_display(self, metadata: dict) -> str:
        """Resolve subject display name from various metadata fields."""
        for key in (
            "subject_label",
            "subject_display_name",
            "subject",
            "subject_id",
            "animal",
            "animal_id",
            "individual",
            "individuo",
            "cobaia",
        ):
            value = metadata.get(key)
            if value in (None, "", "None"):
                continue

            if isinstance(value, bool):
                text = str(value).strip()
                if text:
                    return text

            if isinstance(value, int | float) and not isinstance(value, bool):
                if float(value).is_integer():
                    return f"{int(value):02d}"
                return str(value)

            text = str(value).strip()
            if not text:
                continue
            if text.isdigit():
                return f"{int(text):02d}"
            return text

        return not_reported_label()
