"""Project lifecycle management — creation, migration, and batch assembly.

Phase 4.2: Extracted from ProjectManager to reduce class size.
Handles project initialization, parameter validation, settings snapshot,
video batch construction, and backward-compatibility migrations.

All methods are static or class-level — they receive explicit data/callbacks
instead of holding references, avoiding circular dependencies.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
import yaml

from zebtrack.core.exceptions import ProjectInvalidError
from zebtrack.core.project.zone_manager import ZoneManager
from zebtrack.i18n import _
from zebtrack.utils import IntegrityError, calculate_sha256

if TYPE_CHECKING:
    from collections.abc import Callable

log = structlog.get_logger()

# Faixas aceitas na criação de um projeto. São a FONTE ÚNICA: o assistente as
# importa em ``WizardService.validate_basic_calibration`` para recusar o valor
# no passo em que ele é digitado.
#
# Antes de existirem como constantes, as mesmas faixas viviam só nos ``if``
# abaixo, e o assistente não as conhecia. Um intervalo de análise de 60 —
# plausível, e até sugerido pela dica do campo ("quanto maior, mais rápido") —
# passava por todos os cinco passos e só era recusado aqui, por um
# ``ValueError`` cru em inglês que subia até o event bus e era engolido pelo
# ``except Exception`` dele. O assistente fechava sem criar projeto e sem dizer
# por quê.
MIN_AQUARIUMS = 1
MAX_AQUARIUMS = 100
MIN_ANIMALS_PER_AQUARIUM = 1
MAX_ANIMALS_PER_AQUARIUM = 100
# 0 cm é VÁLIDO e significa "sem calibração" — análise em pixels.
MIN_AQUARIUM_DIMENSION_CM = 0.0
MAX_AQUARIUM_DIMENSION_CM = 500.0
MIN_INTERVAL_FRAMES = 1
MAX_INTERVAL_FRAMES = 30

CONFIG_FILE_NAME = "project_config.json"
SETTINGS_SNAPSHOT_FILE_NAME = "config_snapshot.yaml"


class ProjectLifecycleManager:
    """Handles project creation, migration, and video batch assembly.

    All public methods are static — they receive explicit parameters and
    callback functions, keeping this class free of circular import issues.
    """

    # ------------------------------------------------------------------
    # Project persistence (load / save)
    # ------------------------------------------------------------------

    @staticmethod
    def load_project_data(
        project_path: Path,
        load_config_fn: Callable[[Path], dict],
        apply_migrations_fn: Callable[[dict, Any], tuple[dict, bool, list[str]]],
    ) -> tuple[dict, bool, list[str]]:
        """Load, validate, and migrate project data from disk.

        Args:
            project_path: Directory containing the project config.
            load_config_fn: Callable that reads config from project_path.
            apply_migrations_fn: Callable(loaded_data, log_context) → (data, applied, fields).

        Returns:
            Tuple of (project_data, migration_applied, migrated_fields).

        Raises:
            ProjectInvalidError: If config file not found or unreadable.
        """
        config_path = os.path.join(project_path, CONFIG_FILE_NAME)
        log_context = log.bind(path=config_path)
        log_context.info("project.load.start")

        if not os.path.exists(config_path):
            log_context.error("project.load.not_found")
            raise ProjectInvalidError(
                message=_(
                    "Project configuration file '{filename}' not found in the selected "
                    "directory: {path}\n\nPlease make sure you selected a valid project "
                    "folder."
                ).format(filename=CONFIG_FILE_NAME, path=project_path),
                path=project_path,
            )

        try:
            loaded_data = load_config_fn(project_path)
            loaded_data, migration_applied, migrated_fields = apply_migrations_fn(
                loaded_data, log_context
            )
            log_context.info(
                "project.load.success",
                project_name=loaded_data.get("project_name"),
            )
            return loaded_data, migration_applied, migrated_fields
        except (OSError, json.JSONDecodeError, IntegrityError) as e:
            log_context.error("project.load.error", exc_info=e)
            raise ProjectInvalidError(
                message=_(
                    "Failed to load or parse the project configuration file: {path}\n\n"
                    "The file may be corrupted or unreadable.\n\nError: {error}"
                ).format(path=config_path, error=e),
                path=project_path,
                cause=e,
            ) from e

    @staticmethod
    def save_project_data(
        project_path: Path | str | None,
        project_data: dict,
        save_config_fn: Callable[[Path | str, dict], None],
    ) -> None:
        """Persist project data to disk with validation and error handling.

        Args:
            project_path: Directory where the config file lives.
            project_data: The project dict to serialize.
            save_config_fn: Callable(project_path, project_data) that writes JSON.

        Raises:
            ProjectInvalidError: If project path is not set or save fails.
        """
        if not project_path:
            log.debug("project.save.no_path", reason="project not yet created")
            raise ProjectInvalidError(
                message=_(
                    "Cannot save the project: the project path is not set.\n\n"
                    "The project must be created before it can be saved."
                ),
            )

        try:
            save_config_fn(project_path, project_data)
            log.info("project.save.success", path=project_path)
        except PermissionError as e:
            log.error("project.save.permission_denied", path=project_path, exc_info=e)
            raise ProjectInvalidError(
                message=_(
                    "Permission denied while saving the project: {path}\n\n"
                    "Check that you have write permission on the folder.\n\nError: {error}"
                ).format(path=project_path, error=e),
                path=project_path,
                cause=e,
            ) from e
        except OSError as e:
            log.error("project.save.io_error", path=project_path, exc_info=e)
            raise ProjectInvalidError(
                message=_(
                    "I/O error while saving the project: {path}\n\n"
                    "Check the disk space and the permissions.\n\nError: {error}"
                ).format(path=project_path, error=e),
                path=project_path,
                cause=e,
            ) from e
        except (json.JSONDecodeError, TypeError, ValueError) as e:
            log.error("project.save.serialization_error", path=project_path, exc_info=e)
            raise ProjectInvalidError(
                message=_(
                    "Error serialising the project data: {path}\n\n"
                    "The project data may be corrupted.\n\nError: {error}"
                ).format(path=project_path, error=e),
                path=project_path,
                cause=e,
            ) from e
        # except Exception justified: project persistence boundary — heterogeneous I/O
        except Exception as e:
            log.error("project.save.unexpected_error", path=project_path, exc_info=e)
            raise ProjectInvalidError(
                message=_(
                    "Unexpected error while saving the project: {path}\n\n"
                    "Please check the folder permissions.\n\nError: {error}"
                ).format(path=project_path, error=e),
                path=project_path,
                cause=e,
            ) from e

    # ------------------------------------------------------------------
    # Parameter validation
    # ------------------------------------------------------------------

    @staticmethod
    def validate_project_parameters(
        num_aquariums: int,
        animals_per_aquarium: int,
        aquarium_width_cm: float,
        aquarium_height_cm: float,
        analysis_interval_frames: int,
        display_interval_frames: int,
        camera_index: int,
        project_type: str,
    ) -> None:
        """Validate project creation parameters.

        Phase 3.3: Extracted from create_new_project to reduce complexity (C901).
        Validation bounds match Pydantic models in ui/wizard/models.py.

        Args:
            num_aquariums: Number of aquariums/arenas
            animals_per_aquarium: Number of animals per aquarium
            aquarium_width_cm: Aquarium width in cm (0 = no calibration)
            aquarium_height_cm: Aquarium height in cm (0 = no calibration)
            analysis_interval_frames: Detection interval in frames
            display_interval_frames: Overlay update interval in frames
            camera_index: Camera device index
            project_type: Type of project ("Pre-recorded" or "Live")

        Raises:
            ValueError: If any parameter is invalid.
        """
        # Validate aquarium count
        if num_aquariums < MIN_AQUARIUMS:
            # Developer-facing guards: they name the code parameter, are
            # raised before any dialog exists, and are English without _().
            raise ValueError(f"num_aquariums must be >= {MIN_AQUARIUMS}")
        if num_aquariums > MAX_AQUARIUMS:
            raise ValueError(f"num_aquariums must be <= {MAX_AQUARIUMS} (practical limit)")

        # Validate animals per aquarium
        if animals_per_aquarium < MIN_ANIMALS_PER_AQUARIUM:
            raise ValueError(f"animals_per_aquarium must be >= {MIN_ANIMALS_PER_AQUARIUM}")
        if animals_per_aquarium > MAX_ANIMALS_PER_AQUARIUM:
            raise ValueError(
                f"animals_per_aquarium must be <= {MAX_ANIMALS_PER_AQUARIUM} (practical limit)"
            )

        # Phase 1.2: Calibration dimensions — 0 means "no calibration", valid
        if aquarium_width_cm < MIN_AQUARIUM_DIMENSION_CM:
            raise ValueError("aquarium_width_cm must be >= 0 (0 = no calibration)")
        if aquarium_width_cm > MAX_AQUARIUM_DIMENSION_CM:
            raise ValueError(
                f"aquarium_width_cm must be <= {MAX_AQUARIUM_DIMENSION_CM:g} cm (unrealistic value)"
            )

        if aquarium_height_cm < MIN_AQUARIUM_DIMENSION_CM:
            raise ValueError("aquarium_height_cm must be >= 0 (0 = no calibration)")
        if aquarium_height_cm > MAX_AQUARIUM_DIMENSION_CM:
            raise ValueError(
                f"aquarium_height_cm must be <= {MAX_AQUARIUM_DIMENSION_CM:g} cm "
                "(unrealistic value)"
            )

        # Validate frame intervals
        if analysis_interval_frames < MIN_INTERVAL_FRAMES:
            raise ValueError(f"analysis_interval_frames must be >= {MIN_INTERVAL_FRAMES}")
        if analysis_interval_frames > MAX_INTERVAL_FRAMES:
            raise ValueError(f"analysis_interval_frames must be <= {MAX_INTERVAL_FRAMES}")

        if display_interval_frames < MIN_INTERVAL_FRAMES:
            raise ValueError(f"display_interval_frames must be >= {MIN_INTERVAL_FRAMES}")
        if display_interval_frames > MAX_INTERVAL_FRAMES:
            raise ValueError(f"display_interval_frames must be <= {MAX_INTERVAL_FRAMES}")

        # Validate camera index
        if camera_index < 0:
            raise ValueError("camera_index must be >= 0")
        if camera_index > 10:
            raise ValueError("camera_index must be <= 10 (device limit)")

        # Validate project type (case-insensitive)
        valid_types = ["Pre-recorded", "Live"]
        if not any(project_type.lower() == vt.lower() for vt in valid_types):
            raise ValueError(
                f"project_type must be one of: {', '.join(valid_types)}\nGot: {project_type}"
            )

    # ------------------------------------------------------------------
    # Settings snapshot
    # ------------------------------------------------------------------

    @staticmethod
    def save_settings_snapshot(
        project_path: Path | None,
        settings_obj: Any,
    ) -> bool:
        """Save a snapshot of the current settings to the project directory.

        Args:
            project_path: Path to the project directory.
            settings_obj: Pydantic Settings object (or None / mock).

        Returns:
            True if saved successfully (or gracefully skipped), False on error.
        """
        if not project_path:
            return False

        snapshot_path = os.path.join(project_path, SETTINGS_SNAPSHOT_FILE_NAME)
        try:
            # Check if settings is available and is a real settings object (not a mock)
            if settings_obj is None:
                log.debug("settings.snapshot.skipped", reason="settings not injected")
                return True  # Don't block project creation in tests

            if not hasattr(settings_obj, "model_dump_json") or not callable(
                settings_obj.model_dump_json
            ):
                log.debug(
                    "settings.snapshot.skipped",
                    reason="settings not available or mocked",
                )
                return True

            json_str = settings_obj.model_dump_json()
            # Verify it's actually a string (not a mock)
            if not isinstance(json_str, str):
                log.debug(
                    "settings.snapshot.skipped",
                    reason="model_dump_json returned non-string",
                )
                return True

            settings_dict = json.loads(json_str)
            with open(snapshot_path, "w", encoding="utf-8") as f:
                yaml.dump(settings_dict, f, indent=4, sort_keys=False)
            log.info("settings.snapshot.saved", path=snapshot_path)
            return True
        except (OSError, TypeError, ValueError) as e:
            log.error("settings.snapshot.save_error", error=str(e))
            return False

    # ------------------------------------------------------------------
    # Project creation
    # ------------------------------------------------------------------

    @staticmethod
    def create_new_project(
        project_path: Path | str,
        project_type: str,
        settings_obj: Any,
        default_analysis_profile_fn,
        *,
        use_openvino: bool = False,
        openvino_device: str = "AUTO",
        active_weight: str | None = None,
        num_aquariums: int = 1,
        animals_per_aquarium: int = 1,
        aquarium_width_cm: float = 0.0,
        aquarium_height_cm: float = 0.0,
        use_timed_recording: bool = False,
        recording_duration_s: int = 0,
        use_countdown: bool = False,
        countdown_duration_s: int = 0,
        use_single_subject_tracker: bool | None = None,
        analysis_interval_frames: int = 10,
        display_interval_frames: int = 10,
        camera_index: int = 0,
        camera_friendly_name: str = "",
        use_arduino: bool = False,
        arduino_port: str = "",
        external_trigger_mode: bool = False,
        preserve_real_aquarium_shape: bool = False,
        experiment_days: int | None = None,
        subjects_per_group: int | None = None,
        num_groups: int | None = None,
        group_names: list[str] | None = None,
        _wizard_metadata: dict | None = None,
        analysis_window: dict | None = None,
    ) -> dict[str, Any]:
        """Initialize a new project, creating its directory and config file.

        Returns the assembled ``project_data`` dict (the caller must assign it
        to ``self.project_data`` and ``self.project_path``). Adding the initial
        videos and persisting the project are the CALLER's steps
        (``ProjectManager.create_new_project`` does both); this method neither
        receives the videos nor saves.

        Args:
            project_path: Directory where the project lives.
            project_type: "Pre-recorded" or "Live".
            settings_obj: Injected Settings instance (may be None in tests).
            default_analysis_profile_fn: Callable returning a default profile dict.
            **kwargs: All remaining project parameters — see ``ProjectManager.create_new_project``.

        Returns:
            The fully assembled ``project_data`` dictionary.
        """
        project_path = Path(project_path) if isinstance(project_path, str) else project_path

        log_context = log.bind(
            project_path=project_path,
            project_type=project_type,
            use_openvino=use_openvino,
            active_weight=active_weight,
            num_aquariums=num_aquariums,
            animals_per_aquarium=animals_per_aquarium,
        )
        log_context.info("project.create.start")

        # Validate all parameters
        ProjectLifecycleManager.validate_project_parameters(
            num_aquariums=num_aquariums,
            animals_per_aquarium=animals_per_aquarium,
            aquarium_width_cm=aquarium_width_cm,
            aquarium_height_cm=aquarium_height_cm,
            analysis_interval_frames=analysis_interval_frames,
            display_interval_frames=display_interval_frames,
            camera_index=camera_index,
            project_type=project_type,
        )

        try:
            os.makedirs(project_path, exist_ok=True)
        except OSError as e:
            log.error("project.create.dir_error", error=str(e))
            raise ProjectInvalidError(
                message=_(
                    "Could not create the project directory: {error}\n\n"
                    "Please check the folder permissions and that the path is valid."
                ).format(error=e),
                path=project_path,
                cause=e,
            ) from e

        ProjectLifecycleManager.save_settings_snapshot(project_path, settings_obj)

        safe_camera_index = camera_index if camera_index is not None else 0
        safe_use_arduino = bool(use_arduino)
        safe_arduino_port = arduino_port or ""
        safe_external_trigger = bool(external_trigger_mode) and safe_use_arduino
        if use_single_subject_tracker is None:
            tracker_pref = animals_per_aquarium == 1
        else:
            tracker_pref = bool(use_single_subject_tracker)

        project_data: dict[str, Any] = {
            "project_name": os.path.basename(project_path),
            "project_type": project_type,
            "calibration": {
                "num_aquariums": num_aquariums,
                "animals_per_aquarium": animals_per_aquarium,
                "aquarium_width_cm": aquarium_width_cm,
                "aquarium_height_cm": aquarium_height_cm,
            },
            "use_openvino": use_openvino,
            "openvino_device": (openvino_device or "AUTO").upper(),
            "active_weight": active_weight,
            "model_overrides": {
                "active_weight": None,
                "use_openvino": None,
                "device": (openvino_device or "AUTO").upper(),
                "slot_weights": {},
                # ADR-009: explicit class roles, valid only for the weight whose
                # sha256 is recorded next to them. None = resolve by aliases.
                "class_roles": None,
                "class_roles_weight_sha256": None,
            },
            "use_timed_recording": use_timed_recording,
            "recording_duration_s": recording_duration_s,
            # Durações por bloco/cobaia que fogem do padrão do projeto. Chaves
            # montadas por ``session_duration_resolver.duration_override_key``;
            # vazio significa "todo mundo usa recording_duration_s".
            "session_duration_overrides": {},
            "use_countdown": use_countdown,
            "countdown_duration_s": countdown_duration_s,
            "batches": [],
            "groups": group_names if group_names else [],
            "num_groups": num_groups,
            "experiment_days": experiment_days,
            "subjects_per_group": subjects_per_group,
            "last_selected_day": 1,
            "last_selected_group": group_names[0] if group_names else None,
            "analysis_interval_frames": analysis_interval_frames,
            "display_interval_frames": display_interval_frames,
            "camera_index": safe_camera_index,
            "camera_friendly_name": camera_friendly_name or "",
            "use_arduino": safe_use_arduino,
            "arduino_port": safe_arduino_port,
            "external_trigger_mode": safe_external_trigger,
            "preserve_real_aquarium_shape": bool(preserve_real_aquarium_shape),
            # ADR-011/012: START/STOP conditions (validated by the wizard); None = whole recording.
            "analysis_window": analysis_window,
            "tracking": {
                "use_single_subject_tracker": tracker_pref,
            },
            "detection_zones": {},
            "zones_by_video": {},
            "analysis_profiles": [default_analysis_profile_fn()],
            "roi_templates": [],
        }

        # Add wizard metadata if provided (from wizard v1.5+)
        if _wizard_metadata:
            project_data["_wizard_metadata"] = _wizard_metadata
            _apply_wizard_multi_aquarium(project_data, _wizard_metadata)

        log_context.info("project.create.success")
        return project_data

    # ------------------------------------------------------------------
    # Video batch construction
    # ------------------------------------------------------------------

    @staticmethod
    def add_video_batch(
        project_data: dict[str, Any],
        video_files: list[dict],
    ) -> None:
        """Build a new batch dict from *video_files* and append it to *project_data*.

        This is a pure data-manipulation helper; it does **not** call
        ``save_project`` — the caller decides when to persist.

        Args:
            project_data: The mutable project data dictionary.
            video_files: A list of video dicts from ``scan_input_paths``.
        """
        if not video_files:
            return

        new_batch: dict[str, Any] = {
            "timestamp": datetime.now().isoformat(),
            "videos": [],
        }

        for video_info in video_files:
            # Handle both string paths and dict formats
            if isinstance(video_info, str):
                video_path = video_info
                has_data = False
                metadata: dict[str, Any] = {}
                video_info = {"path": video_path}
            else:
                video_path = video_info["path"]
                has_data = bool(
                    video_info.get(
                        "has_data",
                        video_info.get("has_complete_data", False),
                    )
                )
                metadata = dict(video_info.get("metadata") or {})

            # Ensure video_path is always a POSIX string for consistency
            video_path = Path(video_path).as_posix()
            video_hash = calculate_sha256(video_path)

            for key in (
                "group",
                "group_display_name",
                "day",
                "subject",
                "is_multi_subject",
                "subject_entries",
            ):
                value = video_info.get(key)
                if value is not None and (
                    value != "" or isinstance(value, int | float | bool | list)
                ):
                    metadata.setdefault(key, value)

            # Remove empty values to keep JSON compact
            filtered_metadata: dict[str, Any] = {
                key: value
                for key, value in metadata.items()
                if value is not None
                and (value != "" or isinstance(value, int | float | bool | list | dict))
            }

            video_entry: dict[str, Any] = {
                "path": video_path,
                "sha256": video_hash,
                "status": "processed" if has_data else "pending",
                "has_arena": bool(video_info.get("has_arena", False)),
                "has_rois": bool(video_info.get("has_rois", False)),
                "has_trajectory": bool(video_info.get("has_trajectory", False)),
                "has_complete_data": bool(
                    video_info.get("has_complete_data", has_data),
                ),
                "zones_finalized": False,
            }

            if filtered_metadata:
                video_entry["metadata"] = filtered_metadata

            new_batch["videos"].append(video_entry)

        project_data.setdefault("batches", []).append(new_batch)

        metadata_count = sum(1 for v in new_batch["videos"] if "metadata" in v)
        arena_count = sum(1 for v in new_batch["videos"] if v.get("has_arena"))
        trajectory_count = sum(1 for v in new_batch["videos"] if v.get("has_trajectory"))

        log.info(
            "project.batch.added",
            count=len(video_files),
            with_metadata=metadata_count,
            with_arena=arena_count,
            with_trajectory=trajectory_count,
        )

    # ------------------------------------------------------------------
    # Backward-compatibility migrations
    # ------------------------------------------------------------------

    @staticmethod
    def _migrated_single_subject_flag(loaded_data: dict, settings_obj: Any) -> bool:
        """``tracking.use_single_subject_tracker`` for a project that lacks it.

        The project's own animal count first (#649): the global setting (False
        by default) turned a one-rat project into a multi-subject one the
        moment it was opened without a ``tracking`` stanza.
        """
        from zebtrack.core.services.single_subject_policy import (
            resolve_project_single_subject,
        )

        decision = resolve_project_single_subject(
            {k: v for k, v in loaded_data.items() if k != "tracking"}
        )
        if decision is not None:
            return decision.single
        if settings_obj and hasattr(settings_obj, "tracking"):
            return bool(settings_obj.tracking.use_single_subject_tracker)
        return False

    @staticmethod
    def apply_project_migrations(
        loaded_data: dict,
        log_context: Any,
        settings_obj: Any = None,
        default_analysis_profile_fn=None,
    ) -> tuple[dict, bool, list[str]]:
        """Apply backward compatibility migrations to loaded project data.

        Args:
            loaded_data: Raw project data dictionary loaded from JSON.
            log_context: Bound structlog logger for contextual logging.
            settings_obj: Settings instance (for tracker default).
            default_analysis_profile_fn: Callable returning a default profile dict.

        Returns:
            Tuple of (migrated_data, migration_applied, migrated_fields).
        """
        migration_applied = False
        migrated_fields: list[str] = []

        if (
            "calibration" in loaded_data
            and "animals_per_aquarium" not in loaded_data["calibration"]
        ):
            loaded_data["calibration"]["animals_per_aquarium"] = 1
            migration_applied = True
            migrated_fields.append("calibration.animals_per_aquarium")
            log_context.info(
                "project.load.backward_compatibility",
                message="Added missing animals_per_aquarium field with default value 1",
            )

        # Add defaults for legacy projects missing interval/camera/arduino fields
        dropped_zone_keys = ZoneManager.drop_tree_row_zone_keys(loaded_data)
        if dropped_zone_keys:
            migration_applied = True
            migrated_fields.append("zones_by_video")
            log_context.info(
                "project.load.dropped_tree_row_zone_keys",
                count=len(dropped_zone_keys),
                keys=dropped_zone_keys,
            )

        if "analysis_interval_frames" not in loaded_data:
            loaded_data["analysis_interval_frames"] = 10
            migration_applied = True
            migrated_fields.append("analysis_interval_frames")

        if "display_interval_frames" not in loaded_data:
            loaded_data["display_interval_frames"] = 10
            migration_applied = True
            migrated_fields.append("display_interval_frames")

        # Projetos anteriores à duração por cobaia. Também normaliza o caso de um
        # JSON editado à mão que trocou o dict por outro tipo — o resolver
        # toleraria, mas ``set_duration_override`` precisa de um dict de verdade.
        if not isinstance(loaded_data.get("session_duration_overrides"), dict):
            loaded_data["session_duration_overrides"] = {}
            migration_applied = True
            migrated_fields.append("session_duration_overrides")

        # Per-project analysis thresholds (freezing, sharp turn, Savitzky-Golay
        # window). NORMALIZES THE TYPE ONLY — deliberately stamps no value: an
        # old project never declared these numbers, and inventing them here from
        # the session settings would freeze exactly the leak this dict exists to
        # close (an earlier ad-hoc run may have rewritten the shared object).
        # Absent means "use the session baseline", which is both correct and
        # reproducible.
        if not isinstance(loaded_data.get("analysis_parameters"), dict):
            loaded_data["analysis_parameters"] = {}
            migration_applied = True
            migrated_fields.append("analysis_parameters")

        if "analysis_profiles" not in loaded_data or not loaded_data.get("analysis_profiles"):
            default_profile = (
                default_analysis_profile_fn()
                if default_analysis_profile_fn
                # STORED in project.json. Kept English and aligned with the
                # canonical AssetManager._default_analysis_profile(), which
                # already writes "default": a stored profile name that changed
                # with ui.language would differ per machine for the same project.
                else {
                    "name": "default",
                    "description": "Default analysis profile",
                    "settings": {},
                }
            )
            loaded_data["analysis_profiles"] = [default_profile]
            migration_applied = True
            migrated_fields.append("analysis_profiles")

        tracker_flag = ProjectLifecycleManager._migrated_single_subject_flag(
            loaded_data, settings_obj
        )
        tracking_defaults = {"use_single_subject_tracker": tracker_flag}
        if "tracking" not in loaded_data or not isinstance(loaded_data.get("tracking"), dict):
            loaded_data["tracking"] = dict(tracking_defaults)
            migration_applied = True
            migrated_fields.append("tracking")
        else:
            existing_tracking = loaded_data["tracking"]
            if (
                "use_single_subject_tracker" not in existing_tracking
                or existing_tracking["use_single_subject_tracker"] is None
            ):
                existing_tracking["use_single_subject_tracker"] = tracking_defaults[
                    "use_single_subject_tracker"
                ]
                migration_applied = True
                migrated_fields.append("tracking.use_single_subject_tracker")

        if "roi_templates" not in loaded_data or not isinstance(
            loaded_data.get("roi_templates"), list
        ):
            loaded_data["roi_templates"] = []
            migration_applied = True
            migrated_fields.append("roi_templates")

        if "camera_index" not in loaded_data or loaded_data["camera_index"] is None:
            loaded_data["camera_index"] = 0
            migration_applied = True
            migrated_fields.append("camera_index")

        if "camera_friendly_name" not in loaded_data or loaded_data["camera_friendly_name"] is None:
            loaded_data["camera_friendly_name"] = ""
            migration_applied = True
            migrated_fields.append("camera_friendly_name")

        if "preserve_real_aquarium_shape" not in loaded_data:
            loaded_data["preserve_real_aquarium_shape"] = False
            migration_applied = True
            migrated_fields.append("preserve_real_aquarium_shape")

        if "openvino_device" not in loaded_data or loaded_data["openvino_device"] is None:
            loaded_data["openvino_device"] = "AUTO"
            migration_applied = True
            migrated_fields.append("openvino_device")

        if "use_arduino" not in loaded_data or loaded_data["use_arduino"] is None:
            loaded_data["use_arduino"] = False
            migration_applied = True
            migrated_fields.append("use_arduino")

        if "arduino_port" not in loaded_data or loaded_data["arduino_port"] is None:
            loaded_data["arduino_port"] = ""
            migration_applied = True
            migrated_fields.append("arduino_port")

        if (
            "external_trigger_mode" not in loaded_data
            or loaded_data["external_trigger_mode"] is None
        ):
            loaded_data["external_trigger_mode"] = False
            migration_applied = True
            migrated_fields.append("external_trigger_mode")

        v8_fields = _apply_v8_defaults(loaded_data)
        if v8_fields:
            migration_applied = True
            migrated_fields.extend(v8_fields)

        # Add file_hash for legacy projects that don't have it
        if "file_hash" not in loaded_data:
            loaded_data["file_hash"] = {}
            migration_applied = True
            migrated_fields.append("file_hash")

        return loaded_data, migration_applied, migrated_fields


# ------------------------------------------------------------------
# Module-level helper (avoids method bloat)
# ------------------------------------------------------------------


def _ensure_model_overrides_defaults(loaded_data: dict[str, Any]) -> bool:
    """Normalize legacy ``model_overrides`` records during project migration."""
    overrides = loaded_data.get("model_overrides")
    overrides_updated = False
    if not isinstance(overrides, dict):
        overrides = {
            "active_weight": None,
            "use_openvino": None,
            "device": "AUTO",
            "slot_weights": {},
            "class_roles": None,
            "class_roles_weight_sha256": None,
        }
        overrides_updated = True
    else:
        for v8_key in ("class_roles", "class_roles_weight_sha256"):
            if v8_key not in overrides:
                overrides[v8_key] = None
                overrides_updated = True
        if "active_weight" not in overrides:
            overrides["active_weight"] = None
            overrides_updated = True
        if "use_openvino" not in overrides:
            overrides["use_openvino"] = None
            overrides_updated = True
        if "device" not in overrides:
            overrides["device"] = loaded_data.get("openvino_device", "AUTO")
            overrides_updated = True
        if "slot_weights" not in overrides or not isinstance(overrides.get("slot_weights"), dict):
            overrides["slot_weights"] = {}
            overrides_updated = True

    if overrides_updated:
        loaded_data["model_overrides"] = overrides
    return overrides_updated


def _apply_v8_defaults(loaded_data: dict[str, Any]) -> list[str]:
    """``model_overrides`` normalisation plus the v8 additive defaults (ADR-012).

    Returns the migrated field names, in the order they were applied.
    """
    added: list[str] = []
    if _ensure_model_overrides_defaults(loaded_data):
        added.append("model_overrides")
    if "analysis_window" not in loaded_data:
        loaded_data["analysis_window"] = None  # None = the whole recording
        added.append("analysis_window")
    if _backfill_model_selection(loaded_data):
        added.append("model_selection")
    return added


_MODEL_SELECTION_KEYS = ("aquarium_method", "animal_method")
_VALID_METHODS = ("seg", "det")


def _backfill_model_selection(loaded_data: dict[str, Any]) -> bool:
    """Recover the det/seg methods a pre-8.0 project chose in the wizard.

    Until 8.0 the wizard's choice lived only in
    ``_wizard_metadata["model_selection"]`` and reopening the project used the
    GLOBAL method. A project that already has ``model_selection`` is never
    touched; one whose wizard recorded nothing usable keeps the global fallback.
    """
    if isinstance(loaded_data.get("model_selection"), dict):
        return False
    wizard = loaded_data.get("_wizard_metadata")
    selection = wizard.get("model_selection") if isinstance(wizard, dict) else None
    if not isinstance(selection, dict):
        return False
    recovered = {
        key: selection[key] for key in _MODEL_SELECTION_KEYS if selection.get(key) in _VALID_METHODS
    }
    if not recovered:
        return False
    loaded_data["model_selection"] = recovered
    return True


def _apply_wizard_multi_aquarium(
    project_data: dict[str, Any],
    wizard_metadata: dict,
) -> None:
    """Inject ``multi_aquarium`` config from wizard regex patterns.

    Called during ``create_new_project`` when ``_wizard_metadata`` is provided.
    """
    custom_patterns = wizard_metadata.get("custom_regex_patterns")
    if not custom_patterns or not isinstance(custom_patterns, dict):
        return

    from zebtrack.ui.wizard.models import MultiAquariumData

    try:
        combined_pattern = MultiAquariumData.build_combined_regex_pattern(
            group_pattern=custom_patterns.get("group_pattern"),
            day_pattern=custom_patterns.get("day_pattern"),
            subject_pattern=custom_patterns.get("subject_pattern"),
        )

        if combined_pattern:
            project_data["calibration"]["multi_aquarium"] = {
                "enabled": False,
                "regex_pattern": combined_pattern,
                "regex_group_field": "group",
                "regex_subject_field": "subject",
                "regex_day_field": "day",
                "aquarium_configs": [],
            }
            log.info(
                "project.create.multi_aquarium_config_saved",
                has_regex=True,
                regex_pattern_preview=combined_pattern[:80],
            )
        else:
            log.warning(
                "project.create.multi_aquarium_no_combined_pattern",
                group_pattern=custom_patterns.get("group_pattern"),
                day_pattern=custom_patterns.get("day_pattern"),
                subject_pattern=custom_patterns.get("subject_pattern"),
            )
    # except Exception justified: legacy data migration — unknown data format variants
    except Exception as e:
        log.error(
            "project.create.multi_aquarium_conversion_failed",
            error=str(e),
            patterns=custom_patterns,
        )
