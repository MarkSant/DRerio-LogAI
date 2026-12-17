"""
Pydantic models for wizard data validation.

These models provide type-safe, validated data structures for wizard steps,
replacing plain dictionaries with validated models that ensure data integrity.
"""

import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import structlog
from pydantic import BaseModel, BeforeValidator, Field, field_validator, model_validator

from zebtrack.core.services import trial_policy
from zebtrack.core.services.experiment_profile import (
    ANIMAL_MODEL_KEY,
    PROTOCOL_KEY,
    AnimalModel,
    ProtocolId,
    forced_animal_model,
    resolve_experiment_profile,
)
from zebtrack.i18n import _
from zebtrack.settings import MAX_PLAUSIBLE_SPEED_LIMIT_CM_S, THIGMOTAXIS_MAX_DISTANCE_CM

log = structlog.get_logger()

#: The Barnes protocol needs every frame: the encounter and the burrow entry last
#: a fraction of a second, and the recordings run at ~10 fps (CONTRACTS §9).
BARNES_ANALYSIS_INTERVAL_FRAMES = 1

# =============================================================================
# Behavioral Analysis Enums and Models
# =============================================================================


class AquariumPerspective(StrEnum):
    """Perspective/view angle of the aquarium camera.

    This affects which behavioral metrics can be calculated:
    - TOP_DOWN: Camera above the aquarium looking down. Thigmotaxis available.
    - LATERAL: Camera on the side of the aquarium. Both thigmotaxis and geotaxis available.
    """

    TOP_DOWN = "top_down"
    LATERAL = "lateral"


class GeotaxisMode(StrEnum):
    """Mode for calculating geotaxis (preference for bottom of aquarium).

    - DISTANCE: Use a fixed distance threshold from the bottom.
    - ZONES: Divide the aquarium height into N equal zones.
    """

    DISTANCE = "distance"
    ZONES = "zones"


def _degrade_animal_model(value: Any) -> Any:
    """An unknown animal model reads as ``other``, as in every analysis path."""
    if isinstance(value, AnimalModel):
        return value
    return resolve_experiment_profile(behavioral_config={ANIMAL_MODEL_KEY: value}).animal_model


def _degrade_protocol(value: Any) -> Any:
    """An unknown protocol reads as ``generic``, as in every analysis path."""
    if isinstance(value, ProtocolId):
        return value
    return resolve_experiment_profile(behavioral_config={PROTOCOL_KEY: value}).protocol


def _degrade_protocol_params(value: Any) -> Any:
    """Keep each protocol's parameters block that is a mapping; anything else is dropped."""
    if not isinstance(value, Mapping):
        return {}
    return {str(name): dict(block) for name, block in value.items() if isinstance(block, Mapping)}


class BehavioralAnalysisData(BaseModel):
    """Configuration for behavioral analysis metrics.

    Controls thigmotaxis (wall preference) and geotaxis (bottom preference) parameters.
    Geotaxis is only available for lateral perspective views.

    It also carries the experiment profile (ADR-014): the animal model, the
    protocol and the protocol's own parameters. The model ignores unknown keys,
    so a profile key without a field here would vanish on validation. A bad token
    DEGRADES (unknown animal model -> ``other``, unknown protocol -> ``generic``)
    instead of failing a wizard that merely loaded an old or foreign template.
    """

    animal_model: Annotated[AnimalModel, BeforeValidator(_degrade_animal_model)] = Field(
        default=AnimalModel.ZEBRAFISH,
        description="What is being studied; a protocol may force it (Barnes: rodent)",
    )
    protocol: Annotated[ProtocolId, BeforeValidator(_degrade_protocol)] = Field(
        default=ProtocolId.GENERIC,
        description="Behavioural protocol that drives the zones, window and metrics",
    )
    protocol_params: Annotated[
        dict[str, dict[str, Any]], BeforeValidator(_degrade_protocol_params)
    ] = Field(
        default_factory=dict,
        description="Parameters of each protocol, e.g. {'barnes': {'table_diameter_cm': 184}}",
    )
    aquarium_perspective: AquariumPerspective = Field(
        default=AquariumPerspective.TOP_DOWN,
        description="Camera perspective/view angle of the aquarium",
    )
    thigmotaxis_distance_cm: float = Field(
        default=1.5,
        ge=0.1,
        le=THIGMOTAXIS_MAX_DISTANCE_CM,
        description="Distance threshold (cm) for thigmotaxis 'near wall' calculation",
    )
    geotaxis_enabled: bool = Field(
        default=False,
        description="Enable geotaxis analysis (only for lateral perspective)",
    )
    geotaxis_mode: GeotaxisMode = Field(
        default=GeotaxisMode.DISTANCE,
        description="Mode for geotaxis calculation",
    )
    geotaxis_distance_cm: float = Field(
        default=1.5,
        ge=0.1,
        le=10.0,
        description="Distance threshold (cm) for geotaxis 'near bottom' calculation",
    )
    geotaxis_num_zones: int = Field(
        default=3,
        ge=2,
        le=10,
        description="Number of vertical zones to divide the aquarium into",
    )
    geotaxis_bottom_zones: int = Field(
        default=1,
        ge=1,
        le=2,
        description="Number of bottom zones to consider as 'bottom' (1 or 2)",
    )
    max_plausible_speed_cm_s: float | None = Field(
        default=None,
        gt=0.0,
        le=MAX_PLAUSIBLE_SPEED_LIMIT_CM_S,
        description=(
            "Speed (cm/s) above which a frame is flagged as implausible (#695). None "
            "falls back to settings.behavioral_analysis.max_plausible_speed_cm_s."
        ),
    )

    @model_validator(mode="after")
    def validate_geotaxis_settings(self) -> "BehavioralAnalysisData":
        """Apply what the protocol forces, then validate geotaxis by perspective and mode."""
        # A protocol that is only run with one animal model and view imposes them.
        forced = forced_animal_model(self.protocol)
        if forced is not None:
            object.__setattr__(self, "animal_model", forced)
            object.__setattr__(self, "aquarium_perspective", AquariumPerspective.TOP_DOWN)

        # Geotaxis requires lateral perspective
        if self.aquarium_perspective == AquariumPerspective.TOP_DOWN:
            # Force disable geotaxis for top-down perspective
            object.__setattr__(self, "geotaxis_enabled", False)

        # Validate zone settings
        if self.geotaxis_enabled and self.geotaxis_mode == GeotaxisMode.ZONES:
            if self.geotaxis_bottom_zones > self.geotaxis_num_zones:
                raise ValueError(
                    f"geotaxis_bottom_zones ({self.geotaxis_bottom_zones}) cannot exceed "
                    f"geotaxis_num_zones ({self.geotaxis_num_zones})"
                )

        return self


# =============================================================================
# Wizard Step Models
# =============================================================================


class LiveConfigData(BaseModel):
    """Live configuration step data with validation."""

    camera_index: int = Field(ge=0, le=10, description="Camera device index")
    camera_friendly_name: str = Field(
        default="",
        description=(
            "DirectShow friendly name of the chosen camera. Used at recording time to "
            "re-resolve the index if DirectShow ordering shifts (USB replug, etc.). "
            "Empty when pygrabber is unavailable or for legacy projects."
        ),
    )
    use_arduino: bool = Field(default=False, description="Enable Arduino integration")
    arduino_port: str | None = Field(default=None, description="Arduino serial port")
    use_timed_recording: bool = Field(
        default=False, description="Enable automatic recording duration limit"
    )
    recording_duration_s: float = Field(
        default=0, ge=0, le=7200, description="Recording duration in seconds (max 2 hours)"
    )
    use_countdown: bool = Field(default=False, description="Enable countdown before recording")
    countdown_duration_s: int = Field(
        default=0, ge=0, le=60, description="Countdown duration in seconds"
    )
    external_trigger_mode: bool = Field(
        default=False, description="Wait for external trigger signal from Arduino"
    )
    preserve_real_aquarium_shape: bool = Field(
        default=False,
        description=(
            "Keep the segmentation mask polygon (N vertices) instead of collapsing "
            "to a 4-corner bounding box during live aquarium auto-detection."
        ),
    )

    @field_validator("external_trigger_mode")
    @classmethod
    def validate_external_trigger(cls, v, info):
        """External trigger requires Arduino to be enabled."""
        if v and not info.data.get("use_arduino"):
            raise ValueError(_("External trigger mode requires Arduino to be enabled"))
        return v

    @field_validator("arduino_port")
    @classmethod
    def validate_arduino_port(cls, v, info):
        """Arduino port is required when Arduino is enabled."""
        if info.data.get("use_arduino") and not v:
            raise ValueError("The Arduino port is required when Arduino is enabled")
        return v

    @field_validator("countdown_duration_s")
    @classmethod
    def validate_countdown(cls, v, info):
        """Countdown duration must be >= 1 when countdown is enabled."""
        if info.data.get("use_countdown") and v < 1:
            raise ValueError(
                "The countdown duration must be >= 1 second when the countdown is enabled"
            )
        return v

    @field_validator("recording_duration_s")
    @classmethod
    def validate_recording_duration(cls, v, info):
        """Validate that recording duration is > 0 when timed recording is enabled."""
        if info.data.get("use_timed_recording") and v <= 0:
            raise ValueError("The recording duration must be > 0 when timed recording is enabled")
        return v


#: Highest number of trials per subject per day the wizard offers (TASK-089); the
#: one bound lives in ``trial_policy``.
MAX_TRIALS_PER_DAY = trial_policy.MAX_TRIALS_PER_DAY


class ExperimentalDesignData(BaseModel):
    """Experimental design step data with validation."""

    experiment_days: int = Field(ge=1, le=365, description="Number of experiment days")
    num_groups: int = Field(ge=1, le=6, description="Number of experimental groups")
    subjects_per_group: int = Field(ge=1, le=20, description="Number of subjects per group")
    group_names: list[str] = Field(
        min_length=1, max_length=6, description="Names of experimental groups"
    )
    #: Trials per subject per day (TASK-089). ``1`` = no trials, the default: the
    #: project is created exactly as before. Above one, each subject is recorded that
    #: many times a day, each session in its own ``Tentativa_N`` folder. Persisted as
    #: ``project_data["trials_per_day"]`` through ``trial_policy.set_trials_per_day``.
    trials_per_day: int = Field(
        default=1, ge=1, le=MAX_TRIALS_PER_DAY, description="Trials per subject per day"
    )

    @field_validator("group_names")
    @classmethod
    def validate_unique_names(cls, v, info):
        """Group names must be unique and match num_groups."""
        num_groups = info.data.get("num_groups")

        # Check length matches
        if num_groups and len(v) != num_groups:
            raise ValueError(
                _("Expected {expected} group names, but got {actual}").format(
                    expected=num_groups, actual=len(v)
                )
            )

        # Check uniqueness
        if len(v) != len(set(v)):
            raise ValueError("Group names must be unique")

        # Check for empty names
        if any(not name.strip() for name in v):
            raise ValueError("Group names cannot be empty")

        return v


class AquariumConfig(BaseModel):
    """Configuration for an aquarium in multi-aquarium mode.

    Stores experimental metadata associated with each individual aquarium
    within a video containing multiple aquariums.
    """

    aquarium_id: int = Field(ge=0, le=1, description="Aquarium ID (0 or 1)")
    group: str = Field(min_length=1, description="Experimental group (e.g. Control, Treatment)")
    subject_id: str = Field(default="", description="Unique subject identifier")
    day: int = Field(default=1, ge=1, description="Experiment day")

    @field_validator("group")
    @classmethod
    def validate_group_not_empty(cls, v: str) -> str:
        """Group must not be empty or contain only spaces."""
        if not v.strip():
            raise ValueError("The group name cannot be empty")
        return v.strip()


class MultiAquariumData(BaseModel):
    """Configuration data for videos with 2 aquariums.

    Controls whether multi-aquarium mode is enabled and stores
    metadata extraction configurations via regex.
    """

    enabled: bool = Field(default=False, description="Whether multi-aquarium mode is enabled")
    aquarium_configs: list[AquariumConfig] = Field(
        default_factory=list,
        max_length=2,
        description="Aquarium configurations (maximum 2)",
    )
    regex_pattern: str = Field(
        default="",
        description="Regex pattern for extracting metadata from the file name",
    )
    regex_group_field: str = Field(
        default="group",
        description="Capture group name for the experimental group",
    )
    regex_subject_field: str = Field(
        default="subject",
        description="Capture group name for the subject identifier",
    )
    regex_day_field: str = Field(
        default="day",
        description="Capture group name for the experiment day",
    )
    regex_trial_field: str = Field(
        default="trial",
        description="Capture group name for the trial (optional fourth dimension)",
    )

    @staticmethod
    def build_combined_regex_pattern(
        group_pattern: str | None = None,
        day_pattern: str | None = None,
        subject_pattern: str | None = None,
        *,
        trial_pattern: str | None = None,
    ) -> str:
        """Build a combined regex pattern from individual patterns.

        Combines separate group, day, subject and (optionally) trial patterns into a single
        pattern with named capture groups that can be used with ``re.finditer``
        to extract multiple subjects from filenames like ``G1_D1_S1--G1_D1_S2``.
        The pattern matches ONE block; ``finditer`` finds every block, whatever
        separates them, so there is no separator to configure.

        Supports two pattern styles:

        **Atomic** (short, prefix-only):
            ``G(\\d+)`` — captures only the field of interest.
            These are joined with ``_`` to form a combined pattern like
            ``G(?P<group>\\d+)_D(?P<day>\\d+)_S(?P<subject>\\d+)``.

        **Full-context** (each pattern contains separators / other fields):
            ``(G\\d+)_D\\d+_C\\d+`` — already matches the whole block.
            Joining these with ``_`` would produce an invalid pattern, so no
            combined pattern is built: the result is ``""``, and the caller
            falls back to running each pattern on its own with ``finditer``
            (``_process_path_with_individual_patterns``), which handles
            multi-subject filenames.

        Args:
            group_pattern: Pattern for capturing group ID
            day_pattern: Pattern for capturing day
            subject_pattern: Pattern for capturing subject
            trial_pattern: Pattern for capturing the trial (TASK-089), joined last under
                the named group ``trial``. ``None`` (the default) changes nothing: the
                result is byte-identical to what this method returned before trials
                existed.

        Returns:
            Combined regex with named groups; ``""`` if nothing is provided or
            if any pattern is full-context.

        Examples:
            Atomic patterns::

                >>> MultiAquariumData.build_combined_regex_pattern(
                ...     group_pattern=r"G(\\d+)",
                ...     day_pattern=r"D(\\d+)",
                ...     subject_pattern=r"S(\\d+)",
                ... )
                'G(?P<group>\\d+)_D(?P<day>\\d+)_S(?P<subject>\\d+)'

            Full-context patterns::

                >>> MultiAquariumData.build_combined_regex_pattern(
                ...     group_pattern=r"(G\\d+)_D\\d+_C\\d+",
                ...     day_pattern=r"G\\d+_D(\\d+)_C\\d+",
                ...     subject_pattern=r"G\\d+_D\\d+_(C\\d+)",
                ... )
                ''
        """
        if not any([group_pattern, day_pattern, subject_pattern, trial_pattern]):
            return ""

        def convert_to_named_group(pattern: str | None, group_name: str) -> str | None:
            """Convert a pattern with capture group to a named group."""
            if not pattern:
                return None

            pattern = pattern.strip()
            if not pattern:
                return None

            # Check if pattern has a capture group - look for (...) that isn't (?:...)
            # or already named (?P<...>)
            has_capture = re.search(r"\((?!\?[:=!<])", pattern)

            if has_capture:
                # Replace first non-named capture group with named group
                # Pattern: G(\d+) -> G(?P<group>\d+)
                def replace_first_group(m: re.Match) -> str:
                    return f"(?P<{group_name}>"

                # Only replace the first occurrence
                result, _count = re.subn(r"\((?!\?[:=!<])", replace_first_group, pattern, count=1)
                return result
            else:
                # No capture group - wrap the whole pattern
                # Pattern: G\d+ -> (?P<group>G\d+)
                return f"(?P<{group_name}>{pattern})"

        def _is_full_context(pattern: str | None) -> bool:
            """Return True if *pattern* contains separators (_, --, etc.).

            Full-context patterns embed the structure of the whole block,
            e.g. ``(G\\d+)_D\\d+_C\\d+``, meaning they already match the
            entire ``group_day_subject`` block on their own.
            """
            if not pattern:
                return False
            # Strip out regex character classes [...] to avoid false positives
            cleaned = re.sub(r"\[.*?\]", "", pattern)
            return bool(re.search(r"[_\-]{2}|(?<![\\])_", cleaned))

        full_context = any(
            _is_full_context(p)
            for p in [group_pattern, day_pattern, subject_pattern, trial_pattern]
        )

        if full_context:
            # Full-context patterns already contain separators and match the
            # entire block structure (e.g. ``(G\d+)_D\d+_C\d+``).
            # Joining them with ``_`` would produce an invalid mega-pattern.
            #
            # Return empty string so the caller falls through to the
            # individual-pattern fallback (``_process_path_with_individual_patterns``)
            # which uses ``finditer`` on each pattern independently and
            # correctly handles multi-subject filenames.
            log.debug(
                "multi_aquarium.build_combined_pattern",
                mode="full_context_skipped",
                group_pattern=group_pattern,
                day_pattern=day_pattern,
                subject_pattern=subject_pattern,
                trial_pattern=trial_pattern,
                result="(skipped — patterns are full-context)",
            )
            return ""

        # Atomic strategy: join converted parts with underscore
        group_named = convert_to_named_group(group_pattern, "group")
        day_named = convert_to_named_group(day_pattern, "day")
        subject_named = convert_to_named_group(subject_pattern, "subject")
        trial_named = convert_to_named_group(trial_pattern, "trial")

        parts = []
        if group_named:
            parts.append(group_named)
        if day_named:
            parts.append(day_named)
        if subject_named:
            parts.append(subject_named)
        if trial_named:
            parts.append(trial_named)

        if not parts:
            return ""

        # Join parts with underscore (common separator within a block)
        # This creates a pattern like: G(?P<group>\d+)_D(?P<day>\d+)_S(?P<subject>\d+)
        combined = "_".join(parts)

        log.debug(
            "multi_aquarium.build_combined_pattern",
            mode="atomic",
            group_pattern=group_pattern,
            day_pattern=day_pattern,
            subject_pattern=subject_pattern,
            trial_pattern=trial_pattern,
            result=combined,
        )

        return combined

    @field_validator("aquarium_configs")
    @classmethod
    def validate_configs_count(cls, v: list[AquariumConfig]) -> list[AquariumConfig]:
        """Validate that there are at most 2 configurations."""
        if len(v) > 2:
            raise ValueError("A maximum of 2 aquariums is supported")
        return v

    @field_validator("regex_pattern")
    @classmethod
    def validate_regex_pattern(cls, v: str) -> str:
        """Validate that the regex pattern is valid."""
        if v:
            try:
                re.compile(v)
            except re.error as e:
                raise ValueError(f"Invalid regex pattern: {e}") from e
        return v

    @model_validator(mode="after")
    def validate_configs_when_enabled(self) -> "MultiAquariumData":
        """When enabled, must have exactly 2 configurations."""
        if self.enabled and len(self.aquarium_configs) != 2:
            raise ValueError("Multi-aquarium mode requires exactly 2 aquarium configurations")
        return self

    def extract_metadata(self, filename: str) -> list[dict[str, str]]:
        """Extract metadata from filename using the regex pattern.

        Supports multiple matches (e.g., "G1_S1--G2_S2.mp4").

        Args:
            filename: Video filename.

        Returns:
            List of dictionaries with extracted fields (group, subject, day, and
            ``trial`` only when its named group took part in the match).
            One dictionary per match found.
        """
        results: list[dict[str, str]] = []

        if not self.regex_pattern:
            return results

        try:
            # Use re.IGNORECASE to match regardless of filename casing
            for match in re.finditer(self.regex_pattern, filename, re.IGNORECASE):
                groups = match.groupdict()

                meta = {
                    "group": groups.get(self.regex_group_field) or "",
                    "subject": groups.get(self.regex_subject_field) or "",
                    "day": groups.get(self.regex_day_field) or "",
                }
                trial = groups.get(self.regex_trial_field)
                if trial is not None:
                    meta["trial"] = trial
                results.append(meta)

        except re.error as e:
            log.warning(
                "extract_metadata.regex_error",
                pattern=self.regex_pattern,
                filename=filename,
                error=str(e),
            )

        return results


class CalibrationData(BaseModel):
    """Calibration step data with validation."""

    num_aquariums: int = Field(ge=1, le=100, description="Number of aquariums/arenas")
    animals_per_aquarium: int = Field(ge=1, le=100, description="Number of animals per aquarium")
    # ``ge=0``, não ``gt=0``: zero significa "sem calibração" (análise em
    # pixels) em ``ProjectLifecycleManager``, que é quem de fato cria o
    # projeto. Exigir > 0 aqui divergia do domínio e tornava impossível
    # exprimir um projeto não calibrado. O teto de 500 cm também vem de lá.
    aquarium_width_cm: float = Field(
        ge=0, le=500, description="Aquarium width in cm (0 = no calibration)"
    )
    aquarium_height_cm: float = Field(
        ge=0, le=500, description="Aquarium height in cm (0 = no calibration)"
    )
    analysis_interval_frames: int = Field(
        default=10, ge=1, le=30, description="Detection interval in frames"
    )
    display_interval_frames: int = Field(
        default=10, ge=1, le=30, description="Overlay update interval in frames"
    )
    roi_inclusion_rule: Literal[
        "bbox_intersects",
        "centroid_in",
        "centroid_in_on_buffered_roi",
        "seg_overlap",
    ] = Field(default="bbox_intersects", description="Rule for determining ROI inclusion")
    multi_aquarium: MultiAquariumData = Field(
        default_factory=MultiAquariumData,
        description="Multi-aquarium mode settings (2 aquariums per video)",
    )
    behavioral_analysis: BehavioralAnalysisData = Field(
        default_factory=BehavioralAnalysisData,
        description="Behavioral analysis settings (thigmotaxis, geotaxis)",
    )


class ModelSelectionData(BaseModel):
    """Model selection step data with validation."""

    detector_name: str = Field(min_length=1, description="Name of the detector to use")
    confidence_threshold: float | None = Field(
        default=None, ge=0.0, le=1.0, description="Detection confidence threshold"
    )
    nms_threshold: float | None = Field(
        default=None, ge=0.0, le=1.0, description="Non-maximum suppression threshold"
    )
    track_threshold: float | None = Field(
        default=None, ge=0.0, le=1.0, description="Tracking confidence threshold"
    )
    match_threshold: float | None = Field(
        default=None, ge=0.0, le=1.0, description="Track matching threshold"
    )

    @field_validator("detector_name")
    @classmethod
    def validate_detector_name(cls, v: str) -> str:
        """Validate detector name against available plugins."""
        try:
            from zebtrack.plugins import DETECTOR_PLUGINS

            available_detectors = list(DETECTOR_PLUGINS.keys())

            if v not in available_detectors:
                raise ValueError(
                    f"Detector '{v}' not found.\n"
                    f"Available detectors: {', '.join(sorted(available_detectors))}"
                )
        except ImportError:
            # If plugins module not available, skip validation (e.g., during testing)
            pass

        return v


class FileSelectionData(BaseModel):
    """File selection step data with validation."""

    video_files: list[str] = Field(min_length=1, description="List of video file paths")

    @field_validator("video_files")
    @classmethod
    def validate_video_files(cls, v):
        """Validate video file paths: existence, format, and readability.

        Task 2.4: Added path traversal security checks.
        """
        VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".flv", ".wmv", ".webm", ".m4v"}

        # Task 2.4: Blocked sensitive system directories (Linux/Mac/Windows)
        FORBIDDEN_DIRS = {
            "/etc",
            "/sys",
            "/proc",
            "/dev",
            "/root",
            "/boot",
            "C:\\Windows",
            "C:\\Windows\\System32",
            "C:\\Program Files",
            "C:\\ProgramData",
        }

        # Check for empty strings
        if any(not vf.strip() for vf in v):
            raise ValueError("Video paths cannot be empty")

        missing_files = []
        invalid_formats = []
        not_files = []
        forbidden_paths = []

        for video_path in v:
            path = Path(video_path)

            # Task 2.4: Resolve path to absolute and follow symlinks
            # This prevents bypasses using .. or symlinks
            try:
                resolved_path = path.resolve(strict=False)
            except (OSError, RuntimeError) as e:
                # Path resolution failed (e.g., circular symlink, invalid path)
                forbidden_paths.append(f"{video_path} (path resolution failed: {e})")
                continue

            # Task 2.4: Check if resolved path is in forbidden system directories
            resolved_str = str(resolved_path)
            if any(resolved_str.startswith(forbidden_dir) for forbidden_dir in FORBIDDEN_DIRS):
                forbidden_paths.append(f"{video_path} → {resolved_str} (sistema)")
                continue

            # Use resolved path for all subsequent checks
            path = resolved_path

            # Check if file exists
            if not path.exists():
                missing_files.append(str(path))
                continue

            # Check if it's a file (not directory or special file)
            if not path.is_file():
                not_files.append(str(path))
                continue

            # Check file extension
            if path.suffix.lower() not in VIDEO_EXTENSIONS:
                invalid_formats.append(f"{path.name} ({path.suffix})")

        # Build comprehensive error message
        errors = []

        # Task 2.4: Report forbidden paths FIRST (security priority)
        if forbidden_paths:
            errors.append(
                "⚠️ SECURITY: blocked paths (system directories):\n  - "
                + "\n  - ".join(forbidden_paths[:5])
                + (
                    f"\n  ... and {len(forbidden_paths) - 5} more"
                    if len(forbidden_paths) > 5
                    else ""
                )
            )

        if missing_files:
            errors.append(
                "Files not found:\n  - "
                + "\n  - ".join(missing_files[:5])
                + (f"\n  ... and {len(missing_files) - 5} more" if len(missing_files) > 5 else "")
            )

        if not_files:
            errors.append("Paths are not files:\n  - " + "\n  - ".join(not_files[:5]))

        if invalid_formats:
            errors.append(
                "Invalid video formats:\n  - "
                + "\n  - ".join(invalid_formats[:5])
                + f"\n\nAccepted formats: {', '.join(sorted(VIDEO_EXTENSIONS))}"
            )

        if errors:
            raise ValueError("\n\n".join(errors))

        return v


# Type aliases for convenience
LiveConfig = LiveConfigData
ExperimentalDesign = ExperimentalDesignData
Calibration = CalibrationData
ModelSelection = ModelSelectionData
FileSelection = FileSelectionData
BehavioralAnalysis = BehavioralAnalysisData
