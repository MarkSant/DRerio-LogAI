"""Progress tracking coordinator for video processing lifecycle.

Phase 4: Extracted from ProcessingCoordinator.
Handles batch context management, processing lifecycle callbacks
(started, progress, error, fatal_error, complete), cancellation,
and progress callback factories.

Estimated size: ~480 lines (target <800).
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from zebtrack.coordinators.base_coordinator import BaseCoordinator
from zebtrack.core.services import trial_policy
from zebtrack.i18n import _
from zebtrack.ui import payloads
from zebtrack.ui.event_bus_v2 import UIEvents

if TYPE_CHECKING:
    from threading import Event

    from zebtrack.core.state_manager import StateManager
    from zebtrack.core.ui_scheduler import UIScheduler
    from zebtrack.settings import Settings
    from zebtrack.ui.event_bus_v2 import EventBusV2

log = structlog.get_logger()


class ProgressTrackingCoordinator(BaseCoordinator):
    """Coordinator for processing progress lifecycle and batch context.

    Responsibilities:
        - Batch context management (init, update, finalize, dialog suppression)
        - Processing lifecycle callbacks (started, progress, frame_processed,
          error, fatal_error, complete)
        - Progress callback factory (make_progress_callback)
        - Processing cancellation

    Phase 4: All methods moved from ProcessingCoordinator without logic changes.
    """

    #: How long ``cancel_processing`` waits for the monitor thread to wind down.
    #: Bounded because this runs on the Tk main thread — the worker may be
    #: mid-inference on a frame, and a freeze reads as a crash to the operator.
    WORKER_CANCEL_TIMEOUT_S = 2.0

    def __init__(
        self,
        state_manager: StateManager,
        settings_obj: Settings,
        ui_coordinator: UIScheduler,
        cancel_event: Event,
        event_bus: EventBusV2 | None = None,
        # UI components (gradually being removed)
        view: Any = None,
        root: Any = None,
    ) -> None:
        super().__init__(state_manager, event_bus)
        self.settings = settings_obj
        self.ui_coordinator = ui_coordinator
        self.cancel_event = cancel_event
        self.view = view
        self.root = root

        # Batch processing context - suppresses per-video dialogs during batch
        self._batch_context: dict | None = None
        # Two threads change it: reports end on the completion thread while the
        # monitor thread counts worker errors.
        self._batch_lock = threading.Lock()

        # Cross-coordinator references (set post-construction)
        self._video_processing_coordinator: Any = None

        # Batch video list and current index — set by _on_started_wrapper,
        # used to re-publish metadata when the worker switches to the next video.
        self._batch_videos: list[dict] = []
        self._current_video_idx: int = -1

        log.info("progress_tracking_coordinator.initialized")

    # ========================================================================
    # Batch Context Management
    # ========================================================================

    def _is_batch_processing(self) -> bool:
        """Return True if we are inside a batch‑processing workflow."""
        return self._batch_context is not None

    @staticmethod
    def _batch_video_key(video_path: Path | str) -> str:
        """A video's identity inside the batch: its path, never its name."""
        return os.path.normcase(os.path.normpath(str(video_path)))

    def _init_batch_context(
        self, total_videos: int, video_paths: Iterable[Path | str | None] | None = None
    ) -> None:
        """Initialize batch processing context to suppress per-video dialogs.

        With ``video_paths`` the batch is counted in VIDEOS: the aquariums of one
        video processed in sequence are several tasks of the same path.
        """
        videos = {self._batch_video_key(path) for path in video_paths or () if path}
        total = len(videos) or total_videos
        with self._batch_lock:
            self._batch_context = {
                "total": total,
                "completed": 0,
                "failed": 0,
                "skipped": 0,
                "errors": [],
                "videos": videos,
                "failed_videos": set(),
                "start_time": time.time(),
            }
        log.info("processing_coordinator.batch_context.initialized", total=total)

    def record_batch_failure(self, video_path: Path | str, reason: str) -> bool:
        """Count ``video_path`` as failed in the running batch and keep the reason.

        A video fails once however many of its steps failed (worker, summary,
        report); each distinct reason is listed. Returns ``False`` when no batch
        is running or the video is not part of it: the caller then tells the user
        itself.
        """
        key = self._batch_video_key(video_path)
        with self._batch_lock:
            ctx = self._batch_context
            if ctx is None or (ctx["videos"] and key not in ctx["videos"]):
                return False
            if key not in ctx["failed_videos"]:
                ctx["failed_videos"].add(key)
                ctx["failed"] += 1
            if reason not in ctx["errors"]:
                ctx["errors"].append(reason)
        log.warning("processing_coordinator.batch_video_failed", video=key, reason=reason)
        return True

    def _update_batch_context(
        self,
        *,
        completed: bool = False,
        failed: bool = False,
        skipped: bool = False,
        error_msg: str | None = None,
    ) -> None:
        """Update batch context counters."""
        with self._batch_lock:
            if not self._batch_context:
                return

            if completed:
                self._batch_context["completed"] += 1
            if failed:
                self._batch_context["failed"] += 1
            if skipped:
                self._batch_context["skipped"] += 1
            if error_msg:
                self._batch_context.setdefault("errors", []).append(error_msg)

    def _finalize_batch_context(self) -> dict | None:
        """Finalize and return batch context, then clear it."""
        with self._batch_lock:
            ctx = self._batch_context
            self._batch_context = None
        if ctx:
            ctx["elapsed"] = time.time() - ctx.get("start_time", time.time())
            log.info(
                "processing_coordinator.batch_context.finalized",
                completed=ctx["completed"],
                failed=ctx["failed"],
                skipped=ctx["skipped"],
                elapsed=f"{ctx['elapsed']:.1f}s",
            )
        return ctx

    # ========================================================================
    # Active processing count (card "Processando" ao vivo)
    # ========================================================================

    @staticmethod
    def _aquarium_count_for_task(task: dict | None) -> int:
        """Nº de aquários processados SIMULTANEAMENTE nesta tarefa.

        Multi-aquário **paralelo** (não explodido) processa todos os aquários
        numa única passada → ``N``. Tarefas **sequenciais** já chegam explodidas
        em 1-aquário (``is_multi_aquarium=False``) e vídeos comuns/multi-sujeito
        contam ``1`` (a unidade é o aquário/vídeo).
        """
        if not task:
            return 1
        if task.get("is_multi_aquarium"):
            zone_data = task.get("zone_data") or {}
            aquariums = zone_data.get("aquariums") or []
            if aquariums:
                return len(aquariums)
        return 1

    def _current_task(self) -> dict | None:
        """Tarefa em execução agora (a partir de ``_batch_videos``/idx)."""
        idx = self._current_video_idx if self._current_video_idx >= 0 else 0
        if 0 <= idx < len(self._batch_videos):
            return self._batch_videos[idx]
        return None

    def _emit_processing_count_event(self, count: int) -> None:
        """Publica só o evento de UI do card "Processando" (sem mexer no estado).

        Use quando ``active_processing_count`` já foi atualizado junto de outra
        mudança de processing-state no MESMO ``update_processing_state`` — assim
        os observers veem um único snapshot coerente e a UI ainda recebe o card.
        """
        self._publish_event(
            UIEvents.UI_UPDATE_PROCESSING_COUNT,
            payloads.ProcessingCountPayload(count=count),
        )

    def _publish_active_processing_count(self, count: int) -> None:
        """Atualiza o estado (campo único) e emite o evento para os cards.

        Use apenas quando ``active_processing_count`` é a ÚNICA mudança de
        processing-state na transição (ex.: troca de tarefa). Em transições que
        já alteram ``is_processing``/etc., inclua ``active_processing_count`` no
        mesmo ``update_processing_state`` e chame ``_emit_processing_count_event``.
        """
        self.state_manager.update_processing_state(
            source="processing_coordinator.active_processing_count",
            active_processing_count=count,
        )
        self._emit_processing_count_event(count)

    def _refresh_active_processing_count(self) -> None:
        """Recalcula o contador a partir da tarefa corrente e publica."""
        self._publish_active_processing_count(self._aquarium_count_for_task(self._current_task()))

    # ========================================================================
    # Processing Lifecycle Callbacks
    # ========================================================================

    def _on_processing_started(self, video_path: Path | str) -> None:
        """Handle processing start event (callback from ProcessingWorker)."""
        video_path_str = str(video_path)
        video_name = os.path.basename(video_path_str)
        log.info("processing_coordinator.processing_started", video=video_name)

        # Card "Processando" ao vivo: nº de aquários da 1ª tarefa do lote.
        # Folded no MESMO update_processing_state para os observers verem um
        # snapshot coerente (is_processing=True já com a contagem correta).
        active_count = self._aquarium_count_for_task(self._current_task())
        self.state_manager.update_processing_state(
            source="processing_coordinator._on_processing_started",
            is_processing=True,
            current_video=video_path,
            active_processing_count=active_count,
        )
        self._emit_processing_count_event(active_count)

        if self.view and self.root:
            self.root.after(
                0,
                lambda: self._update_ui_for_processing_start(video_name, video_path_str),
            )

    def _update_ui_for_processing_start(
        self, video_name: str, video_path: Path | str | None = None
    ) -> None:
        """Update UI when processing starts (must run on main thread).

        Only calls ``start_analysis_view_mode`` when the analysis view is not
        already active.  This avoids a redundant metadata reset that would
        erase values previously set (e.g. by ``activate_analysis_view_mode``
        or by the worker-thread metadata publish).

        The metadata publish at the end always runs regardless, so values are
        authoritative even when the view mode initialisation is skipped.
        """
        if self.view:
            analysis_controller = getattr(self.view, "analysis_view_controller", None)
            already_active = getattr(self.view, "analysis_active", False)

            # A run without windows announces none, and one that starts right after
            # another keeps the view active: the last run's badge has to go here.
            display = getattr(self.view, "analysis_display_widget", None)
            if display is not None:
                display.clear_window_state()

            if not already_active:
                # Initialise analysis view (includes metadata defaults reset).
                if analysis_controller and hasattr(analysis_controller, "start_analysis_view_mode"):
                    analysis_controller.start_analysis_view_mode()
                else:
                    start_fn = getattr(self.view, "start_analysis_view_mode", None)
                    if start_fn and callable(start_fn):
                        start_fn()

            status_text = _("Processing: {name}").format(name=video_name)
            self.ui_coordinator.set_status(self.view, status_text)

            if analysis_controller and hasattr(analysis_controller, "update_analysis_progress"):
                analysis_controller.update_analysis_progress(0.0, status_text=status_text)

            # Always publish metadata — this is the authoritative source for
            # the first video and acts as a safety net for subsequent ones.
            self._publish_analysis_metadata_for_video(video_path)

    def _publish_analysis_metadata_for_video(self, video_path: Path | str | None) -> None:
        """Publish analysis metadata after view mode initialization.

        This must run after `start_analysis_view_mode` so defaults are not kept.
        Fallback chain:
        1. Per-video metadata from video entry
        2. Top-level keys on the video entry (group, day, subject)
        3. Project-level metadata (last_selected_group, last_selected_day, subjects_per_group)
        """
        if not video_path:
            log.debug("publish_analysis_metadata.skipped.no_video_path")
            return

        vpc = self._video_processing_coordinator
        project_manager = getattr(vpc, "project_manager", None) if vpc else None
        if project_manager is None or not hasattr(project_manager, "find_video_entry"):
            log.debug("publish_analysis_metadata.skipped.no_project_manager")
            return

        entry = project_manager.find_video_entry(path=video_path)
        log.info(
            "publish_analysis_metadata.video_entry_lookup",
            video_path=str(video_path)[-60:],
            entry_found=entry is not None,
            entry_metadata=dict(entry.get("metadata") or {}) if entry else None,
            entry_top_keys={
                k: entry.get(k) for k in ("group", "group_display_name", "day", "subject")
            }
            if entry
            else None,
        )
        combined: dict = {}
        if entry:
            combined.update(dict(entry.get("metadata") or {}))
            for key in ("group", "group_display_name", "day", "subject"):
                value = entry.get(key)
                if value not in (None, "") and key not in combined:
                    combined[key] = value

        # Fallback: project-level metadata from wizard when per-video metadata
        # is missing (e.g. unmatched filename patterns, or a project whose
        # design was never detected).
        project_data = getattr(project_manager, "project_data", None) or {}
        if not combined.get("group"):
            last_group = project_data.get("last_selected_group")
            if last_group:
                combined.setdefault("group", last_group)
                combined.setdefault("group_display_name", last_group)
            else:
                groups = project_data.get("groups") or []
                if groups:
                    combined.setdefault("group", groups[0])
                    combined.setdefault("group_display_name", groups[0])

        if not combined.get("day"):
            last_day = project_data.get("last_selected_day")
            if last_day is not None:
                combined.setdefault("day", last_day)

        if not combined.get("subject"):
            subjects_per_group = project_data.get("subjects_per_group")
            if subjects_per_group is not None:
                try:
                    combined.setdefault("subject", int(subjects_per_group))
                except (TypeError, ValueError):
                    pass

        # The trial to SHOW: absent unless the project has trials (ADR-015), even when
        # the entry still stores one. A video the project does not know has none: the
        # default trial 1 would be a trial nobody declared.
        trial_policy.set_trial(
            {"metadata": combined},
            trial_policy.resolve_entry_trial(entry, project_data) if entry else None,
        )

        log.info(
            "publish_analysis_metadata.fallback_result",
            combined_keys=list(combined.keys()),
            combined=combined,
            project_groups=project_data.get("groups"),
            project_last_group=project_data.get("last_selected_group"),
            project_last_day=project_data.get("last_selected_day"),
            project_subjects_per_group=project_data.get("subjects_per_group"),
        )

        if combined:
            self._publish_event(
                UIEvents.UI_UPDATE_ANALYSIS_METADATA,
                payloads.AnalysisMetadataPayload(metadata=combined),
            )
        else:
            log.warning("publish_analysis_metadata.no_metadata_to_publish")

    def _on_processing_progress(self, progress_data: dict) -> None:
        """Handle processing progress updates (callback from ProcessingWorker)."""
        total = progress_data.get("total_frames", 0)
        processed = progress_data.get("processed_frames", progress_data.get("current_frame", 0))
        # The detections shown are the analysis window's, when the video has one.
        detected = progress_data.get(
            "window_detected_frames", progress_data.get("detected_frames", 0)
        )
        fraction = progress_data.get("fraction", -1)

        # Detect video index change to re-publish metadata for the new video.
        idx = progress_data.get("idx")
        if idx is not None and idx != self._current_video_idx:
            self._current_video_idx = idx
            # Lote sequencial: ao trocar de tarefa, re-emite a contagem da nova
            # (cada aquário explodido = 1; multi-aquário paralelo mantém N).
            self._refresh_active_processing_count()
            if 0 <= idx < len(self._batch_videos):
                new_video_path = self._batch_videos[idx].get("path")
                if new_video_path and self.root:
                    self.root.after(
                        0,
                        lambda vp=new_video_path: self._publish_analysis_metadata_for_video(vp),
                    )

        # Thread-safe state update
        self.state_manager.update_processing_state(
            source="controller.processing_progress",
            current_frame=processed,
            total_frames=total,
        )

        self._publish_event(
            UIEvents.UI_UPDATE_PROCESSING_STATS,
            payloads.ProcessingStatsWrapperPayload(stats=progress_data),
        )

        if total > 0 and self.view and self.root:
            # Use worker's pre-computed fraction (frame_num / total_frames);
            # fall back to processed/total only if fraction is unavailable.
            if fraction >= 0:
                progress_fraction = float(fraction)
            else:
                progress_fraction = processed / total

            self._publish_event(
                UIEvents.UI_UPDATE_ANALYSIS_TASK_STATUS,
                payloads.AnalysisTaskStatusPayload(
                    index=progress_data.get("idx"),
                    total=progress_data.get("total_videos"),
                    experiment_id=progress_data.get("exp_id"),
                    step=_("Processing frames: {done}/{total}").format(done=processed, total=total),
                    progress_fraction=progress_fraction,
                ),
            )

            self.root.after(
                0,
                lambda: self._update_ui_progress(progress_fraction, processed, total, detected),
            )
        elif total == 0:
            log.debug(
                "progress_tracking.skipped_ui_update",
                total_frames=total,
                has_view=bool(self.view),
                has_root=bool(self.root),
                fraction=fraction,
                progress_keys=list(progress_data.keys()),
            )

    def _on_window_state(self, state: dict) -> None:
        """Publish where the shown video is in its analysis window (display only).

        ``root.after`` keeps it behind the metadata of the same video, which is
        also scheduled from this thread, and on the Tk thread the payload
        promises.
        """
        if not self.root:
            return
        payload = payloads.AnalysisWindowStatePayload(
            source="video",
            state=str(state.get("state") or ""),
            t_s=state.get("t_s"),
            frame=state.get("frame"),
            reason=state.get("reason"),
            start_t_s=state.get("start_t_s"),
            start_frame=state.get("start_frame"),
            on_start_not_met=state.get("on_start_not_met"),
            on_stop=state.get("on_stop"),
            experiment_id=state.get("experiment_id"),
            aquarium_id=state.get("aquarium_id"),
            video_index=state.get("index"),
        )
        self.root.after(
            0, lambda: self._publish_event(UIEvents.ANALYSIS_WINDOW_STATE_CHANGED, payload)
        )

    def _update_ui_progress(
        self, fraction: float, processed: int, total: int, detected: int
    ) -> None:
        """Update progress bar and status (must run on main thread).

        Args:
            fraction: Progress as 0.0-1.0 float (matches UIScheduler/AnalysisDisplay contract).
            processed: Number of detector-analyzed frames.
            total: Total video frames.
            detected: Number of frames with detections.
        """
        if self.view:
            pct = int(fraction * 100)
            status_text = _(
                "Processing: {done}/{total} frames ({pct}%) - {detected} detections"
            ).format(done=processed, total=total, pct=pct, detected=detected)
            self.ui_coordinator.update_progress(self.view, fraction)
            self.ui_coordinator.set_status(self.view, status_text)

            analysis_controller = getattr(self.view, "analysis_view_controller", None)
            if analysis_controller and hasattr(analysis_controller, "update_analysis_progress"):
                analysis_controller.update_analysis_progress(fraction, status_text=status_text)

    def _on_frame_processed(self, frame_data: dict) -> None:
        """Handle per-frame processing updates for real-time overlay."""
        if not self.view or not self.root:
            return

        detections = frame_data.get("detections", [])
        frame = frame_data.get("frame")
        class_roles = frame_data.get("class_roles")

        if frame is not None:
            self.root.after(
                0,
                lambda f=frame, d=detections, r=class_roles: (
                    self._update_frame_display(f, d, class_roles=r)
                ),
            )

    def _update_frame_display(
        self,
        frame: Any,
        detections: list,
        class_roles: Mapping[int, str] | None = None,
    ) -> None:
        """Update frame display with detections overlay (must run on main thread).

        ``class_roles`` is the map the worker's detector resolved (#645); ``None``
        lets the canvas fall back to the map the UI resolved for the project.
        """
        if not self.view:
            return
        try:
            canvas_manager = getattr(self.view, "canvas_manager", None)
            if canvas_manager and hasattr(canvas_manager, "update_video_frame"):
                canvas_manager.update_video_frame(frame, detections, class_roles=class_roles)
        except Exception:  # except Exception justified: Tkinter canvas + getattr fallible
            log.debug("progress_tracking.frame_display.suppressed", exc_info=True)

    def _on_processing_error(self, error_data: dict) -> None:
        """Handle non-fatal processing errors.

        These errors are recoverable and processing continues.
        """
        error_msg = error_data.get("error", _("Unknown error"))
        video = error_data.get("video_path", "")
        log.warning(
            "processing_coordinator.processing_error",
            error=error_msg,
            video=os.path.basename(video) if video else "unknown",
        )

        name = error_data.get("experiment_id") or os.path.basename(video)
        if video and self.record_batch_failure(video, f"{name}: {error_msg}"):
            return
        if self._is_batch_processing():
            self._update_batch_context(failed=True, error_msg=error_msg)
        else:
            self._publish_event(
                UIEvents.UI_SHOW_WARNING,
                payloads.MessagePayload(title=_("Processing Error"), message=error_msg),
            )

    def _on_processing_fatal_error(self, error_data: dict) -> None:
        """Handle fatal processing errors that require stopping."""
        error_msg = error_data.get("error", _("Unknown fatal error"))
        video = error_data.get("video_path", "")
        log.error(
            "processing_coordinator.processing_fatal_error",
            error=error_msg,
            video=os.path.basename(video) if video else "unknown",
        )
        # The run stops here: a batch it belonged to will not finish either.
        self._finalize_batch_context()

        # Reset processing state (zera o card "Processando" ao vivo) num único
        # update para não expor snapshot incoerente (is_processing=False + count>0).
        self.state_manager.update_processing_state(
            source="processing_coordinator._on_processing_fatal_error",
            is_processing=False,
            current_video=None,
            active_processing_count=0,
        )
        self._emit_processing_count_event(0)

        if self.view and self.root:
            self.root.after(0, lambda: self._update_ui_for_processing_stop())

        self._publish_event(
            UIEvents.UI_SHOW_ERROR,
            payloads.MessagePayload(title=_("Fatal Error"), message=error_msg),
        )

    def _update_ui_for_processing_stop(self) -> None:
        """Reset UI after processing stops (must run on main thread)."""
        if self.view:
            self.ui_coordinator.update_view(self.view, "stop_analysis_view_mode")
            self.ui_coordinator.hide_progress_bar(self.view)
            self.ui_coordinator.set_status(self.view, _("Ready."))

    def _finalize_progress_and_stop(self) -> None:
        """Set progress to 100%, brief pause, then reset UI (runs on main thread)."""
        if self.view:
            self.ui_coordinator.update_progress(self.view, 1.0)
            self.ui_coordinator.set_status(self.view, _("Finalizing..."))
        # Small delay so user sees 100% before the bar disappears
        if self.root:
            self.root.after(500, self._stop_view_unless_restarted)

    def _stop_view_unless_restarted(self) -> None:
        """Close the finished run's view, unless a new run took it in the meantime.

        The pause above is long enough for another run to start; closing then
        would hide that run's frames for good (``analysis_active`` stays off).
        """
        if self.state_manager.get_processing_state().is_processing is True:
            log.info("processing_coordinator.delayed_stop_skipped", reason="new_run_active")
            return
        self._update_ui_for_processing_stop()

    def _on_processing_complete(self, result_data: dict) -> None:
        """Handle processing completion for a single video or batch.

        Args:
            result_data: Dict with keys like 'videos_to_process', 'success',
                         'output_dir', 'on_completed_callback'
        """
        videos_to_process = result_data.get("videos_to_process", [])
        video_path = ""
        if videos_to_process and len(videos_to_process) == 1:
            video_path = videos_to_process[0].get("path", "")
        success = result_data.get("success", True)
        output_dir = result_data.get("output_dir", "")

        log.info(
            "processing_coordinator.processing_complete",
            video=os.path.basename(video_path) if video_path else "batch",
            success=success,
            output_dir=output_dir,
        )

        # Reset processing state (zera o card "Processando" ao vivo) num único
        # update para não expor snapshot incoerente (is_processing=False + count>0).
        self.state_manager.update_processing_state(
            source="processing_coordinator._on_processing_complete",
            is_processing=False,
            current_video=None,
            active_processing_count=0,
        )
        self._emit_processing_count_event(0)

        # Ensure progress bar shows 100% before hiding it
        if self.view and self.root:
            self.root.after(0, lambda: self._finalize_progress_and_stop())

        # Handle batch context. One worker runs every video of the batch and
        # completes ONCE, so this is its end whatever the count: each video that
        # reported no error was finished. ``success`` is False only on a cancel.
        with self._batch_lock:
            batch = self._batch_context
            if batch is not None and success:
                batch["completed"] = max(0, batch["total"] - batch["failed"] - batch["skipped"])
        if batch is not None:
            final_ctx = self._finalize_batch_context()
            if success:
                self._show_batch_summary(final_ctx)
        else:
            # Single video completion
            if success:
                msg = _("Processing finished successfully.")
                if output_dir:
                    msg += _("\nResults in: {directory}").format(directory=output_dir)
                self._publish_event(
                    UIEvents.UI_SHOW_INFO,
                    payloads.MessagePayload(
                        title=_("Finished"),
                        message=msg,
                    ),
                )

        self._publish_event(
            UIEvents.UI_REFRESH_PROJECT_VIEWS,
            payloads.ProjectViewsRefreshRequestedPayload(),
        )

        # Invoke caller-provided completion callback (e.g. wizard post-processing)
        on_completed_callback = result_data.get("on_completed_callback")
        if callable(on_completed_callback):
            try:
                on_completed_callback()
            except Exception:
                log.error(
                    "processing_coordinator.on_completed_callback_failed",
                    exc_info=True,
                )

    def _show_batch_summary(self, ctx: dict | None) -> None:
        """Show summary dialog after batch processing finishes."""
        if not ctx:
            return

        completed = ctx.get("completed", 0)
        failed = ctx.get("failed", 0)
        skipped = ctx.get("skipped", 0)
        elapsed = ctx.get("elapsed", 0)
        errors = ctx.get("errors", [])

        msg_parts = [_("Batch processing finished in {seconds}s.").format(seconds=f"{elapsed:.0f}")]
        msg_parts.append(_("\n✅ Finished: {count}").format(count=completed))
        if failed:
            msg_parts.append(_("❌ Failures: {count}").format(count=failed))
        if skipped:
            msg_parts.append(_("⏭️ Skipped: {count}").format(count=skipped))
        if errors:
            msg_parts.append(_("\nErrors:"))
            for err in errors[:5]:
                msg_parts.append(f"  • {err}")
            if len(errors) > 5:
                msg_parts.append(_("  ... (+{count} errors)").format(count=len(errors) - 5))

        event_name = UIEvents.UI_SHOW_WARNING if failed else UIEvents.UI_SHOW_INFO
        self._publish_event(
            event_name,
            payloads.MessagePayload(
                title=_("Batch Processing"),
                message="\n".join(msg_parts),
            ),
        )

    # ========================================================================
    # Cancellation
    # ========================================================================

    def cancel_processing(self) -> None:
        """Request cancellation of the current processing operation."""
        log.info("processing_coordinator.cancel_requested")

        if self.cancel_event:
            self.cancel_event.set()

        # A cancelled batch never reaches its last video, so nothing else would
        # close its context: the next run (a single video, say) was then read as
        # part of the old batch, with no completion message and a summary
        # waiting for the stale total.
        self._finalize_batch_context()

        # ``cancel``, not ``stop``: ProcessingWorker has never had a ``stop``,
        # so the ``hasattr`` guard silently skipped this every single time and
        # the intended join/terminate never happened. The run still stopped —
        # the monitor loop forwards ``cancel_event`` to the worker process — but
        # nobody waited for it, so the cancel returned while the process was
        # still writing. The wait is bounded, and it runs on a daemon thread:
        # this method is the Cancel button's handler, so waiting here froze the
        # window for up to the timeout before even showing "Cancelling..."
        # (audit A6-11).
        vpc = self._video_processing_coordinator
        if vpc:
            worker = getattr(vpc, "processing_worker", None)
            if worker is not None and hasattr(worker, "cancel"):
                self._cancel_thread = threading.Thread(
                    target=worker.cancel,
                    kwargs={"timeout": self.WORKER_CANCEL_TIMEOUT_S},
                    name="processing-cancel-wait",
                    daemon=True,
                )
                self._cancel_thread.start()

        self.state_manager.update_processing_state(
            source="processing_coordinator.cancel_processing",
            cancel_requested=True,
        )

        if self.view and self.root:
            self.root.after(0, lambda: self._update_ui_for_cancel())

    def _update_ui_for_cancel(self) -> None:
        """Update UI for cancellation (must run on main thread)."""
        if self.view:
            self.ui_coordinator.set_status(self.view, _("Cancelling processing..."))

    # ========================================================================
    # Progress Callback Factory
    # ========================================================================

    def make_progress_callback(
        self,
        total_frames: int,
        *,
        video_name: str = "",
        start_time: float | None = None,
    ) -> Any:
        """Create a progress callback function for a processing operation.

        Args:
            total_frames: Total number of frames to process
            video_name: Name of the video being processed
            start_time: Start time for ETA calculation

        Returns:
            A callable that accepts (processed_frames, detected_frames) and updates UI
        """
        _start_time = start_time or time.time()
        _video_name = video_name or _("video")

        def progress_callback(processed_frames: int, detected_frames: int = 0) -> None:
            if total_frames <= 0:
                return

            pct = int((processed_frames / total_frames) * 100)
            elapsed = time.time() - _start_time

            # Calculate ETA
            eta_str = ""
            if processed_frames > 0 and elapsed > 1.0:
                fps = processed_frames / elapsed
                remaining = total_frames - processed_frames
                if fps > 0:
                    eta_seconds = remaining / fps
                    if eta_seconds < 60:
                        eta_str = f" | ETA: {eta_seconds:.0f}s"
                    else:
                        eta_str = f" | ETA: {eta_seconds / 60:.1f}min"

            status_msg = _(
                "Processing {name}: {done}/{total} ({pct}%) - {detected} detections{eta}"
            ).format(
                name=_video_name,
                done=processed_frames,
                total=total_frames,
                pct=pct,
                detected=detected_frames,
                eta=eta_str,
            )

            self._on_processing_progress(
                {
                    "total_frames": total_frames,
                    "processed_frames": processed_frames,
                    "detected_frames": detected_frames,
                    "start_time": _start_time,
                }
            )

            # Also update status text
            if self.view and self.root:
                self.root.after(
                    0,
                    lambda msg=status_msg: (
                        self.ui_coordinator.set_status(self.view, msg) if self.view else None
                    ),
                )

        return progress_callback
