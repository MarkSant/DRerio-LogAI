"""Multi-aquarium coordinator for zone, arena, and detection management.

Phase 4: Extracted from ProcessingCoordinator.
Handles aquarium detection, zone/arena polygon management, processing mode
configuration, and multi-aquarium assignment workflows.

Estimated size: ~750 lines (target <800).
"""

from __future__ import annotations

import copy
import os
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import structlog

from zebtrack.coordinators.base_coordinator import BaseCoordinator
from zebtrack.core.services.aquarium_folder_ownership import (
    entry_stems,
    foreign_results,
    own_video_output,
    unambiguous_video_output,
    videos_in_folder,
)
from zebtrack.core.services.single_subject_policy import (
    count_means_single,
    resolve_project_single_subject,
)
from zebtrack.core.video.processing_mode import ProcessingMode, ProcessingReport
from zebtrack.i18n import _
from zebtrack.ui import payloads as payloads
from zebtrack.ui.event_bus_v2 import UIEvents

if TYPE_CHECKING:
    from threading import Event

    from zebtrack.coordinators.ui_state_coordinator import UIStateController
    from zebtrack.core.project.project_manager import ProjectManager
    from zebtrack.core.services.detector_service import DetectorService
    from zebtrack.core.services.weight_manager import WeightManager
    from zebtrack.core.state_manager import StateManager
    from zebtrack.core.ui_scheduler import UIScheduler
    from zebtrack.core.video.video_classification_service import VideoClassificationService
    from zebtrack.settings import Settings
    from zebtrack.ui.event_bus_v2 import EventBusV2

log = structlog.get_logger()

# What an aquarium assignment writes, and under which names: on the zone's aquarium, on the
# entry's per-aquarium outputs, and on the entry's video-level metadata.
_ZONE_ASSIGNMENT_FIELDS = ("group", "subject_id", "day")
_OUTPUT_ASSIGNMENT_FIELDS = ("group", "subject_id", "day")
_METADATA_ASSIGNMENT_FIELDS = ("group", "subject", "day")


def _payload_get(payload: payloads.EventPayload | dict[str, Any], key: str, default=None):
    if isinstance(payload, dict):
        return payload.get(key, default)
    return getattr(payload, key, default)


#: Colours of the Barnes assistant's ROIs (RGB): every ROI gets one, so the
#: positional ``roi_colors`` list stays aligned with ``roi_polygons``.
_BARNES_QUADRANT_COLOR = (255, 200, 0)
_BARNES_TARGET_COLOR = (255, 0, 0)
_BARNES_DECOY_COLOR = (0, 200, 0)
#: Colour a kept user ROI without one gets (the analysis' own fallback).
_DEFAULT_USER_ROI_COLOR = (255, 0, 0)
#: ``project_data`` keys a Barnes write may change (rolled back on failure).
_BARNES_SNAPSHOT_KEYS = ("zones_by_video", "detection_zones", "behavioral_config")


class _BarnesWriteRefusedError(RuntimeError):
    """A zone writer refused one of the Barnes polygons (the apply is rolled back)."""


#: ``detection_zones`` defaults, used when the injected settings lack a usable value.
_DEFAULT_MIN_AQUARIUM_AREA_RATIO = 0.10
_DEFAULT_MAX_AQUARIUM_AREA_RATIO = 0.98


def _aquarium_area_bounds(settings_obj: Any) -> tuple[float, float]:
    """``(min, max)`` area ratio of one aquarium, from ``settings.detection_zones``.

    A missing section or a non-numeric value falls back to the field's default,
    so a partial settings object (tests, an old snapshot) still detects.
    """
    zones = getattr(settings_obj, "detection_zones", None)

    def _ratio(value: Any, default: float) -> float:
        if isinstance(value, bool) or not isinstance(value, int | float):
            return default
        return float(value)

    return (
        _ratio(getattr(zones, "min_aquarium_area_ratio", None), _DEFAULT_MIN_AQUARIUM_AREA_RATIO),
        _ratio(getattr(zones, "max_aquarium_area_ratio", None), _DEFAULT_MAX_AQUARIUM_AREA_RATIO),
    )


class MultiAquariumCoordinator(BaseCoordinator):
    """Coordinator for multi-aquarium detection, zones, and processing modes.

    Responsibilities:
        - Multi-aquarium state reset
        - Processing mode management (single/multi-track toggling)
        - Aquarium detection (single and multi)
        - Aquarium assignment completion workflow
        - Folder relocation for named aquariums
        - Arena polygon management (set, save, add ROI)
        - Processing intervals and single-animal mode configuration

    Phase 4: All methods moved from ProcessingCoordinator without logic changes.
    """

    def __init__(
        self,
        state_manager: StateManager,
        project_manager: ProjectManager,
        detector_service: DetectorService,
        settings_obj: Settings,
        ui_coordinator: UIScheduler,
        ui_state_controller: UIStateController,
        cancel_event: Event,
        video_classification_service: VideoClassificationService,
        weight_manager: WeightManager | None = None,
        event_bus: EventBusV2 | None = None,
        view: Any = None,
        root: Any = None,
        detector: Any = None,
    ) -> None:
        super().__init__(state_manager, event_bus)
        self.project_manager = project_manager
        self.detector_service = detector_service
        self.settings = settings_obj
        self.ui_coordinator = ui_coordinator
        self.ui_state_controller = ui_state_controller
        self.cancel_event = cancel_event
        self.video_classification_service = video_classification_service
        self.weight_manager = weight_manager
        self.view = view
        self.root = root
        self.detector = detector

        # Internal state
        self._active_processing_mode = ProcessingMode.MULTI_TRACK
        self._is_detecting_aquarium: bool = False
        self._auto_assign_aquariums: bool = False
        self._last_assignment_configs: list[dict] | None = None
        self._assigned_videos: set[str] = set()

        # The Barnes arena assistant's writes. Subscribed here, not in
        # VideoProcessingCoordinator.register_event_handlers, because this
        # coordinator owns the arena/ROI writers the contract names (#633).
        if event_bus is not None:
            event_bus.subscribe(UIEvents.ZONE_BARNES_LAYOUT_APPLY, self._on_barnes_layout_apply)

        log.info("multi_aquarium_coordinator.initialized")

    # ========================================================================
    # Multi-Aquarium State
    # ========================================================================

    def reset_multi_aquarium_state(self) -> None:
        """Reset batch assignment state when project changes."""
        self._auto_assign_aquariums = False
        self._last_assignment_configs = None
        self._assigned_videos.clear()
        log.info("processing_coordinator.multi_aquarium_state.reset")

    # ========================================================================
    # Processing Mode Management
    # ========================================================================

    def _on_processing_mode_changed(self, payload: payloads.EventPayload) -> None:
        """Handle ZONE_PROCESSING_MODE_CHANGED event."""
        sequential = bool(_payload_get(payload, "sequential", False))
        video_path = _payload_get(payload, "video_path")
        if video_path:
            self._apply_processing_mode_to_video(video_path, sequential=sequential)
        else:
            self._apply_processing_mode_to_all_videos(sequential=sequential)

    def _apply_processing_mode_to_video(self, video_path: Path | str, *, sequential: bool) -> None:
        """Apply sequential/parallel mode to a specific video's multi-aquarium data."""
        from zebtrack.core.project.zone_manager import ZoneManager

        multi_data = self.project_manager.get_multi_aquarium_zone_data(video_path)
        if multi_data:
            multi_data.sequential_processing = sequential
            serialized = ZoneManager.multi_aquarium_zone_data_to_dict(multi_data)
            entry = self.project_manager.find_video_entry(path=video_path)
            if entry:
                entry["multi_aquarium_zone_data"] = serialized
                if self.project_manager.project_path:
                    self.project_manager.save_project()
            log.info(
                "processing_coordinator.mode_applied",
                video=os.path.basename(video_path),
                sequential=sequential,
            )

    def _apply_processing_mode_to_all_videos(self, *, sequential: bool) -> None:
        """Apply sequential/parallel mode to all videos in the project."""
        all_videos = self.project_manager.get_all_videos() or []
        for video_info in all_videos:
            path = video_info.get("path", "")
            if path:
                self._apply_processing_mode_to_video(path, sequential=sequential)

    # ========================================================================
    # Aquarium Detection
    # ========================================================================

    def run_aquarium_detection(
        self,
        video_path: Path | str,
        *,
        count: int | None = None,
        method: str = "auto",
        multi_aquarium: bool = False,
        stabilization_frames: int = 10,
    ) -> dict | None:
        """Run aquarium detection on a video.

        Args:
            video_path: Path to the video file.
            count: Expected number of aquariums (None for single).
            method: Detection method ('auto', 'contour', 'corners', 'model').
            multi_aquarium: Whether to detect multiple aquariums.
            stabilization_frames: Number of initial frames to analyze for stability.

        Returns:
            Detection results dict, or None on failure.
        """
        if self._is_detecting_aquarium:
            log.warning("processing_coordinator.aquarium_detection.already_active")
            return None

        self._is_detecting_aquarium = True
        log.info(
            "processing_coordinator.aquarium_detection.start",
            video=os.path.basename(video_path),
            multi=multi_aquarium,
            count=count,
            requested_method=method,
        )

        try:
            from zebtrack.core.detection.aquarium_detector import AquariumDetector
            from zebtrack.core.detection.class_aliases import ClassAliases
            from zebtrack.core.services.arena_detection_policy import resolve_arena_detection
            from zebtrack.utils.geometry import resolve_polygon_epsilon_factor

            # Model family + outline shape come from the CANONICAL resolver, the
            # same one ``LiveCalibrationCoordinator.run_live_calibration`` uses.
            #
            # This used to be ``method if method != "auto" else "det"``. Every
            # pre-recorded call site passes the ``"auto"`` default, so the branch
            # pinned this flow to detection boxes: the "Aquarium AI: seg/det"
            # combobox wrote a value nothing read, a project carrying
            # ``model_selection.aquarium_method: "seg"`` still ran "det", and the
            # arena came back a rectangle on tanks that are not rectangles.
            model_path = None

            # Resolve perspective for weight selection — SAME precedence as
            # ``LiveCalibrationCoordinator.run_live_calibration``: canonical
            # ``behavioral_config`` first, then the legacy nested
            # ``calibration.behavioral_analysis``, then global settings.
            #
            # This used to read ONLY the legacy nested key, which the wizard
            # never writes (``ProjectWorkflowService._persist_project_data``
            # stores ``behavioral_config``). The effect was that for EVERY
            # wizard-created project the perspective resolved to None here, so
            # pre-recorded auto-detection silently used a generic aquarium
            # weight instead of the perspective-specific one.
            perspective: str | None = None
            project_data = (self.project_manager.project_data if self.project_manager else {}) or {}
            policy = resolve_arena_detection(project_data, self.settings, requested_method=method)
            detection_method = policy.method
            bc_data = project_data.get("behavioral_config") or {}
            perspective = bc_data.get("aquarium_perspective") or None
            if perspective is None:
                cal_data = project_data.get("calibration") or {}
                ba_data = cal_data.get("behavioral_analysis") or {}
                perspective = ba_data.get("aquarium_perspective") or None
            if perspective is None:
                perspective = (
                    getattr(
                        getattr(self.settings, "behavioral_analysis", None),
                        "aquarium_perspective",
                        None,
                    )
                    or None
                )

            # The perspective picks the WEIGHT, so it belongs in the log next to
            # the method. Without this line a lateral weight running on a
            # top-down video was invisible: the only symptom was a bad mask, and
            # nothing said which perspective produced it or where it came from.
            log.info(
                "processing_coordinator.aquarium_detection.perspective_resolved",
                perspective=perspective,
                from_project=bool(bc_data.get("aquarium_perspective")),
            )

            if self.weight_manager:
                model_path = self.weight_manager.get_weight_path_by_method(
                    method=detection_method,
                    task="aquarium",
                    perspective=perspective,
                )
            if not model_path:
                log.error(
                    "processing_coordinator.aquarium_detection.no_model",
                    method=detection_method,
                )
                return None

            detector = AquariumDetector(
                model_path=model_path,
                mode=detection_method,
                class_aliases=ClassAliases.from_settings(self.settings),
            )

            if multi_aquarium:
                # The arena policy applies to TWO aquariums exactly as it does to
                # one. Until these three arguments were forwarded, a two-aquarium
                # project ran at the detector's hardcoded 0.05 and could never
                # preserve a real outline, however it was configured. The area
                # bounds come from ``detection_zones`` for the same reason: the
                # detector used to ignore ``max_area_ratio`` and nothing read
                # ``max_aquarium_area_ratio`` (#726, A7-01).
                min_area_ratio, max_area_ratio = _aquarium_area_bounds(self.settings)
                polygons = detector.detect_multiple_aquariums(
                    video_path=video_path,
                    expected_count=count or 2,
                    stabilization_frames=stabilization_frames,
                    min_area_ratio=min_area_ratio,
                    max_area_ratio=max_area_ratio,
                    confidence_threshold=getattr(
                        getattr(self.settings, "yolo_model", None),
                        "confidence_threshold",
                        None,
                    ),
                    preserve_real_shape=policy.preserve_real_shape,
                    polygon_epsilon_factor=resolve_polygon_epsilon_factor(self.settings),
                )
                if polygons:
                    source_dims = detector.get_last_source_dimensions()
                    source_w = source_dims[0] if source_dims else None
                    source_h = source_dims[1] if source_dims else None
                    log.info(
                        "processing_coordinator.aquarium_detection.multi_success",
                        count=len(polygons),
                        source_dimensions=(source_w, source_h),
                    )

                    # Convert numpy arrays to lists for serialization
                    polygon_lists = [p.tolist() if hasattr(p, "tolist") else p for p in polygons]

                    self._publish_event(
                        UIEvents.ZONE_MULTI_AUTO_DETECT_SUCCESS,
                        payloads.ZoneMultiAutoDetectSuccessPayload(
                            video_path=str(video_path),
                            polygons=polygon_lists,
                            count=len(polygon_lists),
                            method=method,
                            source_video_width=source_w,
                            source_video_height=source_h,
                        ),
                    )

                    # Retrieve pre-existing metadata from project entry
                    entry_metadata = None
                    entry = self.project_manager.find_video_entry(path=str(video_path))
                    if entry:
                        entry_metadata = entry.get("metadata")

                    # Retrieve custom regex config from calibration so the
                    # assignment dialog can auto-fill group/subject/day fields.
                    multi_aquarium_config = None
                    try:
                        from zebtrack.ui.wizard.models import MultiAquariumData

                        project_data = self.project_manager.project_data or {}
                        calibration = project_data.get("calibration") or {}
                        multi_aq_dict = calibration.get("multi_aquarium")
                        if isinstance(multi_aq_dict, dict) and multi_aq_dict.get("regex_pattern"):
                            multi_aquarium_config = MultiAquariumData.model_validate(multi_aq_dict)

                        # Fallback: many projects store custom regex only in
                        # _wizard_metadata.custom_regex_patterns.
                        if not multi_aquarium_config:
                            wizard_metadata = project_data.get("_wizard_metadata") or {}
                            custom_patterns = wizard_metadata.get("custom_regex_patterns")
                            if isinstance(custom_patterns, dict):
                                combined_pattern = MultiAquariumData.build_combined_regex_pattern(
                                    group_pattern=custom_patterns.get("group_pattern"),
                                    day_pattern=custom_patterns.get("day_pattern"),
                                    subject_pattern=custom_patterns.get("subject_pattern"),
                                )
                                if combined_pattern:
                                    # enabled=False: the dialog reads only the regex;
                                    # enabled with no aquarium configs fails validation
                                    # and dropped the prefill (F2-P-003).
                                    multi_aquarium_config = MultiAquariumData(
                                        enabled=False,
                                        regex_pattern=combined_pattern,
                                        regex_group_field="group",
                                        regex_subject_field="subject",
                                        regex_day_field="day",
                                        aquarium_configs=[],
                                    )
                    except ValueError as exc:  # pydantic.ValidationError is a ValueError
                        # The dialog still opens, without the regex prefill; say why.
                        log.warning("multi_aquarium.assignment.config_invalid", error=str(exc))
                        multi_aquarium_config = None

                    # Trigger assignment dialog
                    self._publish_event(
                        UIEvents.ZONE_SHOW_AQUARIUM_ASSIGNMENT_DIALOG,
                        payloads.ZoneShowAquariumAssignmentDialogPayload(
                            video_path=str(video_path),
                            polygons=polygon_lists,
                            count=len(polygon_lists),
                            entry_metadata=entry_metadata,
                            multi_aquarium_config=multi_aquarium_config,
                            available_groups=tuple(
                                self.project_manager.get_available_groups() or ()
                            ),
                        ),
                    )
                    return {
                        "polygons": polygon_lists,
                        "count": len(polygon_lists),
                        "source_video_width": source_w,
                        "source_video_height": source_h,
                    }
                else:
                    log.warning("processing_coordinator.aquarium_detection.multi_failed")
                    # Only an unsubscribed event used to go out here, so the
                    # Auto-detect button looked dead whenever it failed (A1-02).
                    self._warn_multi_detection_failed()
                return None
            else:
                # Single aquarium detection.
                #
                # ``confidence_threshold`` is forwarded on purpose: without it
                # the detector fell back to its hardcoded 0.05 and ignored
                # ``settings.yolo_model.confidence_threshold``, which the live
                # path has always honoured. Same tank, same weights, different
                # threshold depending on which flow opened the video.
                results = detector.detect_aquariums(
                    video_path=video_path,
                    stabilization_frames=stabilization_frames,
                    confidence_threshold=getattr(
                        getattr(self.settings, "yolo_model", None),
                        "confidence_threshold",
                        None,
                    ),
                    preserve_real_shape=policy.preserve_real_shape,
                    polygon_epsilon_factor=resolve_polygon_epsilon_factor(self.settings),
                )
                if results:
                    polygon = results[0]
                    polygon_list: list[tuple[float, float]] = (
                        polygon.tolist() if hasattr(polygon, "tolist") else list(polygon)
                    )
                    provenance = detector.get_last_detection_provenance()
                    log.info(
                        "processing_coordinator.aquarium_detection.single_success",
                        points=len(polygon_list),
                        provenance=provenance,
                    )
                    self._warn_about_arena_provenance(provenance, policy)
                    # Set arena polygon directly (no SUCCESS event exists for single detect)
                    self.set_main_arena_polygon(polygon_list)
                    # Sem evento de SUCCESS dedicado p/ single detect, a arena fica
                    # salva mas o canvas nunca redesenha (a aba mostra só o frame),
                    # e o usuário acha que "travou". save_zone_data NÃO mexe no
                    # state_manager, então o observador on_project_state_changed
                    # (que normalmente emite UI_REDRAW_ZONES) não dispara aqui.
                    # Espelha o ramo multi e o LiveCalibrationCoordinator: redesenha
                    # overlay + lista lateral a partir do project_manager
                    # (zone_data=None => o renderer re-lê o polígono recém-salvo).
                    self._publish_event(
                        UIEvents.UI_REDRAW_ZONES,
                        payloads.ZonesUpdatedPayload(zone_data=None),
                    )
                    self._publish_event(
                        UIEvents.UI_UPDATE_ZONE_LIST,
                        payloads.ZonesUpdatedPayload(zone_data=None),
                    )
                    return {"polygon": polygon_list}
                else:
                    # Nothing detected. This branch was entirely silent: the arena
                    # stayed empty, no dialog appeared, and the user was left
                    # looking at an unchanged canvas wondering whether the button
                    # had worked at all.
                    log.warning("processing_coordinator.aquarium_detection.single_failed")
                    self._publish_event(
                        UIEvents.UI_SHOW_WARNING,
                        payloads.MessagePayload(
                            title=_("Aquarium not detected"),
                            message=_(
                                "The model found no aquarium in the first frames of this "
                                "video. Draw the arena by hand, or try again with a lower "
                                "confidence threshold."
                            ),
                        ),
                    )
                return None

        except Exception as exc:  # except Exception justified: YOLO + cv2 + geometry pipeline
            log.error(
                "processing_coordinator.aquarium_detection.error",
                error=str(exc),
                exc_info=True,
            )
            if multi_aquarium:
                self._warn_multi_detection_failed()
            return None
        finally:
            self._is_detecting_aquarium = False

    def _warn_multi_detection_failed(self) -> None:
        self._publish_event(
            UIEvents.UI_SHOW_WARNING,
            payloads.MessagePayload(
                title=_("Aquariums not detected"),
                message=_(
                    "The model did not find the aquariums in the first frames of this "
                    "video. Draw each arena by hand, or try again with a lower "
                    "confidence threshold."
                ),
            ),
        )

    def _warn_about_arena_provenance(self, provenance: str, policy: Any) -> None:
        """Tell the user when the arena is not what they asked for.

        The arena is ALWAYS kept and drawn — this only adds the caveat. Two cases
        used to be indistinguishable from a clean detection:

        * ``synthetic_default`` — nothing was detected at all and the detector
          fabricated a rectangle covering 80% of the frame. It was reported as
          success, so the researcher had no reason to distrust it.
        * ``bbox`` while the project asked to preserve the real shape — the run
          silently downgraded to a rectangle. This is exactly what produced the
          2026-08-31 report of "it returned the whole screen".
        """
        from zebtrack.core.detection.aquarium_detector import (
            PROVENANCE_BBOX,
            PROVENANCE_SYNTHETIC_DEFAULT,
        )

        if provenance == PROVENANCE_SYNTHETIC_DEFAULT:
            log.warning("processing_coordinator.aquarium_detection.single_fallback_default")
            self._publish_event(
                UIEvents.UI_SHOW_WARNING,
                payloads.MessagePayload(
                    title=_("Aquarium not detected"),
                    message=_(
                        "The model found no aquarium in this video. The arena shown is a "
                        "generic placeholder covering most of the frame, not a detection — "
                        "adjust it by hand or try again with a lower confidence threshold "
                        "before analysing."
                    ),
                ),
            )
            return

        if provenance == PROVENANCE_BBOX and getattr(policy, "preserve_real_shape", False):
            log.warning("processing_coordinator.aquarium_detection.single_shape_degraded")
            self._publish_event(
                UIEvents.UI_SHOW_WARNING,
                payloads.MessagePayload(
                    title=_("Aquarium shape not preserved"),
                    message=_(
                        "Segmentation was requested, but the model returned no usable mask "
                        "for this video. The arena was approximated by a rectangle around "
                        "the detection — check it before analysing if the tank is not "
                        "rectangular."
                    ),
                ),
            )

    # ========================================================================
    # Aquarium Assignment
    # ========================================================================

    def _on_aquarium_assignment_completed(self, payload: payloads.EventPayload) -> None:
        """Handle ZONE_AQUARIUM_ASSIGNMENT_COMPLETED event.

        Processes aquarium group/subject/day assignments and updates project metadata.
        """
        configs = _payload_get(payload, "configs", [])
        video_path = _payload_get(payload, "video_path", "")
        apply_to_all = bool(_payload_get(payload, "apply_to_all", False))

        if not configs:
            log.warning("processing_coordinator.assignment.no_configs")
            return

        log.info(
            "processing_coordinator.assignment.received",
            video=os.path.basename(video_path) if video_path else "all",
            config_count=len(configs),
            apply_to_all=apply_to_all,
        )

        if apply_to_all:
            self._auto_assign_aquariums = True
            self._last_assignment_configs = configs

        # Update project metadata for the target video(s)
        target_videos = []
        if video_path:
            target_videos = [video_path]
        elif apply_to_all:
            all_vids = self.project_manager.get_all_videos() or []
            target_videos = [v.get("path", "") for v in all_vids if v.get("path")]

        for vpath in target_videos:
            if not vpath or vpath in self._assigned_videos:
                continue

            multi_data = self.project_manager.get_multi_aquarium_zone_data(vpath)
            if not multi_data:
                continue

            entry = self.project_manager.find_video_entry(path=vpath)
            before = self._assignment_snapshot(multi_data, entry)
            refused = False

            # Apply assignment configs to aquariums
            for config in configs:
                aq_id = config.get("aquarium_id", 0)
                for aq in multi_data.aquariums:
                    if aq.id == aq_id:
                        aq.group = config.get("group", "")
                        aq.subject_id = config.get("subject_id", "")
                        aq.day = config.get("day", "1")
                        break

            # Persist into multi_aquarium_zones (source of truth read by
            # processing validation) SEMPRE — inclusive quando o vídeo ainda não
            # está registrado como entry (fluxo de vídeo único de teste, sem
            # projeto em disco). É daqui que ``start_single_video_processing`` lê
            # os ``subject_id`` para liberar o início da análise.
            self.project_manager.save_multi_aquarium_zone_data(vpath, multi_data, persist=False)

            # As atualizações abaixo dependem de uma entry registrada (espelho no
            # ``project_data`` + metadados para visibilidade na UI). Sem entry, os
            # sujeitos já foram gravados em ``multi_aquarium_zones`` acima.
            if entry:
                from zebtrack.core.project.zone_manager import ZoneManager

                serialized = ZoneManager.multi_aquarium_zone_data_to_dict(multi_data)
                entry["multi_aquarium_zone_data"] = serialized

                # Propagate assignment metadata to entry["metadata"] for UI visibility
                # Use first aquarium's config as the video-level metadata
                self._apply_first_config_metadata(entry.setdefault("metadata", {}), configs)

                # Update metadata in multi_aquarium_outputs if they exist
                multi_outputs = entry.get("multi_aquarium_outputs")
                if multi_outputs:
                    for config in configs:
                        aq_id_str = str(config.get("aquarium_id", 0))
                        if aq_id_str in multi_outputs:
                            multi_outputs[aq_id_str]["group"] = config.get("group", "")
                            multi_outputs[aq_id_str]["subject_id"] = config.get("subject_id", "")
                            multi_outputs[aq_id_str]["day"] = config.get("day", "1")

                # Relocate folders if needed. An aquarium whose files stayed where they
                # were keeps its previous design: the metadata must never point to a
                # folder the files are not in.
                refused = self._relocate_and_keep_refused(vpath, multi_data, entry, configs, before)

            # A video with a refused aquarium stays offerable: "apply to all" retries it
            # once the user has freed the folder that blocked it.
            if not refused:
                self._assigned_videos.add(vpath)

        # Só grava em disco quando há projeto; o fluxo de vídeo único de teste
        # opera em memória (``project_path is None`` → ``save_project`` lançaria
        # ``ProjectInvalidError``, engolido pelo EventBus → "nada acontece").
        if self.project_manager.project_path:
            self.project_manager.save_project()

        self._publish_event(
            UIEvents.UI_REFRESH_PROJECT_VIEWS, payloads.ProjectViewsRefreshRequestedPayload()
        )
        log.info("processing_coordinator.assignment.completed", videos=len(target_videos))

    def _relocate_multi_aquarium_folders(
        self, video_path: Path | str, entry: dict, configs: list[dict]
    ) -> list[int]:
        """Relocate multi-aquarium output folders from generic to named paths.

        Moves files from 'Sujeito_Indefinido' folders to properly named
        subject/group folders based on assignment configs.

        An aquarium's folder follows its DESIGN, not the video, so the target can
        already hold ANOTHER video's results (INVENTORY B7). That aquarium is then
        refused: nothing moves, nothing is overwritten (``shutil.move`` replaces a
        file of the same name), and the user is told which folder and which files.
        A source folder that holds another video's files gives up only this
        video's own.

        Returns the ``aquarium_id`` of every aquarium whose files stayed where they
        were, because the move was refused or failed: the caller keeps those
        aquariums' previous group, subject and day.
        """
        multi_outputs = entry.get("multi_aquarium_outputs")
        if not multi_outputs:
            return []

        experiment_id = os.path.splitext(os.path.basename(video_path))[0]
        project_path = self.project_manager.project_path
        if not project_path:
            return []

        refusals: list[str] = []
        stayed: list[int] = []
        for config in configs:
            aq_id = config.get("aquarium_id", 0)
            aq_id_str = str(aq_id)
            group = config.get("group", "")
            subject = config.get("subject_id", "")
            day = config.get("day", "1")

            if aq_id_str not in multi_outputs:
                continue

            output_info = multi_outputs[aq_id_str]
            old_results_dir = output_info.get("results_dir", "")
            if not old_results_dir or not os.path.exists(old_results_dir):
                continue

            # Build new path based on assignment
            metadata = {
                "group": group,
                "group_display_name": group,
                "subject": subject,
                "day": day,
            }
            new_results_dir = str(
                self.project_manager.resolve_results_directory(
                    experiment_id=f"{experiment_id}_aq{aq_id + 1}",
                    video_path=str(video_path),
                    metadata=metadata,
                )
            )

            if os.path.normcase(os.path.abspath(old_results_dir)) == os.path.normcase(
                os.path.abspath(new_results_dir)
            ):
                continue

            # Move files
            try:
                to_move, blocked = self._plan_folder_move(
                    video_path,
                    old_results_dir,
                    new_results_dir,
                    entry_stems(entry),
                    aquarium_id=(
                        aq_id
                        if self._sibling_aquarium_shares(multi_outputs, aq_id_str, old_results_dir)
                        else None
                    ),
                )
                if blocked is not None:
                    stayed.append(aq_id)
                    refusals.append(
                        self._relocation_refusal(
                            video_path, aq_id, old_results_dir, new_results_dir, *blocked
                        )
                    )
                    log.warning(
                        "processing_coordinator.folder_relocation_refused",
                        aq_id=aq_id,
                        video=str(video_path),
                        old=old_results_dir,
                        new=new_results_dir,
                        reason=blocked[0],
                        files=blocked[1],
                    )
                    continue

                failure = self._move_files(old_results_dir, new_results_dir, to_move)
                if failure is not None:
                    error, stranded, partial = failure
                    stayed.append(aq_id)
                    self._adopt_stranded(output_info, new_results_dir, stranded)
                    refusals.append(
                        self._relocation_failure(
                            video_path,
                            aq_id,
                            old_results_dir,
                            new_results_dir,
                            error,
                            stranded,
                            partial,
                        )
                    )
                    log.warning(
                        "processing_coordinator.folder_relocation_failed",
                        aq_id=aq_id,
                        error=str(error),
                        stranded=stranded,
                        partial_copy=partial,
                    )
                    continue

                # Update output info paths
                output_info["results_dir"] = new_results_dir
                pf = output_info.get("parquet_files", {})
                for key in list(pf.keys()):
                    old_pf_path = pf[key]
                    if old_pf_path and os.path.basename(old_pf_path):
                        new_pf_path = os.path.join(new_results_dir, os.path.basename(old_pf_path))
                        if os.path.exists(new_pf_path):
                            pf[key] = new_pf_path

                # Clean up old directory if empty
                try:
                    if os.path.exists(old_results_dir) and not os.listdir(old_results_dir):
                        os.rmdir(old_results_dir)
                        parent = os.path.dirname(old_results_dir)
                        if os.path.exists(parent) and not os.listdir(parent):
                            os.rmdir(parent)
                except OSError:
                    log.debug(
                        "coordinator.empty_dir_cleanup.skipped",
                        path=str(old_results_dir),
                        exc_info=True,
                    )

                log.info(
                    "processing_coordinator.folder_relocated",
                    aq_id=aq_id,
                    old=old_results_dir,
                    new=new_results_dir,
                )
            except OSError as e:
                log.warning(
                    "processing_coordinator.folder_relocation_failed",
                    aq_id=aq_id,
                    error=str(e),
                )
                stayed.append(aq_id)
                refusals.append(
                    self._relocation_failure(video_path, aq_id, old_results_dir, new_results_dir, e)
                )

        if refusals:
            self._publish_event(
                UIEvents.UI_SHOW_WARNING,
                payloads.MessagePayload(
                    title=_("Results folder not changed"), message="\n\n".join(refusals)
                ),
            )
        return stayed

    def _plan_folder_move(
        self,
        video_path: Path | str,
        old_dir: Path | str,
        new_dir: Path | str,
        extra_stems: Iterable[str] = (),
        aquarium_id: int | None = None,
    ) -> tuple[list[str], tuple[str, list[str]] | None]:
        """What an aquarium's relocation moves, or why it must not happen.

        Returns ``(names to move, None)``, or ``([], (reason, names))`` with the
        reason ``"foreign"`` (the target holds another video's results),
        ``"ambiguous"`` (a source file could belong to another video that shares the
        folder: the same stem on another day) or ``"same_name"`` (a file there has the
        name of one to move). A source folder that holds another video's results gives
        up only this video's own files; otherwise every file goes, as it always did.
        With ``aquarium_id`` (another aquarium of this video sits in the same source
        folder) only that aquarium's files leave it. Raises ``OSError`` for a folder
        that cannot be read.
        """
        own = own_video_output(video_path, extra_stems=extra_stems)
        source_own = own_video_output(video_path, aquarium_id=aquarium_id, extra_stems=extra_stems)
        registered = self.project_manager.get_all_videos() or []

        foreign = foreign_results(new_dir, video_path, registered, own=own)
        if foreign:
            return [], ("foreign", foreign)

        names = sorted(
            name for name in os.listdir(old_dir) if os.path.isfile(os.path.join(old_dir, name))
        )
        if foreign_results(old_dir, video_path, registered, own=source_own):
            exclusive = unambiguous_video_output(
                video_path,
                videos_in_folder(old_dir, video_path, registered),
                aquarium_id=aquarium_id,
                extra_stems=extra_stems,
            )
            ambiguous = [
                name
                for name in names
                if source_own.fullmatch(name) and not exclusive.fullmatch(name)
            ]
            if ambiguous:
                return [], ("ambiguous", ambiguous)
            names = [name for name in names if exclusive.fullmatch(name)]

        clashes = [name for name in names if os.path.lexists(os.path.join(new_dir, name))]
        if clashes:
            return [], ("same_name", clashes)
        return names, None

    @staticmethod
    def _relocation_refusal(
        video_path: Path | str,
        aq_id: int,
        old_dir: Path | str,
        new_dir: Path | str,
        reason: str,
        files: list[str],
    ) -> str:
        """The translated sentence for one refused relocation."""
        shown = ", ".join(files[:5]) + (", ..." if len(files) > 5 else "")
        fields = {
            "number": aq_id + 1,
            "video": os.path.basename(str(video_path)),
            "old": old_dir,
            "new": new_dir,
            "files": shown,
        }
        if reason == "ambiguous":
            return _(
                "Aquarium {number} of {video} stays in '{old}': {files} could belong to "
                "another video that shares the folder, so nothing was moved. "
                "The group, subject and day you chose for it were not applied."
            ).format(**fields)
        if reason == "foreign":
            return _(
                "Aquarium {number} of {video} stays in '{old}': the folder '{new}' already "
                "holds another video's results ({files}). Nothing was moved or overwritten. "
                "The group, subject and day you chose for it were not applied."
            ).format(**fields)
        return _(
            "Aquarium {number} of {video} stays in '{old}': the folder '{new}' already holds "
            "files with the same names ({files}). Nothing was moved or overwritten. "
            "The group, subject and day you chose for it were not applied."
        ).format(**fields)

    @staticmethod
    def _sibling_aquarium_shares(outputs: dict[str, Any], aq_key: str, folder: Path | str) -> bool:
        """Whether another aquarium of the same video records its results in ``folder``."""
        here = os.path.normcase(os.path.abspath(str(folder)))
        return any(
            key != aq_key
            and isinstance(other, dict)
            and other.get("results_dir")
            and os.path.normcase(os.path.abspath(str(other["results_dir"]))) == here
            for key, other in outputs.items()
        )

    @staticmethod
    def _missing_ancestors(folder: Path | str) -> list[str]:
        """The folders ``os.makedirs(folder)`` would create, deepest first."""
        missing: list[str] = []
        current = os.path.abspath(str(folder))
        while current and not os.path.exists(current):
            missing.append(current)
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        return missing

    def _move_files(
        self, old_dir: Path | str, new_dir: Path | str, names: list[str]
    ) -> tuple[OSError, list[str], str | None] | None:
        """Move ``names`` from ``old_dir`` to ``new_dir``; on failure, undo it.

        Returns ``None`` when everything moved, else ``(error, stranded, partial)``:
        the error, the names that were moved and could not be put back (they stay in
        ``new_dir``), and the name of a partial copy the failed move left in
        ``new_dir`` that could not be deleted (``None`` if there is none). The file
        that failed is NEVER stranded: its intact original is still in ``old_dir``.
        Whatever was moved before it is put back, and the folders this call created
        are removed again when they end up empty, so a retry starts from the state
        before the move.
        """
        created = self._missing_ancestors(new_dir)
        os.makedirs(new_dir, exist_ok=True)
        moved: list[str] = []
        current = ""
        try:
            for current in names:
                shutil.move(os.path.join(old_dir, current), os.path.join(new_dir, current))
                moved.append(current)
        except OSError as error:
            return (error, *self._undo_move(old_dir, new_dir, moved, current, created))
        return None

    @staticmethod
    def _undo_move(
        old_dir: Path | str,
        new_dir: Path | str,
        moved: list[str],
        failed: str,
        created: list[str],
    ) -> tuple[list[str], str | None]:
        """Put ``moved`` back in ``old_dir``: ``(names that could not go back, partial copy)``."""
        stranded: list[str] = []
        partial: str | None = None
        leftover = os.path.join(new_dir, failed)
        if os.path.lexists(os.path.join(old_dir, failed)) and os.path.lexists(leftover):
            # shutil.move copies and then deletes the source: a locked source leaves a
            # partial copy, while the original is still intact in ``old_dir``
            try:
                os.remove(leftover)
            except OSError:
                partial = failed
        for name in reversed(moved):
            try:
                shutil.move(os.path.join(new_dir, name), os.path.join(old_dir, name))
            except OSError:
                stranded.append(name)
        for folder in created:
            try:
                os.rmdir(folder)
            except OSError:
                break
        return sorted(stranded), partial

    @staticmethod
    def _adopt_stranded(output_info: dict, new_dir: Path | str, stranded: list[str]) -> None:
        """Point the registered files that could not go back at where they really are."""
        files = output_info.get("parquet_files") or {}
        for key, registered in list(files.items()):
            name = os.path.basename(str(registered or ""))
            if name in stranded and os.path.exists(os.path.join(new_dir, name)):
                files[key] = os.path.join(new_dir, name)

    @staticmethod
    def _relocation_failure(
        video_path: Path | str,
        aq_id: int,
        old_dir: Path | str,
        new_dir: Path | str,
        error: OSError,
        stranded: list[str] | None = None,
        partial: str | None = None,
    ) -> str:
        """The translated sentence for a relocation that could not be carried out."""
        text = MultiAquariumCoordinator._relocation_failure_head(
            video_path, aq_id, old_dir, new_dir, error, stranded
        )
        if partial:
            text += " " + _(
                "A partial copy of {file} was left in '{new}' and can be deleted: the "
                "original is intact in '{old}'."
            ).format(file=partial, new=new_dir, old=old_dir)
        return text

    @staticmethod
    def _relocation_failure_head(
        video_path: Path | str,
        aq_id: int,
        old_dir: Path | str,
        new_dir: Path | str,
        error: OSError,
        stranded: list[str] | None,
    ) -> str:
        if stranded:
            return _(
                "Aquarium {number} of {video}: moving its files to '{new}' failed ({error}) "
                "and these could not be put back in '{old}': {files}. They are now in "
                "'{new}'; the rest of its files are in '{old}'. Move them back by hand. "
                "The group, subject and day you chose for it were not applied."
            ).format(
                number=aq_id + 1,
                video=os.path.basename(str(video_path)),
                old=old_dir,
                new=new_dir,
                error=error,
                files=", ".join(stranded),
            )
        return _(
            "Aquarium {number} of {video} stays in '{old}': its files could not be moved to "
            "'{new}' ({error}). The group, subject and day you chose for it were not applied."
        ).format(
            number=aq_id + 1,
            video=os.path.basename(str(video_path)),
            old=old_dir,
            new=new_dir,
            error=error,
        )

    @staticmethod
    def _assignment_snapshot(multi_data: Any, entry: dict | None) -> dict[str, Any]:
        """The group, subject and day an assignment is about to overwrite."""
        outputs = (entry or {}).get("multi_aquarium_outputs") or {}
        metadata = (entry or {}).get("metadata") or {}
        return {
            "zones": {
                aq.id: {name: getattr(aq, name, "") for name in _ZONE_ASSIGNMENT_FIELDS}
                for aq in multi_data.aquariums
            },
            "outputs": {
                key: {name: out[name] for name in _OUTPUT_ASSIGNMENT_FIELDS if name in out}
                for key, out in outputs.items()
            },
            "metadata": {
                name: metadata[name] for name in _METADATA_ASSIGNMENT_FIELDS if name in metadata
            },
        }

    @staticmethod
    def _apply_first_config_metadata(metadata: dict, configs: list[dict]) -> None:
        """The first aquarium's group, subject and day become the video-level metadata."""
        if not configs:
            return
        first_config = configs[0]
        for field, key in (("group", "group"), ("subject", "subject_id"), ("day", "day")):
            value = first_config.get(key, "1" if key == "day" else "")
            if value:
                metadata[field] = value

    def _relocate_and_keep_refused(
        self,
        video_path: Path | str,
        multi_data: Any,
        entry: dict,
        configs: list[dict],
        before: dict[str, Any],
    ) -> bool:
        """Relocate the folders, then put back the design of the aquariums that stayed.

        Returns whether any aquarium stayed.
        """
        refused = self._relocate_multi_aquarium_folders(video_path, entry, configs)
        if refused:
            self._restore_refused_assignments(
                video_path, multi_data, entry, configs, refused, before
            )
        return bool(refused)

    def _restore_refused_assignments(
        self,
        video_path: Path | str,
        multi_data: Any,
        entry: dict,
        configs: list[dict],
        refused: list[int],
        before: dict[str, Any],
    ) -> None:
        """Put back the design of the aquariums whose files did not move.

        The zones, the entry's per-aquarium outputs and, when the first
        aquarium's config feeds it, the video-level metadata go back to what they
        were before the assignment; the aquariums that did move keep the new one.
        """
        for aq in multi_data.aquariums:
            if aq.id in refused:
                for name, value in before["zones"].get(aq.id, {}).items():
                    setattr(aq, name, value)

        multi_outputs = entry.get("multi_aquarium_outputs") or {}
        for aq_id in refused:
            key = str(aq_id)
            if key in multi_outputs:
                self._put_back(
                    multi_outputs[key], before["outputs"].get(key, {}), _OUTPUT_ASSIGNMENT_FIELDS
                )

        first_aquarium = configs[0].get("aquarium_id", 0)
        if first_aquarium in refused:
            self._put_back(
                entry.setdefault("metadata", {}), before["metadata"], _METADATA_ASSIGNMENT_FIELDS
            )

        from zebtrack.core.project.zone_manager import ZoneManager

        entry["multi_aquarium_zone_data"] = ZoneManager.multi_aquarium_zone_data_to_dict(multi_data)
        self.project_manager.save_multi_aquarium_zone_data(video_path, multi_data, persist=False)
        log.info(
            "processing_coordinator.assignment.kept_for_refused",
            video=str(video_path),
            aquariums=refused,
        )

    @staticmethod
    def _put_back(target: dict, previous: dict[str, Any], names: tuple[str, ...]) -> None:
        """Restore ``names`` in ``target``: the old value, or removed if there was none."""
        for name in names:
            if name in previous:
                target[name] = previous[name]
            else:
                target.pop(name, None)

    # ========================================================================
    # Arena & ROI Polygon Management
    # ========================================================================

    def set_main_arena_polygon(
        self,
        points: list[tuple[float, float]],
        *,
        video_path: str | Path | None = None,
        persist: bool = True,
    ) -> bool:
        """Set the main arena polygon of a video.

        Args:
            points: List of (x, y) tuples defining the arena polygon.
            video_path: The video whose zones change; ``None`` = the active zone
                video (the historical behaviour).
            persist: Write the project and the zone parquets now. A caller that
                writes several zones of one video passes ``False`` on all but
                the last write.

        Returns:
            True if the polygon was set successfully, False otherwise.
        """
        if not points or len(points) < 3:
            log.warning("processing_coordinator.set_arena.invalid_points", count=len(points))
            return False

        zone_data = (
            self.project_manager.get_zone_data(video_path)
            if video_path is not None
            else self.project_manager.get_zone_data()
        )
        if zone_data is None:
            from zebtrack.core.detection import ZoneData

            zone_data = ZoneData(polygon=[(int(x), int(y)) for x, y in points])
        else:
            zone_data.polygon = [(int(x), int(y)) for x, y in points]

        self.project_manager.save_zone_data(zone_data, video_path, persist=persist)
        self._publish_processing_mode(source="set_main_arena_polygon")
        log.info("processing_coordinator.set_arena.success", points=len(points))
        return True

    def save_manual_arena(self, polygon_list: list) -> bool:
        """Save a manually drawn arena polygon.

        Args:
            polygon_list: List of coordinate points from the UI canvas.

        Returns:
            True if saved successfully.
        """
        if not polygon_list:
            return False

        # Projetos LIVE: salvar na chave canônica do reference-frame, e não no
        # ``active_zone_video`` (em-memória), que oscila durante o fluxo —
        # ``display_roi_video_frame`` o seta para None ao tentar exibir um
        # placeholder de sessão planejada. Se o save fosse com ``video_path=None``
        # e o active não fosse o reference-frame, o edit iria APENAS para o
        # ``detection_zones`` global, deixando ``zones_by_video[ref]`` com a
        # auto-detecção original; um ``set_active_zone_video(ref)`` posterior
        # (redraw/refresh pós-save) copia essa original por cima do
        # ``detection_zones``, revertendo a edição na aba, na gravação e nos
        # relatórios. Gravar explicitamente na chave do reference-frame garante
        # que ``zones_by_video[ref]`` e ``detection_zones`` recebam a edição.
        target_video: str | None = None
        try:
            if self.project_manager.get_project_type() == "live":
                target_video = (
                    self.project_manager.get_last_zone_video()
                    or self.project_manager.get_active_zone_video()
                )
        # except Exception justified: a resolução da chave não pode quebrar o save;
        # na dúvida, cai no comportamento anterior (target=active via None).
        except Exception:
            log.debug("processing_coordinator.save_arena.target_resolve_failed", exc_info=True)
            target_video = None

        zone_data = (
            self.project_manager.get_zone_data(video_path=target_video)
            if target_video
            else self.project_manager.get_zone_data()
        )
        if zone_data is None:
            from zebtrack.core.detection import ZoneData

            zone_data = ZoneData(polygon=polygon_list)
        else:
            zone_data.polygon = polygon_list

        self.project_manager.save_zone_data(zone_data, target_video)
        self._publish_processing_mode(source="save_manual_arena")
        log.info(
            "processing_coordinator.save_arena.success",
            points=len(polygon_list),
            target_video=target_video,
        )
        return True

    def add_roi_polygon(
        self,
        points_list: list[tuple[float, float]],
        name: str,
        color: tuple | None = None,
        *,
        video_path: str | Path | None = None,
        persist: bool = True,
    ) -> bool:
        """Add an ROI polygon to a video's zone data.

        Args:
            points_list: List of (x, y) tuples defining the ROI polygon.
            name: Name for the ROI region.
            color: Optional RGB color tuple for the ROI.
            video_path: The video whose zones change; ``None`` = the active zone
                video (the historical behaviour).
            persist: Write the project and the zone parquets now (see
                :meth:`set_main_arena_polygon`).

        Returns:
            True if the ROI was added successfully, False otherwise.
        """
        if not points_list or len(points_list) < 3:
            log.warning("processing_coordinator.add_roi.invalid_points", count=len(points_list))
            return False

        zone_data = (
            self.project_manager.get_zone_data(video_path)
            if video_path is not None
            else self.project_manager.get_zone_data()
        )
        if zone_data is None:
            log.warning("processing_coordinator.add_roi.no_zone_data")
            return False

        # Check for overlap with existing ROIs
        try:
            from shapely.geometry import Polygon as ShapelyPolygon

            new_poly = ShapelyPolygon(points_list)
            for i, existing_poly in enumerate(zone_data.roi_polygons):
                existing = ShapelyPolygon(existing_poly)
                if new_poly.intersects(existing):
                    overlap = new_poly.intersection(existing).area
                    overlap_pct = overlap / min(new_poly.area, existing.area) * 100
                    if overlap_pct > 50:
                        existing_name = (
                            zone_data.roi_names[i] if i < len(zone_data.roi_names) else f"ROI_{i}"
                        )
                        log.warning(
                            "processing_coordinator.add_roi.high_overlap",
                            new_roi=name,
                            existing_roi=existing_name,
                            overlap_pct=f"{overlap_pct:.1f}%",
                        )
        except Exception:  # except Exception justified: non-critical polygon overlap geometry
            log.debug("processing_coordinator.add_roi.overlap_check.suppressed", exc_info=True)

        # Add the ROI (cast to list since ZoneData fields are typed as Sequence
        # but default_factory=list ensures they're mutable lists at runtime)
        roi_polys = cast(list, zone_data.roi_polygons)
        roi_polys.append(list(points_list))
        roi_nms = cast(list, zone_data.roi_names)
        roi_nms.append(name)
        if color:
            roi_cols = cast(list, zone_data.roi_colors)
            roi_cols.append(color)

        self.project_manager.save_zone_data(zone_data, video_path, persist=persist)
        log.info(
            "processing_coordinator.add_roi.success",
            name=name,
            points=len(points_list),
            total_rois=len(zone_data.roi_polygons),
        )
        return True

    # ========================================================================
    # Barnes arena assistant (#633, CONTRACTS §4)
    # ========================================================================

    def _on_barnes_layout_apply(self, payload: payloads.EventPayload) -> None:
        """Handle ``ZONE_BARNES_LAYOUT_APPLY``: write one video's Barnes zones.

        The bus swallows a handler's exceptions, so the outcome is reported
        explicitly: ``on_result(written)`` when the payload carries it, and a
        warning on failure.
        """
        video_path = str(_payload_get(payload, "video_path", "") or "").strip()
        on_result = _payload_get(payload, "on_result")
        written = False
        try:
            arena = _payload_get(payload, "arena_polygon") or ()
            rois = _payload_get(payload, "rois") or ()
            layout_metadata = _payload_get(payload, "layout_metadata") or {}
            trial_type = _payload_get(payload, "trial_type")
            project_n_holes = _payload_get(payload, "project_n_holes")
            written = self.apply_barnes_layout(
                video_path,
                [(float(x), float(y)) for x, y in arena],
                [(str(name), [(float(x), float(y)) for x, y in poly]) for name, poly in rois],
                dict(layout_metadata),
                trial_type=str(trial_type) if trial_type else None,
                project_n_holes=int(project_n_holes) if project_n_holes is not None else None,
            )
        # A malformed payload must still reach on_result.
        except (TypeError, ValueError) as exc:
            log.warning(
                "multi_aquarium_coordinator.barnes_apply.malformed_payload",
                video=video_path,
                error=str(exc),
            )
            written = False
        if callable(on_result):
            on_result(written)
        if not written:
            self._publish_event(
                UIEvents.UI_SHOW_WARNING,
                payloads.MessagePayload(
                    title=_("Barnes assistant"),
                    message=_("The Barnes zones could not be saved for {video}.").format(
                        video=os.path.basename(video_path) or video_path
                    ),
                ),
            )
            return
        self._publish_event(UIEvents.UI_REDRAW_ZONES, payloads.ZonesUpdatedPayload(zone_data=None))
        self._publish_event(
            UIEvents.UI_UPDATE_ZONE_LIST, payloads.ZonesUpdatedPayload(zone_data=None)
        )

    def _barnes_snapshot(self, video_path: Path | str) -> dict[str, Any]:
        """Deep copy of everything a Barnes write may change in memory."""
        project_data = self.project_manager.project_data
        entry = self.project_manager.find_video_entry(path=video_path)
        return {
            "keys": {
                key: (key in project_data, copy.deepcopy(project_data.get(key)))
                for key in _BARNES_SNAPSHOT_KEYS
            },
            "entry": entry,
            "entry_copy": None if entry is None else copy.deepcopy(dict(entry)),
        }

    def _barnes_restore(self, snapshot: dict[str, Any]) -> None:
        """Put back what :meth:`_barnes_snapshot` copied (no half-written layout)."""
        project_data = self.project_manager.project_data
        for key, (present, value) in snapshot["keys"].items():
            if present:
                project_data[key] = value
            else:
                project_data.pop(key, None)
        entry = snapshot["entry"]
        if entry is not None:
            # In place: the entry is referenced from the project's video lists.
            entry.clear()
            entry.update(snapshot["entry_copy"])

    def apply_barnes_layout(
        self,
        video_path: Path | str,
        arena: list[tuple[float, float]],
        rois: list[tuple[str, list[tuple[float, float]]]],
        layout_metadata: dict[str, Any],
        *,
        trial_type: str | None = None,
        project_n_holes: int | None = None,
    ) -> bool:
        """Write the Barnes assistant's zones for ONE video (CONTRACTS §4).

        Replaces every ROI whose name the contract recognises, keeps the user's
        other ROIs AFTER the Barnes ones (the stored order the metrics rely on),
        writes the arena through :meth:`set_main_arena_polygon` and each ROI
        through :meth:`add_roi_polygon`, caches the layout under
        ``metadata["barnes_layout"]``, records the trial type with
        ``set_protocol_input`` and persists once, at the end.

        All or nothing: when any step fails (a writer refuses a contract ROI, or
        anything raises), the in-memory project is restored to what it was
        before the call and ``False`` is returned.

        Args:
            project_n_holes: When given, the project's ``n_holes`` is set to it
                first (the user confirmed the table's detected count), through
                ``set_protocol_param``.

        Returns:
            ``True`` when every zone was written and the project saved.
        """
        from zebtrack.analysis.protocols.barnes.contract import BarnesLayout, TrialType

        # Kept as the caller's string: zone keys and video entries are matched by
        # the project's own path spelling, which a Path round-trip could change.
        video_path = os.fspath(video_path)
        layout = BarnesLayout.from_metadata(layout_metadata)
        if not video_path or layout is None or len(arena) < 3 or not rois:
            log.warning(
                "multi_aquarium_coordinator.barnes_apply.invalid_input",
                video=video_path,
                has_layout=layout is not None,
                arena_points=len(arena),
                rois=len(rois),
            )
            return False
        if trial_type is not None and trial_type not in {t.value for t in TrialType}:
            log.warning("multi_aquarium_coordinator.barnes_apply.bad_trial_type", value=trial_type)
            return False

        snapshot = self._barnes_snapshot(video_path)
        try:
            self._write_barnes_layout(
                video_path,
                layout,
                arena,
                rois,
                layout_metadata,
                trial_type=trial_type,
                project_n_holes=project_n_holes,
            )
        # except Exception justified: the bus swallows handler errors; roll back and report.
        except Exception as exc:
            self._barnes_restore(snapshot)
            log.error(
                "multi_aquarium_coordinator.barnes_apply.failed",
                video=os.path.basename(video_path),
                error=str(exc),
                exc_info=True,
            )
            return False
        return True

    def _write_barnes_layout(
        self,
        video_path: Path | str,
        layout: Any,
        arena: list[tuple[float, float]],
        rois: list[tuple[str, list[tuple[float, float]]]],
        layout_metadata: dict[str, Any],
        *,
        trial_type: str | None,
        project_n_holes: int | None,
    ) -> None:
        """The writes of :meth:`apply_barnes_layout`; raises on the first failure."""
        from zebtrack.analysis.protocols.barnes.contract import (
            LAYOUT_METADATA_KEY,
            QUADRANT_ROI,
            TARGET_ROI,
            parse_barnes_roi_name,
        )
        from zebtrack.analysis.protocols.base import set_protocol_input
        from zebtrack.core.services.experiment_profile import ProtocolId, set_protocol_param

        project_data = self.project_manager.project_data
        if project_n_holes is not None:
            set_protocol_param(project_data, ProtocolId.BARNES, "n_holes", project_n_holes)

        def is_barnes(name: str) -> bool:
            # Any name an earlier layout may have written, whatever its count: a
            # video re-done with 18 holes must not keep a 20-hole "buraco_+09" as
            # if the user had drawn it. 98 and 99 (the largest even and odd
            # n_holes) accept every name the contract can produce.
            return any(parse_barnes_roi_name(name, n) is not None for n in (98, 99))

        zone_data = self.project_manager.get_zone_data(video_path, fallback_to_global=False)
        colors = list(zone_data.roi_colors)
        kept: list[tuple[list[tuple[float, float]], str, tuple[int, ...]]] = []
        for index, (polygon, name) in enumerate(
            zip(zone_data.roi_polygons, zone_data.roi_names, strict=False)
        ):
            if is_barnes(str(name)):
                continue
            color = tuple(colors[index]) if index < len(colors) else _DEFAULT_USER_ROI_COLOR
            kept.append(([(float(p[0]), float(p[1])) for p in polygon], str(name), color))

        zone_data.roi_polygons = []
        zone_data.roi_names = []
        zone_data.roi_colors = []
        zone_data.metadata = {
            **dict(zone_data.metadata or {}),
            LAYOUT_METADATA_KEY: layout_metadata,
        }
        self.project_manager.save_zone_data(zone_data, video_path, persist=False)

        if not self.set_main_arena_polygon(arena, video_path=video_path, persist=False):
            raise _BarnesWriteRefusedError("arena")
        for roi_name, roi_points in rois:
            if roi_name == QUADRANT_ROI:
                roi_color = _BARNES_QUADRANT_COLOR
            elif roi_name == TARGET_ROI:
                roi_color = _BARNES_TARGET_COLOR
            else:
                roi_color = _BARNES_DECOY_COLOR
            if not self.add_roi_polygon(
                roi_points, roi_name, roi_color, video_path=video_path, persist=False
            ):
                raise _BarnesWriteRefusedError(roi_name)
        for kept_points, kept_name, kept_color in kept:
            if not self.add_roi_polygon(
                kept_points, kept_name, kept_color, video_path=video_path, persist=False
            ):
                raise _BarnesWriteRefusedError(kept_name)

        if trial_type is not None:
            entry = self.project_manager.find_video_entry(path=video_path)
            if entry is None:
                log.warning(
                    "multi_aquarium_coordinator.barnes_apply.no_video_entry",
                    video=video_path,
                )
            else:
                set_protocol_input(entry, ProtocolId.BARNES, "trial_type", trial_type)

        final = self.project_manager.get_zone_data(video_path, fallback_to_global=False)
        self.project_manager.save_zone_data(final, video_path, persist=True)
        log.info(
            "multi_aquarium_coordinator.barnes_apply.success",
            video=os.path.basename(video_path),
            n_holes=layout.n_holes,
            barnes_rois=len(rois),
            kept_rois=len(kept),
            trial_type=trial_type,
            project_n_holes=project_n_holes,
        )

    # ========================================================================
    # Processing Mode Configuration
    # ========================================================================

    def _determine_processing_mode(self, single_video_config: dict | None = None) -> ProcessingMode:
        """Determine the processing mode based on settings and config."""
        resolved = self._resolve_single_animal_mode(single_video_config)

        if resolved is True:
            self._active_processing_mode = ProcessingMode.SINGLE_SUBJECT
        else:
            self._active_processing_mode = ProcessingMode.MULTI_TRACK

        log.info(
            "processing_coordinator.mode_determined",
            mode=self._active_processing_mode.name,
        )
        return self._active_processing_mode

    def _publish_processing_mode(
        self,
        source: str = "unknown",
        *,
        force: bool = False,
    ) -> None:
        """Publish the current processing mode to the event bus.

        Guards against race conditions by avoiding redundant publishes.
        """
        mode = self._active_processing_mode

        # Check if mode already published to avoid redundant events
        current_state = self.state_manager.get_processing_state()
        state_mode = getattr(current_state, "processing_mode", None)
        if state_mode == mode and not force:
            return

        self.state_manager.update_processing_state(
            source=f"processing_coordinator._publish_processing_mode.{source}",
            processing_mode=mode,
        )

        self._publish_event(
            UIEvents.UI_UPDATE_PROCESSING_MODE,
            payloads.UpdateProcessingModePayload(report=ProcessingReport(mode=mode, source=source)),
        )

        log.debug(
            "processing_coordinator.mode_published",
            mode=mode.name,
            source=source,
        )

    def _resolve_single_animal_mode(self, config: dict | None = None) -> bool | None:
        """Resolve single animal mode from config or project settings.

        Args:
            config: Optional single-video config dict.

        Returns:
            True for single animal, False for multi, None if unresolvable.
        """

        if config:
            val = config.get("single_animal_per_aquarium")
            if val is not None:
                return bool(val)

            count_based = count_means_single(config.get("animals_per_aquarium"))
            if count_based is not None:
                return count_based

        # The project's rule lives in ONE place (#649): the animal count beats
        # the stored ``tracking`` flag, which a migration used to fill from the
        # global settings.
        project_data = getattr(self.project_manager, "project_data", {}) or {}
        decision = resolve_project_single_subject(project_data)
        return None if decision is None else decision.single

    def _resolve_single_subject_tracker_preference(self, config: dict | None = None) -> bool | None:
        """Resolve single subject tracker preference."""
        if config:
            val = config.get("use_single_subject_tracker")
            if val is not None:
                return bool(val)

        project_data = getattr(self.project_manager, "project_data", {}) or {}
        val = project_data.get("use_single_subject_tracker")
        if val is not None:
            return bool(val)

        return None

    def _configure_single_subject_tracker(self, enabled: bool) -> None:
        """Configure the detector for single-subject tracking mode."""
        if self.detector_service:
            try:
                self.detector_service.set_single_subject_mode(enabled)
            except Exception:  # except Exception justified: detector may not support mode
                log.debug(
                    "processing_coordinator.configure_tracker.suppressed",
                    exc_info=True,
                )

    def _determine_processing_intervals(self, config: dict | None = None) -> tuple[int, int]:
        """Determine analysis and display intervals.

        Precedence: explicit per-run ``config`` > project default > settings.

        ``config`` WINS over ``project_data``; it used to be the other way round.
        The single-video flow writes the resolved interval back into
        ``project_data`` (``_persist_single_video_calibration``), so from the
        second video of a session onwards the stale value silently overrode
        whatever the user had just typed in the dialog or the Zones tab — and
        without so much as a warning in the log.

        This is the precedence the rest of the codebase already documents and
        implements: ``AnalysisService.determine_processing_intervals`` reads
        "single_video_config: Single video configuration (overrides project)"
        and branches ``if config: ... elif project_data:``, and
        ``SequentialProcessingCoordinator`` resolves it inline the same way.

        The project batch path is untouched: it calls this with ``config=None``,
        so the project branch stays the only reachable one there.

        Args:
            config: Optional single-video config dict.

        Returns:
            Tuple of (analysis_interval_frames, display_interval_frames).
        """
        from zebtrack.core.services.processing_interval_resolver import (
            resolve_processing_intervals,
        )

        intervals = resolve_processing_intervals(
            config=config,
            project_data=getattr(self.project_manager, "project_data", {}) or {},
            settings_obj=self.settings,
        )
        return intervals.analysis, intervals.display
