from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from zebtrack.analysis.analysis_service import (
    resolve_mask_sidecar,
    resolve_sharp_turn_threshold,
)
from zebtrack.analysis.analysis_window_service import resolve_analysis_window
from zebtrack.analysis.protocols import protocol_inputs_of_entry
from zebtrack.analysis.summary_zones import SUMMARY_ZONES_KEY
from zebtrack.analysis.time_base import RECORDING_CLOCK_SOURCES, resolve_recording_time_base
from zebtrack.core.project.output_registration_manager import resolve_entry_results_dir
from zebtrack.core.services import trial_policy
from zebtrack.core.services.project_settings_snapshot import project_analysis_service
from zebtrack.i18n import _
from zebtrack.ui import payloads as payloads
from zebtrack.ui.event_bus_v2 import Event, UIEvents
from zebtrack.ui.payloads import StatusPayload

if TYPE_CHECKING:
    from zebtrack.core.application_bootstrapper import BootstrapResult
    from zebtrack.core.dependency_container import MainViewModelDependencies

log = structlog.get_logger()


class AnalysisControlViewModel:
    """
    ViewModel responsible for Analysis Control workflows (Start/Stop/Pause/Processing).
    """

    def __init__(
        self,
        dependencies: MainViewModelDependencies,
        bootstrap_result: BootstrapResult,
        event_bus: Any,
    ) -> None:
        self.video_processing_service = dependencies.video_processing_service
        self.processing_coordinator = dependencies.processing_coordinator
        # Phase 4.7: Use live_camera_session_coordinator instead of session_coordinator
        self.live_camera_session_coordinator = dependencies.live_camera_session_coordinator
        # Phase 3A: analysis_orchestrator removed (no production calls)
        self.analysis_service = bootstrap_result.analysis_service
        self.state_manager = dependencies.state_manager
        self.ui_state_controller = bootstrap_result.ui_state_controller
        self.project_manager = dependencies.project_manager
        self.recorder = bootstrap_result.hardware.recorder
        self.settings = dependencies.settings_obj

        self.ui_event_bus = event_bus

        # Flags and state
        self.processing_thread = None
        self.processing_worker = None
        self.cancel_event = bootstrap_result.runtime.cancel_event

    @property
    def is_processing(self) -> bool:
        return self.state_manager.get_processing_state().is_processing

    def start_project_processing_workflow(self) -> None:
        """Start the project-level processing workflow.

        Delegates to ProcessingCoordinator which handles file selection,
        zone validation, and batch video processing.
        """
        if self.processing_coordinator:
            self.processing_coordinator.start_project_processing_workflow()

    def start_single_video_workflow(
        self, video_path: str | Path, config: dict[str, Any], detector_vm: Any | None = None
    ) -> None:
        """
        Starts the workflow for a single video.
        Requires access to detector configuration (via HardwareStatusViewModel or passed in).
        """
        video_path = Path(video_path) if isinstance(video_path, str) else video_path

        self.project_manager.set_active_zone_video(str(video_path))

        # Validation
        animal_method = config.get("animal_method", self.settings.model_selection.animal_method)
        animals_per_aquarium = config.get("animals_per_aquarium", 1)

        if animal_method == "det" and animals_per_aquarium > 1:
            if self.ui_event_bus:
                self.ui_event_bus.publish(
                    Event(
                        type=UIEvents.SHOW_ERROR,
                        data=payloads.ErrorOccurredPayload(
                            # SAME msgid as project_workflow_service: this was a
                            # second, differently worded copy of one validation.
                            # Two msgids would mean the operator reads different
                            # advice depending on which path tripped the check.
                            title=_("Invalid Configuration"),
                            message=_(
                                "The detection mode (det) for animals is only compatible "
                                "with 1 animal per aquarium.\nCurrent configuration: {count} "
                                "animals per aquarium.\n\nTo use multiple animals per "
                                "aquarium, change the animal detection method to 'seg' "
                                "(segmentation) in the settings."
                            ).format(count=animals_per_aquarium),
                        ),
                    )
                )
            return

        # We need to ensure detector is set up.
        # If detector_vm is provided, use it.
        if detector_vm:
            use_openvino = config.get("use_openvino", self.settings.model_selection.use_openvino)
            detector_vm.use_openvino = use_openvino  # setter

            if not detector_vm.detector:
                temp_animal_method = config.get("animal_method")
                perspective = config.get("perspective")
                if not detector_vm.setup_detector(temp_animal_method, perspective=perspective):
                    return

        self.ui_event_bus.publish(
            Event(
                type=UIEvents.SETUP_ZONE_DEFINITION_FOR_SINGLE_VIDEO,
                data=payloads.SetupZoneDefinitionPayload(
                    video_path=str(video_path),
                    config=config,
                ),
            )
        )

    def start_single_video_processing(self, **kwargs: Any) -> None:
        # Phase 3.2: Redirect to ProcessingCoordinator (from VideoProcessingOrchestrator)
        if self.processing_coordinator:
            video_path_arg = kwargs.get("video_path")
            zone_data_arg = kwargs.get("zone_data")
            self.processing_coordinator.start_single_video_processing(
                video_path=str(video_path_arg) if video_path_arg else "",
                config=kwargs.get("config", {}),
                zone_data=zone_data_arg if zone_data_arg else None,  # type: ignore[arg-type]  # zone_data_arg is Any from kwargs
            )

    def cancel_current_analysis(self) -> None:
        # Check if ProcessingCoordinator has an active worker
        coord_worker_running = bool(
            self.processing_coordinator
            and self.processing_coordinator.processing_worker
            and self.processing_coordinator.processing_worker.is_running
        )
        coord_thread_running = bool(
            self.processing_coordinator
            and self.processing_coordinator.processing_thread
            and self.processing_coordinator.processing_thread.is_alive()
        )

        # Also check legacy attributes for backward compatibility
        legacy_worker_running = bool(self.processing_worker and self.processing_worker.is_running)
        legacy_thread_running = bool(self.processing_thread and self.processing_thread.is_alive())

        # Check if there's an active live camera session
        live_session_active = bool(
            self.live_camera_session_coordinator
            and self.live_camera_session_coordinator.live_camera_service
            and self.live_camera_session_coordinator.live_camera_service.camera is not None
        )

        # If nothing is running, early return
        if not (
            coord_worker_running
            or coord_thread_running
            or legacy_worker_running
            or legacy_thread_running
            or live_session_active
        ):
            log.info("cancel_current_analysis.no_processing_active")
            return

        # Stop live camera session if active
        if live_session_active:
            log.info(
                "cancel_current_analysis.stopping_live_session",
                has_camera=(
                    self.live_camera_session_coordinator.live_camera_service.camera is not None
                    if self.live_camera_session_coordinator
                    else False
                ),
            )
            try:
                if self.live_camera_session_coordinator:
                    self.live_camera_session_coordinator.stop_live_session()
                log.info("cancel_current_analysis.live_session_stopped")
            # except Exception justified: live camera stop — hardware + thread cleanup boundary
            except Exception as e:
                log.error("cancel_current_analysis.live_session_stop_error", error=str(e))

        # Set cancel event to stop processing
        log.info(
            "cancel_current_analysis.setting_cancel_event",
            cancel_event_id=id(self.cancel_event),
            is_set_before=self.cancel_event.is_set(),
        )
        self.cancel_event.set()
        log.info(
            "cancel_current_analysis.cancel_event_set",
            cancel_event_id=id(self.cancel_event),
            is_set_after=self.cancel_event.is_set(),
        )

        # Delegate to coordinator to ensure worker is cancelled
        if self.processing_coordinator:
            self.processing_coordinator.cancel_processing()

        self.state_manager.update_processing_state(
            source="controller.cancel_current_analysis",
            cancel_requested=True,
        )

        if self.ui_event_bus:
            self.ui_event_bus.publish(
                Event(
                    type=UIEvents.SET_STATUS,
                    data=payloads.StatusPayload(
                        message=_("Cancelling the analysis in progress...")
                    ),
                )
            )

        if self.ui_state_controller:
            self.ui_state_controller._show_cancel_feedback()

        def _await_shutdown():
            # Handle legacy worker shutdown
            if self.processing_worker and self.processing_worker.is_running:
                self.processing_worker.cancel()
            elif self.processing_thread and self.processing_thread.is_alive():
                self.processing_thread.join(timeout=5.0)

            # Coordinator worker is handled by cancel_processing(),
            # but we can wait for its thread here if needed for UI responsiveness
            if (
                self.processing_coordinator
                and self.processing_coordinator.processing_thread
                and self.processing_coordinator.processing_thread.is_alive()
            ):
                self.processing_coordinator.processing_thread.join(timeout=5.0)

        threading.Thread(target=_await_shutdown, daemon=True).start()

    def save_manual_arena(self, polygon: list[tuple[int, int]]) -> bool:
        polygon_list = [[int(x), int(y)] for x, y in polygon]
        if self.processing_coordinator:
            return self.processing_coordinator.save_manual_arena(polygon_list)
        return False

    def set_main_arena_polygon(self, points: list[tuple[int, int]]) -> bool:
        if self.processing_coordinator:
            return self.processing_coordinator.set_main_arena_polygon(points)
        return False

    def add_roi_polygon(
        self, points: list[tuple[int, int]], name: str, color: tuple[int, int, int]
    ) -> bool:
        if self.processing_coordinator:
            points_list = [[int(x), int(y)] for x, y in points]
            return self.processing_coordinator.add_roi_polygon(points_list, name, color)
        return False

    def generate_parquet_summaries(self, video_paths: list[str]) -> None:
        """Generate summaries (Word/Excel) for the given video paths."""
        log.info("analysis_control.generate_summaries.start", count=len(video_paths))
        threading.Thread(
            target=self._generate_summaries_impl, args=(video_paths,), daemon=True
        ).start()

    def _project_analysis_service(self) -> Any:
        """The analysis service measuring with the open project's own settings."""
        return project_analysis_service(
            self.analysis_service,
            self.settings,
            self.project_manager,
            baseline=getattr(self.processing_coordinator, "settings_baseline", None),
        )

    def _generate_summaries_impl(self, video_paths: list[str]) -> None:  # noqa: C901
        """Implementation of summary generation running in a separate thread."""
        import os

        from zebtrack.analysis.reporters import (
            ExcelReporter,
            ParquetSummaryReporter,
            ReporterContext,
            WordReporter,
        )
        from zebtrack.core.video.video_metadata_service import VideoMetadataService

        if not self.ui_event_bus:
            return

        analysis_service = self._project_analysis_service()
        total = len(video_paths)
        # (video name, reason) for every video that ended without a report. Until
        # 8.0 these were only logged and the run still announced it had finished.
        not_processed: list[tuple[str, str]] = []
        for i, video_path in enumerate(video_paths):
            try:
                self.ui_event_bus.publish(
                    Event(
                        type=UIEvents.SET_STATUS,
                        data=payloads.StatusPayload(
                            message=_("Generating report {current}/{total}...").format(
                                current=i + 1, total=total
                            )
                        ),
                    )
                )

                # Check directly in PM to ensure we have valid entry
                entry = self.project_manager.find_video_entry(path=video_path)
                if not entry:
                    log.warning("generate_summaries.entry_not_found", path=video_path)
                    not_processed.append(
                        (Path(video_path).name, _("not registered in the project"))
                    )
                    continue

                # Prepare Metadata
                video_stem = Path(video_path).stem
                experiment_id = entry.get("experiment_id", video_stem)

                metadata = dict(entry.get("metadata", {}))
                metadata["experiment_id"] = experiment_id
                # Fill, never overwrite: the entry's metadata may already hold the
                # group/subject, and a top-level key the entry lacks is no reason
                # to replace it with "Unknown".
                for key in ("subject", "group"):
                    if metadata.get(key) in (None, ""):
                        metadata[key] = entry.get(key, "Unknown")
                # The trial this video is the recording of (a project with trials only).
                # Resolved, never stored: the entry is not written to by a report run.
                video_trial = trial_policy.resolve_entry_trial(
                    entry, self.project_manager.project_data
                )
                if video_trial is not None:
                    metadata[trial_policy.TRIAL_KEY] = video_trial

                # The folder the worker wrote to. Resolving it again from the
                # "Unknown" placeholders above pointed at Grupo_Unknown/.../Sujeito_Unknown,
                # a folder nothing ever writes to.
                results_dir = str(
                    resolve_entry_results_dir(
                        video_path,
                        entry,
                        experiment_id=experiment_id,
                        resolve_results_directory_fn=self.project_manager.resolve_results_directory,
                    )
                )

                # Check for trajectory file using correct naming convention
                parquet_filename = f"3_CoordMovimento_{experiment_id}.parquet"
                parquet_path = os.path.join(results_dir, parquet_filename)
                registered = (entry.get("parquet_files") or {}).get("trajectory")
                if not os.path.exists(parquet_path) and registered and os.path.exists(registered):
                    parquet_path = str(registered)

                if not os.path.exists(parquet_path):
                    # Fallback to check generic name just in case
                    fallback_path = os.path.join(results_dir, "detections.parquet")
                    if os.path.exists(fallback_path):
                        parquet_path = fallback_path
                    else:
                        log.warning("generate_summaries.parquet_missing", path=parquet_path)
                        not_processed.append((Path(video_path).name, _("no trajectory file found")))
                        continue

                # Load Data
                # Retrieve zone data for analysis
                zone_data = self.project_manager.get_zone_data(video_path=video_path)
                arena_poly = zone_data.polygon or []

                # ROI objects
                from shapely.geometry import Polygon  # Correctly import Polygon

                from zebtrack.analysis.roi import ROI

                rois_list = []
                roi_polys = zone_data.roi_polygons or []
                roi_names = zone_data.roi_names or []
                roi_colors = zone_data.roi_colors or []
                roi_colors_dict = {}

                for idx, poly in enumerate(roi_polys):
                    name = roi_names[idx] if idx < len(roi_names) else f"ROI_{idx}"
                    color_bgr = roi_colors[idx] if idx < len(roi_colors) else (255, 0, 0)
                    # Convert BGR (OpenCV/ZoneData format) to RGB (matplotlib format)
                    color_rgb = (color_bgr[2], color_bgr[1], color_bgr[0])
                    # FIX: ROI expects a Shapely geometry, not a list of points.
                    # FIX: ROI constructor kwarg is 'geometry', not 'polygon'.
                    # FIX: These come from ZoneData (pixels), so specify coordinate_space="px".
                    try:
                        rois_list.append(
                            ROI(name=name, geometry=Polygon(poly), coordinate_space="px")
                        )
                        roi_colors_dict[name] = color_rgb
                    except (ValueError, TypeError) as e:
                        log.warning(f"Skipping invalid ROI {name}: {e}")

                # Analysis parameters come from the PROJECT DATA.
                #
                # This used to pass ``resolve_analysis_profile(metadata)`` as if
                # it were ``analysis_parameters``. An analysis PROFILE has keys
                # ``name / criteria / track_ids / social`` and shares not one key
                # with what ``collect_analysis_parameters`` looks for, so the
                # override block never fired — and wrapping it in a synthetic
                # dict also hid the project's ``behavioral_config`` from the
                # merge, silently dropping thigmotaxis/geotaxis settings from
                # these summaries.
                params = analysis_service.collect_analysis_parameters(
                    self.project_manager.project_data or {}
                )

                # Load DataFrame using Service (efficient loading)
                df = analysis_service.load_trajectory_dataframe(parquet_path)

                # Run Analysis via DTO. The entry's fps (30 when unknown) is only
                # the fallback: the ``3c`` heartbeat next to the trajectory, when
                # it exists, dates the recording and gives its real rate.
                fps = entry.get("fps", 30.0)
                time_base = resolve_recording_time_base(df, parquet_path, fallback_fps=float(fps))
                if time_base.source in RECORDING_CLOCK_SOURCES and time_base.fps_video:
                    fps = float(time_base.fps_video)

                # Get Calibration
                pixelcm_x = 1.0
                pixelcm_y = 1.0

                # Retrieve real calibration from ProjectManager
                project_calib = {}
                if self.project_manager and hasattr(self.project_manager, "project_data"):
                    project_calib = self.project_manager.project_data.get("calibration", {})

                try:
                    real_width_cm = float(project_calib.get("aquarium_width_cm", 0.0))
                    real_height_cm = float(project_calib.get("aquarium_height_cm", 0.0))
                except (ValueError, TypeError):
                    real_width_cm = 0.0
                    real_height_cm = 0.0
                    log.warning(
                        "generate_summaries.calibration_format_error", calibration=project_calib
                    )

                # Calculate pixels per cm based on arena polygon
                if arena_poly and len(arena_poly) > 2:
                    # Handle both list of lists/tuples and numpy array
                    try:
                        xs = [p[0] for p in arena_poly]
                        ys = [p[1] for p in arena_poly]
                        if xs and ys:
                            width_px = max(xs) - min(xs)
                            height_px = max(ys) - min(ys)

                            if real_width_cm > 0 and width_px > 0:
                                pixelcm_x = width_px / real_width_cm

                            if real_height_cm > 0 and height_px > 0:
                                pixelcm_y = height_px / real_height_cm
                            elif real_width_cm > 0 and width_px > 0:
                                # Fallback: assume square pixels if only width is provided
                                pixelcm_y = pixelcm_x
                    except (IndexError, TypeError) as e:
                        log.warning(
                            "generate_summaries.calibration_error",
                            error=str(e),
                            message="Failed to calculate calibration. Using default 1.0",
                        )

                log.info(
                    "generate_summaries.calibration_calculated",
                    pixelcm_x=pixelcm_x,
                    pixelcm_y=pixelcm_y,
                    real_width_cm=real_width_cm,
                    real_height_cm=real_height_cm,
                )

                # Resolve video height from actual video file
                video_height_px = 720  # Default fallback
                try:
                    dims = VideoMetadataService.get_video_dimensions(video_path)
                    if dims:
                        video_height_px = dims[1]
                except (ValueError, OSError):
                    # Fallback: estimate from arena polygon bounding box
                    if arena_poly and len(arena_poly) > 2:
                        try:
                            video_height_px = int(max(p[1] for p in arena_poly) * 1.1)
                        except (IndexError, TypeError):
                            pass

                # Raw trajectory and raw ROIs: the same pair the analysis gets.
                window = resolve_analysis_window(
                    self.project_manager.project_data or {},
                    parquet_path,
                    video_entry=entry if isinstance(entry, dict) else None,
                    trajectory_df=df,
                    rois=rois_list,
                    roi_rule=analysis_service.resolve_roi_rule(),
                    pixelcm=(pixelcm_x, pixelcm_y),
                    mask_source=resolve_mask_sidecar(parquet_path),
                )

                analysis_result = analysis_service.run_full_analysis_as_dto(
                    trajectory_df=df,
                    pixelcm_x=pixelcm_x,
                    pixelcm_y=pixelcm_y,
                    video_height_px=video_height_px,
                    arena_polygon_px=[(float(x), float(y)) for x, y in arena_poly],
                    rois=rois_list,
                    fps=fps,
                    metadata=metadata,
                    roi_colors=roi_colors_dict,
                    freezing_vel_threshold=params["freezing_vel_threshold"],
                    freezing_min_duration=params["freezing_min_duration"],
                    smoothing_window_length=params["smoothing_window_length"],
                    smoothing_polyorder=params["smoothing_polyorder"],
                    sharp_turn_threshold=resolve_sharp_turn_threshold(params, self.settings),
                    video_path=video_path,
                    # The project's behavioural config (#695): without it the
                    # analysis falls back to the settings defaults, which carry
                    # no experiment profile, and a Barnes project's protocol
                    # metrics would silently read {"status": "none"} (ADR-014).
                    behavioral_config=params.get("behavioral_config"),
                    mask_sidecar_path=resolve_mask_sidecar(parquet_path),
                    window=window,
                    time_base=time_base,
                    protocol_inputs=protocol_inputs_of_entry(
                        entry if isinstance(entry, dict) else None
                    ),
                )

                # Generate Reports
                ctx = ReporterContext.from_analysis(analysis_result)

                # sanitize helper
                def _san(s):
                    return "".join(c for c in str(s) if c.isalnum() or c in ("-", "_")).strip()

                # Construct descriptive names
                # Try to use display names if available or raw metadata
                group_tag = _san(metadata.get("group", "Grp")) or "Grp"
                day_tag = _san(metadata.get("day", "D")) or "D"
                subj_tag = _san(metadata.get("subject", "S")) or "S"

                # Format: Relatorio_Group_Day_Subject_ExperimentID
                base_name = f"{group_tag}_{day_tag}_{subj_tag}_{experiment_id}"

                excel_filename = f"Sumario_{base_name}.xlsx"
                docx_filename = f"Relatorio_{base_name}.docx"
                parquet_summary_filename = f"{experiment_id}_summary.parquet"

                # Excel Summary
                excel_path = os.path.join(results_dir, excel_filename)
                ExcelReporter(ctx).export_summary(excel_path)

                # Parquet Summary (needed for unified project reports)
                parquet_summary_path = os.path.join(results_dir, parquet_summary_filename)
                ParquetSummaryReporter(ctx).export_summary(parquet_summary_path)
                # Measured on the zones of now, whatever was redrawn before.
                entry.pop(SUMMARY_ZONES_KEY, None)

                # Word Report
                docx_path = os.path.join(results_dir, docx_filename)
                WordReporter(ctx).export_individual_report(docx_path)

                # Register outputs with ProjectManager to keep state consistent
                # This ensures the 'summary' and 'trajectory' flags are set in the project data
                self.project_manager.register_processing_outputs(
                    video_path=video_path,
                    results_dir=str(results_dir),
                    trajectory_path=parquet_path,  # Include trajectory path
                    summary_parquet=parquet_summary_path,  # Include summary parquet
                    summary_excel=excel_path,
                    report_path=docx_path,
                )

                log.info(
                    "generate_summaries.success",
                    video=video_path,
                    report=docx_path,
                    summary_parquet=parquet_summary_path,
                )

            # except Exception justified: multi-step analysis pipeline — data + reporting subsystem
            except Exception as e:
                log.error(
                    "generate_summaries.failed", video=video_path, error=str(e), exc_info=True
                )
                not_processed.append((Path(video_path).name, str(e)))

        if not_processed:
            self._report_summaries_not_generated(not_processed, total)
        else:
            self.ui_event_bus.publish(
                Event(
                    type=UIEvents.SET_STATUS,
                    data=StatusPayload(message=_("Report generation finished.")),
                )
            )

        # Refresh tree to show new artifacts
        self.ui_event_bus.publish(
            Event(
                type=UIEvents.UI_REFRESH_PROJECT_VIEWS,
                data=payloads.ProjectViewsRefreshRequestedPayload(
                    reason="reports_generated",
                    append_summary=True,
                    immediate=False,
                ),
            )
        )

    def _report_summaries_not_generated(
        self, not_processed: list[tuple[str, str]], total: int
    ) -> None:
        """Say which videos ended without a report, and why."""
        if not self.ui_event_bus:
            return
        details = "\n".join(f"- {name}: {reason}" for name, reason in not_processed)
        self.ui_event_bus.publish(
            Event(
                type=UIEvents.SET_STATUS,
                data=StatusPayload(
                    message=_(
                        "Report generation finished: {failed} of {total} video(s) without a report."
                    ).format(failed=len(not_processed), total=total)
                ),
            )
        )
        self.ui_event_bus.publish(
            Event(
                type=UIEvents.SHOW_ERROR,
                data=payloads.MessagePayload(
                    title=_("Reports not generated"),
                    message=_(
                        "No report was generated for {failed} of {total} video(s):\n\n{details}"
                    ).format(failed=len(not_processed), total=total, details=details),
                ),
            )
        )

    def _process_single_video(self, detector: Any, **kwargs: Any) -> Any:
        report_callback = None
        if self.processing_coordinator:

            def report_callback() -> Any:
                if self.processing_coordinator:
                    return self.processing_coordinator._publish_processing_mode(
                        source="analysis_progress", force=False
                    )
                return None

        return self.video_processing_service.process_single_video(
            detector=detector,
            processing_report_callback=report_callback,
            **kwargs,
        )
