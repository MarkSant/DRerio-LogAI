"""Output registration manager for DRerio LogAI.

Handles registration of processing outputs, results directory resolution,
multi-aquarium output management, and batch report tracking.

Phase 4.2: Extracted from ProjectManager to reduce god-class complexity.
All methods are stateless — they receive project_data, project_path, and
callbacks as parameters from the ProjectManager facade.
"""

from __future__ import annotations

import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from zebtrack.core.services import trial_policy

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

log = structlog.get_logger()

# Frame de referência capturado na calibração de câmera ao vivo. As zonas
# desenhadas sobre ele não pertencem a grupo/dia/sujeito algum, então seus
# parquets vão para uma pasta dedicada na raiz do projeto em vez do fallback
# hierárquico "Grupo_Sem_Grupo/Dia_Indefinido/Sujeito_Indefinido".
LIVE_REFERENCE_FRAME_FILENAME = "live_camera_reference_frame.png"
LIVE_REFERENCE_FRAME_STEM = "live_camera_reference_frame"
REFERENCE_ZONES_DIRNAME = "Zonas_Referencia"

# Componentes legados do fallback hierárquico — mantidos para leitura de
# projetos antigos que ainda guardam as zonas de referência nesse caminho.
LEGACY_NO_GROUP_DIRNAME = "Grupo_Sem_Grupo"
LEGACY_NO_DAY_DIRNAME = "Dia_Indefinido"
LEGACY_NO_SUBJECT_DIRNAME = "Sujeito_Indefinido"

# Every key a folder component reads. Metadata with none of them filled has no
# group, day or subject, so the hierarchy has nothing to name.
_DESIGN_KEYS = (
    "group_display_name",
    "group_label",
    "group_name",
    "group",
    "day",
    "dia",
    "day_id",
    "subject",
    "subject_id",
    "animal",
    "sujeito",
)


def _normalize_video_path(path: str | Path) -> str:
    """Normalize a video path for identity comparison (same rule as VideoManager)."""
    try:
        return os.path.abspath(str(path)).replace("\\", "/").lower()
    except (OSError, ValueError):
        return str(path).replace("\\", "/").lower()


def should_use_per_video_results_dir(project_data: dict[str, Any] | None) -> bool:
    """Return whether a design-less video of this project gets its own results folder.

    Only a project that declares itself non-live does. A live project keeps its
    own rule (sessions without a design go to ``live_analysis_sessions/``), and
    a project with no declared type (single video, ad-hoc live) keeps the legacy
    layout — the same split ``ZoneManager.should_mirror_to_global`` uses.
    """
    if not project_data:
        return False
    project_type = project_data.get("project_type")
    return bool(project_type) and project_type != "live"


def resolve_entry_results_dir(
    video_path: str | Path,
    entry: dict | None,
    *,
    experiment_id: str | None = None,
    resolve_results_directory_fn: Callable[..., Path],
) -> Path:
    """Folder holding a video's results — the one rule for whoever READS them.

    The folder recorded when the video was processed wins, then the folder of its
    registered trajectory, and only then the resolver, fed the entry's own metadata
    and never placeholders. A reader that re-resolved with placeholder metadata
    (``single_video``/1/1, ``Unknown``) looked in a folder the worker never wrote
    to, and the individual report was skipped with only a warning in the log.

    Only the last branch learns the trial: the resolver appends ``Tentativa_N``
    itself, from the entry it finds by ``video_path`` (CONTRACTS §3.2).

    Args:
        video_path: The video whose results are wanted.
        entry: Its project entry, or None when it is not registered.
        experiment_id: Defaults to the video stem.
        resolve_results_directory_fn: ``ProjectManager.resolve_results_directory``.
    """
    exp_id = experiment_id or Path(str(video_path)).stem
    if entry:
        stored = entry.get("results_dir")
        if stored:
            return Path(stored)
        trajectory = (entry.get("parquet_files") or {}).get("trajectory")
        if trajectory:
            return Path(trajectory).parent
    metadata = dict(entry.get("metadata") or {}) if entry else {}
    if entry:
        # The design may live at the entry's top level instead of in its metadata
        # (the same keys ``derive_processing_metadata`` merges).
        for key in ("group", "group_display_name", "day", "subject"):
            value = entry.get(key)
            if value not in (None, "") and metadata.get(key) in (None, ""):
                metadata[key] = value
    return Path(
        resolve_results_directory_fn(
            experiment_id=exp_id, video_path=str(video_path), metadata=metadata or None
        )
    )


class OutputRegistrationManager:
    """Manages processing output registration and results directory resolution.

    Phase 4.2: Extracted from ProjectManager. This class is stateless;
    all project state (project_path, project_data) is passed as parameters.
    """

    def __init__(self) -> None:
        """Initialize OutputRegistrationManager."""

    # ------------------------------------------------------------------
    # Results directory resolution
    # ------------------------------------------------------------------

    def resolve_results_directory(
        self,
        experiment_id: str,
        *,
        project_path: Path | str | None,
        video_path: str | None = None,
        metadata: dict | None = None,
        get_metadata_for_experiment_fn: Callable[..., dict] | None = None,
        derive_processing_metadata_fn: Callable[..., dict] | None = None,
        per_video_fallback: bool = False,
        sibling_video_paths_fn: Callable[[], Iterable[str]] | None = None,
        project_data: Mapping[str, Any] | None = None,
        find_video_entry_fn: Callable[..., dict | None] | None = None,
    ) -> Path:
        """Compute the destination directory for analysis artifacts.

        For projects with metadata, returns: project/group/day/subject/
        All files for a given subject are stored together in the subject folder.
        When ``per_video_fallback`` is set and no group, day or subject can be
        resolved, returns ``project/<video stem>/`` instead.

        In a project that declares trials (``trial_policy.trials_enabled``) the
        design folder gains ``Tentativa_N/``, the trial ``_resolve_trial`` finds;
        a project without trials gets exactly the folder it always got.

        Args:
            experiment_id: Experiment identifier (usually video stem).
            project_path: Path to the project root directory.
            video_path: Optional path to the video file.
            metadata: Optional pre-resolved metadata dict.
            get_metadata_for_experiment_fn: Callback to look up metadata by experiment_id.
            derive_processing_metadata_fn: Callback to derive metadata from video path.
            per_video_fallback: Use one folder per video when the project has no
                design for this video (``should_use_per_video_results_dir``).
            sibling_video_paths_fn: Callback returning every video path of the
                project; used to keep two homonymous videos in distinct folders.
            project_data: The project, to know whether it declares trials.
            find_video_entry_fn: ``ProjectManager.find_video_entry``, to read the
                trial stored on the video's entry (looked up by PATH only).

        Returns:
            Path to the resolved results directory.
        """
        experiment_source = experiment_id or (metadata or {}).get("experiment_id")
        experiment_component = self._sanitize_path_component(
            experiment_source,
            fallback="experimento",
        )

        if project_path:
            # Zonas do frame de referência live: pasta dedicada na raiz do
            # projeto (sem hierarquia artificial de grupo/dia/sujeito).
            is_reference_frame = (
                bool(video_path and Path(video_path).name == LIVE_REFERENCE_FRAME_FILENAME)
                or str(experiment_source or "") == LIVE_REFERENCE_FRAME_STEM
            )
            if is_reference_frame:
                return Path(project_path) / REFERENCE_ZONES_DIRNAME

            meta_lookup = dict(metadata or {})

            # The lookups run whenever the metadata carries no design value, not
            # only when the dict is empty: a caller that passes just
            # ``{"experiment_id": ...}`` must still get the entry's group/day/subject.
            if not self.has_design_metadata(meta_lookup) and get_metadata_for_experiment_fn:
                # video_path MUST be forwarded: the experiment_id alone is the video
                # stem, which repeats across days in a longitudinal project. Looking
                # up metadata without the path resolves to whichever day comes first,
                # and this directory is where the summary parquet gets written — the
                # day-2 summary would land in (and overwrite) the day-1 folder.
                found = get_metadata_for_experiment_fn(experiment_id, video_path) or {}
                meta_lookup = self._merge_missing(meta_lookup, found)

            if (
                not self.has_design_metadata(meta_lookup)
                and video_path
                and derive_processing_metadata_fn
            ):
                derived = derive_processing_metadata_fn(experiment_id, video_path) or {}
                meta_lookup = self._merge_missing(meta_lookup, derived)

            if per_video_fallback and not self.has_design_metadata(meta_lookup):
                # A project without an experimental design (no group, day or subject
                # anywhere) used to send every video to the same
                # ``Grupo_Sem_Grupo/Dia_Indefinido/Sujeito_Indefinido`` folder, where
                # the videos' outputs piled up together. Each video gets its own folder.
                siblings = list(sibling_video_paths_fn()) if sibling_video_paths_fn else []
                return Path(project_path) / self._per_video_dirname(
                    experiment_source,
                    video_path,
                    sibling_video_paths=siblings,
                    fallback=experiment_component,
                )

            group_component = self._format_group_component(meta_lookup)
            day_component = self._format_day_component(meta_lookup)
            subject_component = self._format_subject_component(meta_lookup)

            # Simplified structure: group/day/subject (no per-video subfolder)
            subject_dir = Path(project_path) / group_component / day_component / subject_component
            if not self.has_design_metadata(meta_lookup):
                # No design, no trial (CONTRACTS §3.2): the trial level only ever
                # sits under a real Grupo/Dia/Sujeito.
                return subject_dir
            trial = self._resolve_trial(
                project_data,
                video_path=video_path,
                caller_metadata=metadata,
                resolved_metadata=meta_lookup,
                find_video_entry_fn=find_video_entry_fn,
            )
            return subject_dir if trial is None else subject_dir / trial_policy.trial_dirname(trial)

        base_dir = Path(video_path).parent if video_path else Path.cwd()

        # Non-project workflows must align exactly with the worker/recorder naming
        # (``<video_stem>_results`` ao lado do vídeo). Exceção: quando um
        # ``experiment_id`` explícito é passado e difere do stem — caso do
        # processamento sequencial multi-aquário, que passa ``<stem>_aqN`` — ele é
        # respeitado para que cada aquário receba sua própria pasta de resultados
        # (senão o 2º aquário sobrescreveria os relatórios do 1º). Mantém-se o raw
        # ``experiment_id`` para casar com o fallback do worker (``f"{experiment_id}_results"``).
        video_stem = Path(video_path).stem if video_path else None
        explicit_id = str(experiment_source) if experiment_source else None

        raw_component: str | None
        if explicit_id and explicit_id != video_stem:
            raw_component = explicit_id
        elif video_stem:
            raw_component = video_stem
        else:
            raw_component = explicit_id

        safe_component = raw_component if raw_component else experiment_component
        return base_dir / f"{safe_component}_results"

    @staticmethod
    def _resolve_trial(
        project_data: Mapping[str, Any] | None,
        *,
        video_path: str | None,
        caller_metadata: dict | None,
        resolved_metadata: dict,
        find_video_entry_fn: Callable[..., dict | None] | None,
    ) -> int | None:
        """The trial whose folder a result goes to, or ``None`` without trials.

        A trial the CALLER put in ``metadata`` is explicit (a live start, a
        sequential aquarium of a known video). Otherwise the video's own entry,
        found by PATH (a stem is shared by every trial of a live subject and by
        homonyms across days), gives the stored trial or the pattern applied to
        its path; a video the project does not know is read from the metadata
        resolved here and its own path. ``trial_policy.resolve_entry_trial`` then
        applies the precedence and the default ``1``.
        """
        if not trial_policy.trials_enabled(project_data):
            return None
        entry = find_video_entry_fn(path=video_path) if find_video_entry_fn and video_path else None
        explicit = None
        # The entry's OWN metadata handed back by the caller is the stored trial, not
        # an explicit one: reading it twice would warn twice about one bad value.
        if not (entry and caller_metadata is entry.get("metadata")):
            explicit = trial_policy.trial_of_entry(
                {"path": video_path, "metadata": caller_metadata or {}}
            )
        source = entry if entry else {"path": video_path or "", "metadata": resolved_metadata}
        return trial_policy.resolve_entry_trial(source, project_data, explicit=explicit)

    @staticmethod
    def _sanitize_path_component(value: Any, *, fallback: str) -> str:
        """Sanitize a string for safe use as a filesystem path component."""
        candidate = fallback if value is None else str(value).strip()
        if not candidate:
            candidate = fallback

        normalized = unicodedata.normalize("NFKD", candidate)
        normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))

        sanitized = re.sub(r"[<>:\"/\\|?*]", "_", normalized)
        sanitized = re.sub(r"\s+", "_", sanitized)
        sanitized = re.sub(r"_+", "_", sanitized)
        sanitized = sanitized.strip("._")

        return sanitized or fallback

    @staticmethod
    def has_design_metadata(metadata: dict | None) -> bool:
        """Return whether ``metadata`` names a group, a day or a subject.

        These are exactly the keys the folder components read; an entry without
        any of them has no place in the ``Grupo_/Dia_/Sujeito_`` hierarchy.
        """
        if not metadata:
            return False
        return any(metadata.get(key) not in (None, "") for key in _DESIGN_KEYS)

    @staticmethod
    def _merge_missing(base: dict, extra: dict) -> dict:
        """Return ``base`` completed with the keys of ``extra`` it lacks or leaves blank."""
        merged = dict(base)
        for key, value in extra.items():
            if merged.get(key) in (None, ""):
                merged[key] = value
        return merged

    def _per_video_dirname(
        self,
        experiment_source: Any,
        video_path: Path | str | None,
        *,
        sibling_video_paths: list[str],
        fallback: str,
    ) -> str:
        """Name of the per-video results folder of a project without a design.

        The name is the video stem, or the explicit ``experiment_id`` when it differs
        from the stem (sequential multi-aquarium passes ``<stem>_aqN``, and each
        aquarium needs its own folder). The stem is not unique in a project — the
        same file name can sit in two input folders — so when another registered
        video has the same stem, the name of the video's own folder is appended.
        Every homonym gets the suffix, which keeps the name independent of the
        order the videos were processed in.
        """
        video_stem = Path(video_path).stem if video_path else None
        explicit_id = str(experiment_source) if experiment_source else None
        raw_name = explicit_id if explicit_id and explicit_id != video_stem else video_stem
        name = self._sanitize_path_component(raw_name or explicit_id, fallback=fallback)

        if not video_path or not video_stem:
            return name

        own_path = _normalize_video_path(video_path)
        has_homonym = any(
            Path(other).stem == video_stem and _normalize_video_path(other) != own_path
            for other in sibling_video_paths
            if other
        )
        if not has_homonym:
            return name

        parent_name = self._sanitize_path_component(Path(video_path).parent.name, fallback="")
        return f"{name}__{parent_name}" if parent_name else name

    def _format_group_component(self, metadata: dict | None) -> str:
        """Format group name for use as a directory path component."""
        if metadata:
            for key in (
                "group_display_name",
                "group_label",
                "group_name",
                "group",
            ):
                value = metadata.get(key)
                if value not in (None, ""):
                    return "Grupo_" + self._sanitize_path_component(value, fallback="Sem_Grupo")

        return "Grupo_" + self._sanitize_path_component(None, fallback="Sem_Grupo")

    def _format_day_component(self, metadata: dict | None) -> str:
        """Format day value for use as a directory path component."""
        candidate = None
        if metadata:
            for key in ("day", "dia", "day_id"):
                value = metadata.get(key)
                if value not in (None, ""):
                    candidate = value
                    break

        if candidate is None:
            suffix = "Indefinido"
        else:
            candidate_str = str(candidate)
            if candidate_str.lower().startswith(("dia", "day")):
                match = re.search(r"\d+", candidate_str)
                if match:
                    try:
                        day_number = int(match.group(0))
                        suffix = f"{day_number:02d}"
                    except (TypeError, ValueError):
                        suffix = self._sanitize_path_component(candidate_str, fallback="Indefinido")
                else:
                    suffix = self._sanitize_path_component(candidate_str, fallback="Indefinido")
            else:
                try:
                    day_float = float(candidate)
                    if day_float.is_integer():
                        suffix = f"{int(day_float):02d}"
                    else:
                        suffix = self._sanitize_path_component(candidate, fallback="Indefinido")
                except (TypeError, ValueError):
                    suffix = self._sanitize_path_component(candidate, fallback="Indefinido")

        return f"Dia_{suffix}"

    def _format_subject_component(self, metadata: dict | None) -> str:
        """Format subject value for use as a directory path component."""
        candidate = None
        if metadata:
            for key in ("subject", "subject_id", "animal", "sujeito"):
                value = metadata.get(key)
                if value not in (None, ""):
                    candidate = value
                    break

        if candidate is None:
            suffix = "Indefinido"
        else:
            try:
                subject_number = float(candidate)
                if subject_number.is_integer():
                    suffix = f"{int(subject_number):02d}"
                else:
                    suffix = self._sanitize_path_component(candidate, fallback="Indefinido")
            except (TypeError, ValueError):
                suffix = self._sanitize_path_component(candidate, fallback="Indefinido")

        return f"Sujeito_{suffix}"

    # ------------------------------------------------------------------
    # Derive processing metadata
    # ------------------------------------------------------------------

    def derive_processing_metadata(
        self,
        experiment_id: str,
        video_path: Path | str | None = None,
        *,
        project_data: dict[str, Any],
        find_video_entry_fn: Callable[..., dict | None],
        get_available_groups_fn: Callable[[], list[str]],
    ) -> dict:
        """Construct metadata for processing when metadata.csv has no entry.

        Args:
            experiment_id: Experiment identifier (usually video stem).
            video_path: Optional path to the video file.
            project_data: The project data dictionary.
            find_video_entry_fn: Callback to find a video entry by path/experiment_id.
            get_available_groups_fn: Callback to get available group names.

        Returns:
            Metadata dictionary with experiment_id, group, day, subject, etc.
        """
        if video_path is not None:
            video_path = Path(video_path) if isinstance(video_path, str) else video_path
        metadata: dict = {}

        video_entry = find_video_entry_fn(path=video_path, experiment_id=experiment_id)
        if video_entry:
            metadata.update(dict(video_entry.get("metadata") or {}))

            for key in ("group", "group_display_name", "day", "subject"):
                value = video_entry.get(key)
                if (
                    value is not None
                    and (value != "" or isinstance(value, int | float))
                    and key not in metadata
                ):
                    metadata[key] = value

        # Fallback: Use custom regex from wizard if metadata is still empty
        if not metadata.get("group") or not metadata.get("subject"):
            wizard_meta = project_data.get("_wizard_metadata", {})
            patterns = wizard_meta.get("custom_regex_patterns")
            if patterns and isinstance(patterns, dict) and video_path:
                from zebtrack.ui.wizard.models import MultiAquariumData

                try:
                    combined = MultiAquariumData.build_combined_regex_pattern(
                        group_pattern=patterns.get("group_pattern"),
                        day_pattern=patterns.get("day_pattern"),
                        subject_pattern=patterns.get("subject_pattern"),
                    )
                    if combined:
                        # enabled=False: only the regex is used here, and an enabled
                        # model without its 2 aquarium configs fails validation, which
                        # silently disabled this whole fallback (F2-P-003).
                        temp_config = MultiAquariumData(
                            enabled=False, regex_pattern=combined, aquarium_configs=[]
                        )
                        filename = Path(video_path).name
                        matches = temp_config.extract_metadata(filename)
                        if matches:
                            match = matches[0]
                            available_groups = get_available_groups_fn()

                            for key in ("group", "day", "subject"):
                                val = match.get(key)
                                if val and not metadata.get(key):
                                    if key == "group":
                                        metadata[key] = self.resolve_group_name(
                                            val, available_groups
                                        )
                                    else:
                                        metadata[key] = val
                            log.info(
                                "project.metadata.derived_from_regex",
                                video=filename,
                                metadata=metadata,
                            )
                except (re.error, ValueError, KeyError) as e:
                    log.debug("project.metadata.regex_derivation_failed", error=str(e))

        self._add_resolved_trial(metadata, video_entry, video_path, project_data)

        metadata.setdefault("experiment_id", experiment_id)
        metadata.setdefault("video_name", experiment_id)

        if metadata.get("group") and not metadata.get("group_id"):
            metadata["group_id"] = metadata["group"]
        if metadata.get("group_display_name") and not metadata.get("group_label"):
            metadata["group_label"] = metadata["group_display_name"]

        return metadata

    @staticmethod
    def _add_resolved_trial(
        metadata: dict,
        video_entry: Mapping[str, Any] | None,
        video_path: Path | str | None,
        project_data: Mapping[str, Any],
    ) -> None:
        """Put the trial to use into derived ``metadata``, only in a trials project.

        A re-derived entry must not lose its trial (INVENTORY 1.4). The value is
        resolved in memory (stored > pattern > 1) and written to this fresh dict
        only, never to the entry (read-only migration).
        """
        # ``metadata`` was just built from the entry, so its trial IS the stored one:
        # the entry alone is read (once, and its warnings name the video).
        source = video_entry or {"path": str(video_path or ""), "metadata": metadata}
        trial = trial_policy.resolve_entry_trial(source, project_data)
        if trial is not None:
            trial_policy.set_trial({"metadata": metadata}, trial)

    @staticmethod
    def resolve_group_name(regex_value: str, available_groups: list[str]) -> str:
        """Resolve raw regex value to match project group names (e.g., '1' -> 'G01')."""
        if not regex_value or not available_groups:
            return regex_value or "Sem_Grupo"

        if regex_value in available_groups:
            return regex_value

        # Try numeric matching
        regex_digits = re.search(r"\d+", str(regex_value))
        if regex_digits:
            try:
                val = int(regex_digits.group())
                for group in available_groups:
                    group_digits = re.search(r"\d+", str(group))
                    if group_digits and int(group_digits.group()) == val:
                        return group
            except (ValueError, TypeError):
                log.debug(
                    "project.resolve_group.parse_error",
                    regex_value=regex_value,
                    exc_info=True,
                )
        return regex_value

    # ------------------------------------------------------------------
    # Output registration
    # ------------------------------------------------------------------

    def register_processing_outputs(
        self,
        video_path: Path | str,
        *,
        project_path: Path | str | None,
        find_video_entry_fn: Callable[..., dict | None],
        add_video_batch_fn: Callable[..., None],
        get_zone_data_fn: Callable[..., Any],
        save_project_fn: Callable[[], None],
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
        """Update project metadata with freshly generated analysis artifacts.

        Args:
            video_path: Path to the video file.
            project_path: Path to the project root directory.
            find_video_entry_fn: Callback to find a video entry.
            add_video_batch_fn: Callback to add a video batch.
            get_zone_data_fn: Callback to get zone data for a video.
            save_project_fn: Callback to save the project.
            results_dir: Directory containing analysis results.
            trajectory_path: Path to trajectory parquet file.
            summary_parquet: Path to summary parquet file.
            summary_excel: Path to summary Excel file.
            report_path: Path to report file.
            experiment_id: Experiment identifier.
            group: Experimental group.
            day: Experiment day.
            subject_id: Subject identifier.
            trial: The live session's trial (TASK-089), stored on the entry through
                ``trial_policy.set_trial``; ``None`` (no trials) stores nothing.

        Returns:
            True if registration successful, False otherwise.
        """
        video_path_str = Path(video_path).as_posix()
        video_entry = find_video_entry_fn(path=video_path_str, experiment_id=experiment_id)
        if not video_entry:
            log.info(
                "project.outputs.adding_missing_video",
                video_path=video_path_str,
            )
            video_info: dict[str, Any] = {"path": video_path_str, "status": "processing"}
            if group:
                video_info["group"] = group
            if day:
                video_info["day"] = day
            if subject_id:
                video_info["subject"] = subject_id
            add_video_batch_fn([video_info], save_project=False)
            video_entry = find_video_entry_fn(path=video_path_str)
            if not video_entry:
                log.warning(
                    "project.outputs.video_still_not_found",
                    video_path=video_path_str,
                )
                return False

        # Update metadata if provided and not already set
        metadata = video_entry.setdefault("metadata", {})
        if group and not metadata.get("group"):
            metadata["group"] = group
        if day and not metadata.get("day"):
            metadata["day"] = day
        if subject_id and not metadata.get("subject"):
            metadata["subject"] = subject_id
        if polygon_source:
            # Always overwrite — the source reflects the most recent recording.
            metadata["polygon_source"] = polygon_source
        trial_changed = False
        if trial is not None and trial_policy.trial_of_entry(video_entry) != trial:
            trial_policy.set_trial(video_entry, trial)
            trial_changed = True

        # Update flags, parquet mapping and persist as needed using helpers.
        # Pass results_dir so the disk-fallback can pick up the arena/ROI
        # parquet files written by the live recorder under
        # ``live_analysis_sessions/<session>/`` even when in-memory zones are
        # keyed by the reference-frame path rather than the recorded MP4 path.
        self._update_entry_zone_flags(
            video_entry,
            video_path_str,
            get_zone_data_fn,
            results_dir=results_dir,
        )
        if results_dir:
            video_entry["results_dir"] = Path(results_dir).as_posix()

        # Standardize all paths to POSIX before saving
        safe_traj = Path(trajectory_path).as_posix() if trajectory_path else None
        safe_sum_p = Path(summary_parquet).as_posix() if summary_parquet else None
        safe_sum_e = Path(summary_excel).as_posix() if summary_excel else None
        safe_report = Path(report_path).as_posix() if report_path else None

        changed = self._update_parquet_files_and_status(
            video_entry,
            trajectory_path=safe_traj,
            summary_parquet=safe_sum_p,
            summary_excel=safe_sum_e,
            report_path=safe_report,
        )

        if changed:
            log.info(
                "project.outputs.registered",
                video=os.path.basename(video_path_str),
                trajectory=bool(trajectory_path),
                summary=bool(summary_parquet or summary_excel or report_path),
                status=video_entry.get("status"),
            )
            if project_path:
                save_project_fn()
        elif trial_changed and project_path:
            save_project_fn()

        return True

    @staticmethod
    def _update_entry_zone_flags(
        video_entry: dict,
        video_path: Path | str,
        get_zone_data_fn: Callable[..., Any],
        results_dir: Path | str | None = None,
    ) -> None:
        """Update has_arena/has_rois flags from zone data when missing.

        For live recordings, ``get_zone_data(video_path)`` returns nothing
        because the zones were saved under the ``live_camera_reference_frame.png``
        key, not under the freshly-recorded MP4 path. As a fallback, scan
        ``results_dir`` for the ``1_ProcessingArea_*.parquet`` /
        ``2_AreasOfInterest_*.parquet`` files the recorder writes — audit
        Erro 3 follow-up (2026-05-25). Without this, "Controle Principal"
        keeps showing 🧭 trajectory but no 🏟 arena even after a successful
        live recording.
        """
        video_path = str(video_path) if isinstance(video_path, Path) else video_path
        zone_data = get_zone_data_fn(video_path, fallback_to_global=False)
        if zone_data:
            if zone_data.polygon and not video_entry.get("has_arena"):
                video_entry["has_arena"] = True
                log.info("project.outputs.arena_flag_updated", video=video_path)
            if zone_data.roi_polygons and not video_entry.get("has_rois"):
                video_entry["has_rois"] = True
                log.info("project.outputs.rois_flag_updated", video=video_path)

        # Disk-based fallback for live recordings (and any case where the
        # zone_data lookup misses but the parquet was already written).
        if results_dir and not (video_entry.get("has_arena") and video_entry.get("has_rois")):
            results_path = Path(results_dir)
            if results_path.exists():
                if not video_entry.get("has_arena"):
                    arena_hits = list(results_path.glob("1_ProcessingArea_*.parquet"))
                    if arena_hits:
                        video_entry["has_arena"] = True
                        video_entry.setdefault("parquet_files", {})["arena"] = arena_hits[
                            0
                        ].as_posix()
                        log.info(
                            "project.outputs.arena_flag_from_disk",
                            video=video_path,
                            arena_parquet=arena_hits[0].as_posix(),
                        )
                if not video_entry.get("has_rois"):
                    roi_hits = list(results_path.glob("2_AreasOfInterest_*.parquet"))
                    if roi_hits:
                        video_entry["has_rois"] = True
                        video_entry.setdefault("parquet_files", {})["rois"] = roi_hits[0].as_posix()
                        log.info(
                            "project.outputs.rois_flag_from_disk",
                            video=video_path,
                            rois_parquet=roi_hits[0].as_posix(),
                        )

    @staticmethod
    def _update_parquet_files_and_status(
        video_entry: dict,
        *,
        trajectory_path: str | None = None,
        summary_parquet: str | None = None,
        summary_excel: str | None = None,
        report_path: str | None = None,
    ) -> bool:
        """Update parquet file references and derived flags/status.

        Returns True if any field changed.
        """
        parquet_files = video_entry.setdefault("parquet_files", {})
        changed = False

        if trajectory_path:
            if parquet_files.get("trajectory") != trajectory_path:
                parquet_files["trajectory"] = trajectory_path
                changed = True
            if not video_entry.get("has_trajectory"):
                video_entry["has_trajectory"] = True
                changed = True

        if summary_parquet:
            if parquet_files.get("summary") != summary_parquet:
                parquet_files["summary"] = summary_parquet
                changed = True
            if not video_entry.get("has_summary"):
                video_entry["has_summary"] = True
                changed = True

        if summary_excel:
            if parquet_files.get("summary_excel") != summary_excel:
                parquet_files["summary_excel"] = summary_excel
                changed = True
            if not video_entry.get("has_summary"):
                video_entry["has_summary"] = True
                changed = True

        if report_path:
            if parquet_files.get("report_docx") != report_path:
                parquet_files["report_docx"] = report_path
                changed = True

        if (
            video_entry.get("has_arena")
            and video_entry.get("has_rois")
            and video_entry.get("has_trajectory")
            and not video_entry.get("has_complete_data")
        ):
            video_entry["has_complete_data"] = True
            changed = True

        if video_entry.get("has_trajectory") and video_entry.get("status") != "processed":
            video_entry["status"] = "processed"
            changed = True

        return changed

    # ------------------------------------------------------------------
    # Multi-aquarium methods
    # ------------------------------------------------------------------

    def resolve_multi_aquarium_results_directories(
        self,
        experiment_id: str,
        aquarium_configs: list[dict],
        *,
        project_path: Path | str | None,
        trial: int | None = None,
    ) -> dict[int, Path]:
        """Resolve results directories for multiple aquariums.

        Creates hierarchical structure:
            {project_root}/Grupo_{group}/Dia_{day}/Sujeito_{subject_id}/[Tentativa_{trial}/]

        Args:
            experiment_id: Experiment/video identifier.
            aquarium_configs: List of aquarium config dicts with aquarium_id, group, etc.
            project_path: Path to the project root directory.
            trial: The video's resolved trial (TASK-089), appended under each
                aquarium's subject folder; ``None`` (a project without trials)
                leaves the folders as they always were.

        Returns:
            Dict mapping aquarium_id to Path for each aquarium's results directory.
        """
        if not project_path:
            log.warning("project.multi_aquarium.no_project_path")
            return {}

        result: dict[int, Path] = {}

        for config in aquarium_configs:
            aq_id = config.get("aquarium_id", 0)
            group = config.get("group", "")
            subject_id = config.get("subject_id", "")
            day = config.get("day", 1)

            group_component = self._format_group_component({"group": group})
            day_component = self._format_day_component({"day": day})
            subject_component = self._format_subject_component({"subject_id": subject_id})

            results_dir = Path(project_path) / group_component / day_component / subject_component
            if trial is not None:
                results_dir = results_dir / trial_policy.trial_dirname(trial)

            # Não cria a pasta ANSIOSAMENTE quando o grupo está ausente/vazio.
            # Antes, um grupo vazio caía no fallback ``Grupo_Sem_Grupo`` e o
            # ``mkdir`` deixava uma pasta fantasma na raiz do projeto mesmo
            # quando nenhum dado era escrito (ex.: sessão live cujo aquário
            # auto-detectado não carrega o grupo). Quando o grupo existe, a
            # pasta é criada como antes; quando falta, o diretório é deixado
            # para ser criado sob demanda pelos escritores (recorder/reporters
            # fazem mkdir do próprio destino) — assim só existe se houver dados.
            group_missing = group is None or str(group).strip() == ""
            if group_missing:
                log.warning(
                    "project.multi_aquarium.group_missing_dir_deferred",
                    aquarium_id=aq_id,
                    path=str(results_dir),
                    experiment=experiment_id,
                )
            else:
                results_dir.mkdir(parents=True, exist_ok=True)

            result[aq_id] = results_dir

            log.info(
                "project.multi_aquarium.directory_resolved",
                aquarium_id=aq_id,
                path=str(results_dir),
                experiment=experiment_id,
                created=not group_missing,
            )

        return result

    def register_multi_aquarium_outputs(
        self,
        video_path: Path | str,
        outputs_by_aquarium: dict[int, dict],
        *,
        project_path: Path | str | None,
        find_video_entry_fn: Callable[..., dict | None],
        save_project_fn: Callable[[], None],
    ) -> bool:
        """Register outputs from multiple aquariums in the project.

        Args:
            video_path: Path to the video file.
            outputs_by_aquarium: Dict mapping aquarium_id to output info.
            project_path: Path to the project root directory.
            find_video_entry_fn: Callback to find a video entry.
            save_project_fn: Callback to save the project.

        Returns:
            True if registration was successful, False otherwise.
        """
        video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)
        video_entry = find_video_entry_fn(path=video_path_str)

        if not video_entry:
            log.warning(
                "project.multi_aquarium.video_not_found",
                video_path=video_path_str,
            )
            return False

        # Store multi-aquarium outputs in video entry
        video_entry["multi_aquarium_mode"] = True
        if "multi_aquarium_outputs" not in video_entry:
            video_entry["multi_aquarium_outputs"] = {}

        for aq_id, output_info in outputs_by_aquarium.items():
            aq_key = str(aq_id)

            # Standardize parquet paths to POSIX
            pf_orig = output_info.get("parquet_files", {})
            pf_safe = {k: Path(v).as_posix() if v else None for k, v in pf_orig.items()}

            video_entry["multi_aquarium_outputs"][aq_key] = {
                "results_dir": Path(output_info.get("results_dir", "")).as_posix(),
                "parquet_files": pf_safe,
                "group": output_info.get("group", ""),
                "subject_id": output_info.get("subject_id", ""),
                "day": output_info.get("day", 1),
                "frame_crop_box": output_info.get("frame_crop_box"),
            }

        # Update status if all aquariums have trajectory data
        expected_aq_count = video_entry.get(
            "num_aquariums", len(video_entry["multi_aquarium_outputs"])
        )

        all_have_trajectory = len(
            video_entry["multi_aquarium_outputs"]
        ) >= expected_aq_count and all(
            aq_output.get("parquet_files", {}).get("trajectory")
            for aq_output in video_entry["multi_aquarium_outputs"].values()
        )
        if all_have_trajectory:
            video_entry["status"] = "processed"
            video_entry["has_trajectory"] = True

        # Update has_summary if any aquarium has summary files
        any_have_summary = any(
            aq_output.get("parquet_files", {}).get("summary")
            or aq_output.get("parquet_files", {}).get("summary_excel")
            for aq_output in video_entry["multi_aquarium_outputs"].values()
        )
        if any_have_summary:
            video_entry["has_summary"] = True

        log.info(
            "project.multi_aquarium.outputs_registered",
            video=os.path.basename(video_path_str),
            aquarium_count=len(outputs_by_aquarium),
        )

        if project_path:
            save_project_fn()

        return True

    def get_multi_aquarium_outputs(
        self,
        video_path: Path | str,
        *,
        find_video_entry_fn: Callable[..., dict | None],
    ) -> dict[int, dict] | None:
        """Get multi-aquarium outputs for a video.

        Args:
            video_path: Path to the video file.
            find_video_entry_fn: Callback to find a video entry.

        Returns:
            Dict mapping aquarium_id to output info, or None if not found.
        """
        video_path_str = str(Path(video_path) if isinstance(video_path, str) else video_path)
        video_entry = find_video_entry_fn(path=video_path_str)

        if not video_entry:
            return None

        if not video_entry.get("multi_aquarium_mode"):
            return None

        return video_entry.get("multi_aquarium_outputs")

    # ------------------------------------------------------------------
    # Batch reports
    # ------------------------------------------------------------------

    def register_batch_outputs(
        self,
        batch_id: str,
        unified_excel: str,
        session_count: int,
        *,
        project_data: dict[str, Any],
        project_path: Path | str | None,
        save_project_fn: Callable[[], None],
        group: str | None = None,
        day: str | None = None,
        subject_id: str | None = None,
    ) -> bool:
        """Register unified batch report outputs.

        Args:
            batch_id: Unique batch identifier.
            unified_excel: Path to unified Excel report.
            session_count: Number of sessions in batch.
            project_data: The project data dictionary.
            project_path: Path to the project root directory.
            save_project_fn: Callback to save the project.
            group: Optional experimental group.
            day: Optional day identifier.
            subject_id: Optional subject identifier.

        Returns:
            True if registration successful.
        """
        if not project_data:
            log.warning("project.batch_outputs.no_project")
            return False

        # Ensure batch_reports section exists
        if "batch_reports" not in project_data:
            project_data["batch_reports"] = {}

        # Register batch
        project_data["batch_reports"][batch_id] = {
            "unified_excel": Path(unified_excel).as_posix(),
            "session_count": session_count,
            "group": group,
            "day": day,
            "subject_id": subject_id,
            "created_at": datetime.now().isoformat(),
        }

        log.info(
            "project.batch_outputs.registered",
            batch_id=batch_id,
            session_count=session_count,
        )

        if project_path:
            save_project_fn()

        return True

    @staticmethod
    def get_batch_reports(project_data: dict[str, Any]) -> dict[str, dict]:
        """Get all registered batch reports.

        Args:
            project_data: The project data dictionary.

        Returns:
            Dictionary mapping batch_id to batch metadata.
        """
        if not project_data:
            return {}
        return project_data.get("batch_reports", {})
