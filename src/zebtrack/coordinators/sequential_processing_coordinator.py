"""Sequential multi-aquarium processing coordinator.

Phase 4: Extracted from ProcessingCoordinator.
Handles the sequential processing mode where each aquarium is processed
in a separate complete video pass (2 passes for 2 aquariums).

Estimated size: ~450 lines (target <800).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import cv2
import structlog

from zebtrack.coordinators.base_coordinator import BaseCoordinator
from zebtrack.core.services.aquarium_folder_ownership import (
    CASE_INSENSITIVE_NAMES,
    foreign_results,
    own_video_trajectory,
)
from zebtrack.core.services.project_settings_snapshot import build_project_settings_snapshot
from zebtrack.i18n import _
from zebtrack.ui import payloads as payloads
from zebtrack.ui.event_bus_v2 import UIEvents

if TYPE_CHECKING:
    from threading import Event

    from zebtrack.core.project.project_manager import ProjectManager
    from zebtrack.core.services.detector_service import DetectorService
    from zebtrack.core.state_manager import StateManager
    from zebtrack.core.ui_scheduler import UIScheduler
    from zebtrack.io.recorder_factory import RecorderFactory
    from zebtrack.settings import Settings
    from zebtrack.ui.event_bus_v2 import EventBusV2

log = structlog.get_logger()

#: Windows file names are case-insensitive: the own-video trajectory rule then
#: ignores case too, agreeing with the ``normcase`` path comparison beside it.
_CASE_INSENSITIVE_NAMES = CASE_INSENSITIVE_NAMES


class SequentialProcessingCoordinator(BaseCoordinator):
    """Coordinator for sequential multi-aquarium processing.

    Responsibilities:
        - Starting sequential multi-aquarium processing workflows
        - Processing each aquarium in sequence (one complete video pass each)
        - Advancing to the next aquarium when the current one completes
        - Triggering report generation after all aquariums are processed

    Phase 4: All methods moved from ProcessingCoordinator without logic changes.
    """

    def __init__(
        self,
        state_manager: StateManager,
        project_manager: ProjectManager,
        detector_service: DetectorService,
        settings_obj: Settings,
        ui_coordinator: UIScheduler,
        cancel_event: Event,
        recorder_factory: RecorderFactory | None = None,
        event_bus: EventBusV2 | None = None,
        view: Any = None,
        root: Any = None,
    ) -> None:
        super().__init__(state_manager, event_bus)
        self.project_manager = project_manager
        self.detector_service = detector_service
        self.settings = settings_obj
        self.ui_coordinator = ui_coordinator
        self.cancel_event = cancel_event
        self.recorder_factory = recorder_factory
        self.view = view
        self.root = root

        # Sequential context state
        self._sequential_context: dict[str, Any] | None = None

        # Cross-coordinator references (set post-construction)
        self._report_coordinator: Any = None
        self._progress_coordinator: Any = None
        self._video_processing_coordinator: Any = None

        log.info("sequential_processing_coordinator.initialized")

    @property
    def sequential_context(self) -> dict[str, Any] | None:
        """Expose sequential context for cross-coordinator access."""
        return self._sequential_context

    @sequential_context.setter
    def sequential_context(self, value: dict[str, Any] | None) -> None:
        self._sequential_context = value

    # ========================================================================
    # Sequential Processing Entry Point
    # ========================================================================

    def _start_sequential_multi_aquarium_processing(
        self,
        video_path: Path | str,
        multi_zone_data: Any,
        single_video_config: dict | None = None,
    ) -> None:
        """Start sequential multi-aquarium processing (one video pass per aquarium).

        Args:
            video_path: Path to the source video file.
            multi_zone_data: MultiAquariumZoneData with aquarium definitions.
            single_video_config: Optional per-video configuration overrides.
        """
        aquariums = multi_zone_data.aquariums or []
        aq_count = len(aquariums)

        log.info(
            "processing_coordinator.sequential.start",
            video=os.path.basename(video_path),
            aquarium_count=aq_count,
        )

        # Initialize sequential context
        self._sequential_context = {
            "video_path": video_path,
            "multi_zone_data": multi_zone_data,
            "single_video_config": single_video_config,
            "aquariums": aquariums,
            "current_index": 0,
            "total": aq_count,
            "completed": [],
            "failed": [],
        }

        # Start processing the first aquarium
        self._process_next_aquarium_in_sequence()

    def _process_next_aquarium_in_sequence(self) -> None:
        """Process the next aquarium in the sequential workflow.

        Called initially and after each aquarium completes.
        """
        ctx = self._sequential_context
        if not ctx:
            log.warning("processing_coordinator.sequential.no_context")
            return

        idx = ctx["current_index"]
        total = ctx["total"]

        if idx >= total:
            # All aquariums processed
            self._finalize_sequential_processing()
            return

        aquarium = ctx["aquariums"][idx]
        video_path = ctx["video_path"]
        aq_id = getattr(aquarium, "id", idx)
        aq_index_display = (aq_id + 1) if isinstance(aq_id, int) else (idx + 1)

        log.info(
            "processing_coordinator.sequential.next_aquarium",
            index=idx,
            total=total,
            aquarium_id=aq_id,
            video=os.path.basename(video_path),
        )

        self._publish_event(
            UIEvents.UI_SET_STATUS,
            {
                "message": _("Processing aquarium {current}/{total}...").format(
                    current=aq_index_display, total=total
                )
            },
        )

        self._start_single_aquarium_for_sequential(aquarium, ctx)

    def _start_single_aquarium_for_sequential(self, aquarium: Any, ctx: dict[str, Any]) -> None:
        """Start processing a single aquarium in sequential mode.

        Converts aquarium data to standard ZoneData and runs the standard
        single-video processing pipeline.
        """
        from zebtrack.core.detection import ZoneData
        from zebtrack.core.services.worker_model_resolution import resolve_worker_model
        from zebtrack.core.video.processing_worker import (
            ProcessingCallbacks,
            ProcessingContext,
            ProcessingWorker,
        )

        video_path = ctx["video_path"]
        _multi_zone_data = ctx["multi_zone_data"]
        single_video_config = ctx.get("single_video_config")
        aq_id = getattr(aquarium, "id", ctx["current_index"])
        experiment_id = os.path.splitext(os.path.basename(video_path))[0]
        source_video_width = int(getattr(_multi_zone_data, "video_width", 0) or 0)
        source_video_height = int(getattr(_multi_zone_data, "video_height", 0) or 0)
        if source_video_width <= 0 or source_video_height <= 0:
            cap = cv2.VideoCapture(str(video_path))
            try:
                if cap.isOpened():
                    inferred_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                    inferred_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                    if inferred_width > 0 and inferred_height > 0:
                        source_video_width = inferred_width
                        source_video_height = inferred_height
                        if hasattr(_multi_zone_data, "video_width"):
                            _multi_zone_data.video_width = inferred_width
                        if hasattr(_multi_zone_data, "video_height"):
                            _multi_zone_data.video_height = inferred_height
                        self.project_manager.save_multi_aquarium_zone_data(
                            video_path,
                            _multi_zone_data,
                            persist=False,
                        )
                        log.info(
                            "processing_coordinator.sequential.source_dims_backfilled",
                            video=os.path.basename(video_path),
                            source_dimensions=(inferred_width, inferred_height),
                        )
            finally:
                cap.release()

        # Convert aquarium to ZoneData for standard processing
        if hasattr(_multi_zone_data, "to_zone_data"):
            zone_data = _multi_zone_data.to_zone_data(aq_id)
        else:
            zone_data = ZoneData(
                polygon=aquarium.polygon or [],
                roi_polygons=getattr(aquarium, "roi_polygons", []) or [],
                roi_names=getattr(aquarium, "roi_names", []) or [],
                roi_colors=getattr(aquarium, "roi_colors", []) or [],
            )

        zone_metadata = dict(getattr(zone_data, "metadata", {}) or {})
        if source_video_width > 0 and source_video_height > 0:
            zone_metadata["source_video_width"] = source_video_width
            zone_metadata["source_video_height"] = source_video_height
        zone_data.metadata = zone_metadata

        # Resolve results directory for this aquarium
        aq_metadata = {
            "group": getattr(aquarium, "group", ""),
            "group_display_name": getattr(aquarium, "group", ""),
            "subject": getattr(aquarium, "subject_id", ""),
            "day": getattr(aquarium, "day", "1"),
        }
        results_dir = str(
            self.project_manager.resolve_results_directory(
                experiment_id=f"{experiment_id}_aq{aq_id + 1}",
                video_path=video_path,
                metadata=aq_metadata,
            )
        )
        try:
            foreign = self._foreign_aquarium_results(video_path, aq_id, results_dir)
        except OSError as exc:
            # Unreadable folder: this aquarium fails with the reason, and the run
            # goes on (an escaping error never reached the finalizer, which left
            # ``is_processing`` True).
            self._refuse_shared_aquarium_folder(
                aq_id, video_path, results_dir, [], ctx, error=str(exc) or type(exc).__name__
            )
            return
        if foreign:
            self._refuse_shared_aquarium_folder(aq_id, video_path, results_dir, foreign, ctx)
            return
        os.makedirs(results_dir, exist_ok=True)

        # Set up detector zones
        configure_kwargs: dict[str, Any] = {"zones_data": zone_data}
        if source_video_width > 0 and source_video_height > 0:
            configure_kwargs["video_width"] = source_video_width
            configure_kwargs["video_height"] = source_video_height
        self.detector_service.configure_zones(**configure_kwargs)

        # Determine intervals — the display interval is not a second decision,
        # it is the analysis interval. Resolved by the canonical rule so this
        # path cannot drift from the coordinator and the analysis service.
        from zebtrack.core.services.processing_interval_resolver import (
            resolve_processing_intervals,
        )

        project_data = getattr(self.project_manager, "project_data", {}) or {}
        intervals = resolve_processing_intervals(
            config=single_video_config,
            project_data=project_data,
            settings_obj=self.settings,
        )
        analysis_interval = intervals.analysis
        display_interval = intervals.display

        # Build processing context (matches ProcessingContext dataclass fields).
        # CHAVE "path" (não "video_path"): o worker lê ``video_info.get("path")``
        # (processing_worker.py:501) e o handler de conclusão idem. Usar "video_path"
        # fazia o worker receber "" → abrir Path("") == "." → FileNotFoundError
        # "Could not open video: ." e os 2 aquários falhavam (0/2), sem saídas.
        video_info = {
            "path": video_path,
            "experiment_id": f"{experiment_id}_aq{aq_id + 1}",
            "output_dir": results_dir,
            "results_dir": results_dir,
            **aq_metadata,
        }
        worker_settings = self._worker_settings(project_data)
        processing_context = ProcessingContext(
            videos_to_process=[video_info],
            output_base_dir=results_dir,
            cancel_event=self.cancel_event,
            settings=worker_settings,
            single_video_config=single_video_config,
            zone_data={
                "polygon": zone_data.polygon,
                "roi_polygons": zone_data.roi_polygons,
                "roi_names": zone_data.roi_names,
                "roi_colors": zone_data.roi_colors,
                "metadata": zone_data.metadata,
            },
            analysis_interval_frames=analysis_interval,
            display_interval_frames=display_interval,
            model_spec=resolve_worker_model(
                getattr(self.detector_service, "weight_manager", None),
                worker_settings,
                project_data if isinstance(project_data, dict) else None,
            ),
        )

        # Build callbacks
        completion_guard = {"done": False}

        def on_sequential_complete(result: dict) -> None:
            """Handle completion of a single aquarium in sequential mode."""
            if completion_guard["done"]:
                log.debug(
                    "processing_coordinator.sequential.duplicate_completion_ignored",
                    aquarium_id=aq_id,
                )
                return

            completion_guard["done"] = True
            success = result.get("success", True)

            if success:
                ctx["completed"].append(aq_id)
                self._register_sequential_aquarium_output(
                    aq_id, video_path, results_dir, aq_metadata
                )
                log.info(
                    "processing_coordinator.sequential.aquarium_done",
                    aquarium_id=aq_id,
                    success=True,
                )
            else:
                ctx["failed"].append(aq_id)
                log.warning(
                    "processing_coordinator.sequential.aquarium_failed",
                    aquarium_id=aq_id,
                    error=result.get("error", ""),
                )

            # Advance to next aquarium
            ctx["current_index"] += 1

            # Schedule next aquarium on the main thread
            if self.root:
                self.root.after(100, self._process_next_aquarium_in_sequence)
            else:
                self._process_next_aquarium_in_sequence()

        callbacks = ProcessingCallbacks(
            on_started=lambda: log.info(
                "processing_coordinator.sequential.aq_started",
                aquarium=aq_id,
            ),
            on_progress=lambda idx, total, exp_id, frac, msg, stats: None,
            on_frame_processed=lambda frame, dets, fn: None,
            on_video_completed=lambda idx, total, exp_id, success: on_sequential_complete(
                {"success": success}
            ),
            # ProcessingWorker calls on_error(exception, experiment_id): name the
            # video, or the warning cannot say which one failed (#726).
            on_error=lambda exc, exp_id: log.warning(
                "processing_coordinator.sequential.aq_error",
                aquarium=aq_id,
                video=exp_id,
                error=str(exc),
            ),
            on_completed=lambda success, msg, data: on_sequential_complete(
                {"success": success, "error": msg if not success else ""}
            ),
            on_fatal_error=lambda exc, msg, data: on_sequential_complete(
                {"success": False, "error": str(exc)}
            ),
        )

        # Create worker and start processing
        worker = ProcessingWorker(
            context=processing_context,
            callbacks=callbacks,
        )

        # Store reference for cancellation access
        vpc = self._video_processing_coordinator
        if vpc:
            vpc.processing_worker = worker

        thread = worker.start_in_thread()

        if vpc:
            vpc.processing_thread = thread

    def _worker_settings(self, project_data: Any) -> Any:
        """The settings one pass runs with: the session's, under the open project's own.

        The worker reads the ROI rule (whether to record masks), the frame offset and the
        perspective from them, and a project keeps those to itself. The single-animal
        mode stays the session's, where the run already resolved it from the animal
        count. Without a project the session's object is the run's configuration.
        """
        if not self.project_manager.project_path or not isinstance(project_data, dict):
            return self.settings
        settings = build_project_settings_snapshot(self.settings, project_data)
        settings.video_processing.single_animal_per_aquarium = (
            self.settings.video_processing.single_animal_per_aquarium
        )
        return settings

    def _foreign_aquarium_results(
        self, video_path: Path | str, aq_id: int, results_dir: Path | str
    ) -> list[str]:
        """What another video already keeps in this aquarium's folder; empty = free.

        The sequential path writes to the project's ``Grupo/Dia/Sujeito`` folder of
        the aquarium's design (plus ``Tentativa_N`` when the project declares trials,
        TASK-089), and that design comes from the zones, not from the
        video: reused zones (or ``apply_to_all``) send two videos to one folder
        (INVENTORY B7). There, the aquarium report is named by the design
        (``4_Relatorio_<group>_<subject>_Dia<N>``), so the second video silently
        overwrites the first one's. A folder is taken when it holds a trajectory
        that is not this aquarium's own (``3_CoordMovimento_<stem>_aq<N>``), or
        when another registered video records its results there (which also catches
        a homonym of another day, whose trajectory has this same name).

        This video's OWN trajectories are never foreign, whichever aquarium wrote
        them (``3_CoordMovimento_<stem>_aq<any N>``): re-processing the same video
        after swapping two aquariums' subjects, or two aquariums of one video that
        share a design, is not a collision with another video.
        """
        folder = Path(str(results_dir))
        if not folder.is_dir():
            return []
        # The name rule is shared with the removal and relocation paths
        # (core/services/aquarium_folder_ownership.py).
        return foreign_results(
            folder,
            video_path,
            self.project_manager.get_all_videos() or [],
            own=self._own_video_trajectory(video_path),
        )

    def _refuse_shared_aquarium_folder(
        self,
        aq_id: int,
        video_path: Path | str,
        results_dir: Path | str,
        foreign: list[str],
        ctx: dict[str, Any],
        *,
        error: str | None = None,
    ) -> None:
        """Skip an aquarium whose folder belongs to another video, and move on.

        Nothing is written: processing it would overwrite the other video's
        report. The same happens when the folder cannot be read (``error``): it
        cannot be told free. The aquarium counts as failed, and the end-of-run
        summary says why and how to fix it.
        """
        log.warning(
            "processing_coordinator.sequential.shared_aquarium_folder_refused"
            if error is None
            else "processing_coordinator.sequential.aquarium_folder_unreadable",
            aquarium_id=aq_id,
            video=str(video_path),
            results_dir=str(results_dir),
            foreign=foreign,
            error=error,
        )
        ctx["failed"].append(aq_id)
        ctx.setdefault("refused", []).append((aq_id, str(results_dir), list(foreign), error))
        ctx["current_index"] += 1
        if self.root:
            self.root.after(100, self._process_next_aquarium_in_sequence)
        else:
            self._process_next_aquarium_in_sequence()

    @staticmethod
    def _own_video_trajectory(video_path: Path | str) -> re.Pattern[str]:
        """The name of a trajectory THIS video wrote, whichever aquarium:
        ``3_CoordMovimento_<stem>_aq<N>.parquet`` (use with ``fullmatch``)."""
        return own_video_trajectory(video_path, case_insensitive=_CASE_INSENSITIVE_NAMES)

    @staticmethod
    def _own_aquarium_trajectory(
        video_path: Path | str, aq_id: int, results_dir: Path
    ) -> Path | None:
        """This aquarium's trajectory in ``results_dir``, matched by its EXACT name.

        The sequential path writes to the project's ``Grupo/Dia/Sujeito`` folder
        of the aquarium's design (plus ``Tentativa_N`` when the project declares
        trials, TASK-089), and that design comes from the zones, not from
        the video: reused zones send two videos to one folder (INVENTORY B7).
        Taking the first ``3_CoordMovimento*`` listed there registered another
        video's trajectory. The worker names this one
        ``3_CoordMovimento_<stem>_aq<N>.parquet`` (the task's ``experiment_id``);
        any other trajectory in the folder belongs to another video and is
        reported, never taken.
        """
        own_name = f"3_CoordMovimento_{Path(str(video_path)).stem}_aq{aq_id + 1}.parquet"
        try:
            listed = sorted(os.listdir(results_dir))
        except OSError:
            log.warning(
                "processing_coordinator.sequential.results_dir_unreadable",
                results_dir=str(results_dir),
                exc_info=True,
            )
            return None
        # This video's OTHER aquariums share the folder when they share a design:
        # they are not another video (re-review #2).
        own_video = SequentialProcessingCoordinator._own_video_trajectory(video_path)
        others = [
            name
            for name in listed
            if name.startswith("3_CoordMovimento")
            and name.endswith(".parquet")
            and not own_video.fullmatch(name)
        ]
        if others:
            log.warning(
                "processing_coordinator.sequential.shared_aquarium_folder",
                results_dir=str(results_dir),
                aquarium_id=aq_id,
                video=str(video_path),
                other_trajectories=others,
                hint="two videos share this aquarium design; reports named by the "
                "design (4_Relatorio_<group>_<subject>_Dia<N>) overwrite each other here",
            )
        if own_name not in listed:
            log.warning(
                "processing_coordinator.sequential.trajectory_missing",
                results_dir=str(results_dir),
                aquarium_id=aq_id,
                expected=own_name,
            )
            return None
        return Path(results_dir) / own_name

    def _register_sequential_aquarium_output(
        self,
        aq_id: int,
        video_path: Path | str,
        results_dir: Path | str,
        aq_metadata: dict[str, Any],
    ) -> None:
        """Register a completed aquarium's outputs on its video entry.

        No-op (besides the in-memory scan) when the video has no project entry —
        the single-video TEST flow runs without a project on disk.
        """
        results_dir = Path(results_dir) if isinstance(results_dir, str) else results_dir

        entry = self.project_manager.find_video_entry(path=video_path)
        if not entry:
            return

        multi_outputs = entry.setdefault("multi_aquarium_outputs", {})
        aq_key = str(aq_id)
        multi_outputs.setdefault(aq_key, {})
        multi_outputs[aq_key]["results_dir"] = str(results_dir)

        trajectory = self._own_aquarium_trajectory(video_path, aq_id, results_dir)
        if trajectory is not None:
            pf = multi_outputs[aq_key].setdefault("parquet_files", {})
            pf["trajectory"] = str(trajectory)

        # Update metadata
        multi_outputs[aq_key]["group"] = aq_metadata.get("group", "")
        multi_outputs[aq_key]["subject_id"] = aq_metadata.get("subject", "")
        multi_outputs[aq_key]["day"] = aq_metadata.get("day", "1")

        # Vídeo único de teste roda sem projeto em disco; persistir só quando
        # houver projeto (senão ``save_project`` lança e o avanço sequencial
        # morre silenciosamente, engolido pelo callback do worker).
        if self.project_manager.project_path:
            self.project_manager.save_project()

    # ========================================================================
    # Sequential Advancement (from _on_video_completed)
    # ========================================================================

    def _handle_sequential_multi_aquarium(self, video_path: Path | str) -> bool:
        """Check and advance sequential multi-aquarium processing.

        Called from _on_video_completed to check if we need to advance
        to the next aquarium in a sequential workflow.

        Returns:
            True if sequential processing was active and handled the event.
        """
        ctx = self._sequential_context
        if not ctx:
            return False

        if ctx.get("video_path") != video_path:
            return False

        # The on_sequential_complete callback handles advancement
        # This method is for the case where _on_video_completed is called
        # by the batch processing path
        return True

    def _handle_sequential_single_video_start(
        self, video_path: Path | str, multi_zone_data: Any, single_video_config: dict | None
    ) -> bool:
        """Handle starting sequential processing for a single video.

        Called from start_single_video_processing when the video has
        multi-aquarium data with sequential_processing=True.

        Returns:
            True if sequential processing was started.
        """
        if not multi_zone_data or not getattr(multi_zone_data, "sequential_processing", False):
            return False

        log.info(
            "processing_coordinator.sequential.single_video_start",
            video=os.path.basename(video_path),
        )

        self._start_sequential_multi_aquarium_processing(
            video_path, multi_zone_data, single_video_config
        )
        return True

    # ========================================================================
    # Finalization
    # ========================================================================

    def _finalize_sequential_processing(self) -> None:
        """Finalize sequential multi-aquarium processing.

        Generates reports for all aquariums and shows completion summary.
        """
        ctx = self._sequential_context
        if not ctx:
            return

        video_path = ctx["video_path"]
        completed = ctx.get("completed", [])
        failed = ctx.get("failed", [])

        log.info(
            "processing_coordinator.sequential.finalized",
            video=os.path.basename(video_path),
            completed=len(completed),
            failed=len(failed),
        )

        # Reset state
        self.state_manager.update_processing_state(
            source="processing_coordinator.sequential.finalized",
            is_processing=False,
            current_video=None,
        )

        if self.view and self.root:

            def _cleanup_ui() -> None:
                if self.view:
                    self.ui_coordinator.update_view(self.view, "stop_analysis_view_mode")
                    self.ui_coordinator.hide_progress_bar(self.view)

            self.root.after(0, _cleanup_ui)

        # Generate reports if report coordinator is available
        if self._report_coordinator:
            try:
                self._report_coordinator.generate_project_reports([video_path])
            except Exception:  # except Exception justified: non-critical post-processing reports
                log.warning(
                    "processing_coordinator.sequential.report_generation.suppressed",
                    exc_info=True,
                )

        # Show summary
        total = len(completed) + len(failed)
        msg = _("Sequential processing finished: {done}/{total} aquariums.").format(
            done=len(completed), total=total
        )
        if failed:
            # Aquarium ids are 0-based; the user reads "Aquarium 1", as below.
            names = ", ".join(str(f + 1) if isinstance(f, int) else str(f) for f in failed)
            msg += _("\n\n❌ Failures: {names}").format(names=names)
        for aq_id, folder, foreign, error in ctx.get("refused", []):
            if error is not None:
                msg += _(
                    "\n\nAquarium {number} was not processed: its folder could not be "
                    "read ({error}):\n{folder}"
                ).format(number=aq_id + 1, error=error, folder=folder)
                continue
            msg += _(
                "\n\nAquarium {number} was not processed: its folder already holds the "
                "results of another video ({others}):\n{folder}\nTwo videos with the same "
                "group, day and subject would overwrite each other's report there. Give "
                "this aquarium its own group, day or subject in the zones, or process the "
                "video in parallel mode."
            ).format(number=aq_id + 1, others=", ".join(foreign), folder=folder)

        self._publish_event(
            UIEvents.UI_SHOW_INFO if not failed else UIEvents.UI_SHOW_WARNING,
            {"title": "Processamento Sequencial", "message": msg},
        )
        self._publish_event(
            UIEvents.UI_REFRESH_PROJECT_VIEWS, payloads.ProjectViewsRefreshRequestedPayload()
        )

        # Clear context
        self._sequential_context = None
