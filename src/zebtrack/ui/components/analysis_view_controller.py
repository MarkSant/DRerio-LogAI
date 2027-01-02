"""Analysis view controller — manages analysis tab state, overlays, and mode switching.

Extracted from ApplicationGUI (Phase 4.4) to isolate analysis-related
UI orchestration: view toggling, progress tracking, detection overlay,
processing mode sync, and track selector state.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from zebtrack.core.services import live_trial, trial_policy
from zebtrack.core.video.processing_mode import ProcessingMode, ProcessingReport
from zebtrack.i18n import _
from zebtrack.ui.sentinels import all_tracks_label

if TYPE_CHECKING:
    from tkinter import StringVar, ttk

    from zebtrack.ui.components.analysis_display import AnalysisDisplayWidget
    from zebtrack.ui.components.canvas_manager import CanvasManager
    from zebtrack.ui.components.state_synchronizer import StateSynchronizer
    from zebtrack.ui.components.validation_manager import ValidationManager
    from zebtrack.ui.components.widget_factory import WidgetFactory

log = structlog.get_logger()

#: The fields that say whose metadata a payload is; the trial belongs to them.
_IDENTITY_KEYS = ("subject", "subject_id", "experiment_id")


def merge_live_metadata(previous: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """``candidate`` over the last live payload, keeping what a partial one omits.

    The trial is the exception: "no trial" is carried by its ABSENCE, so a payload
    that names its animal or session also decides the trial. Keeping the previous one
    would show the last session's trial on a session that has none.
    """
    merged = dict(previous)
    for key, value in candidate.items():
        if value not in (None, "", "None"):
            merged[key] = value
    if any(candidate.get(key) not in (None, "", "None") for key in _IDENTITY_KEYS):
        trial_policy.set_trial({"metadata": merged}, live_trial.session_trial(candidate))
    return merged


class AnalysisViewController:
    """Orchestrates the analysis tab lifecycle: start/stop, overlays, mode sync.

    This class does **not** own any Tk widgets directly.  It reads and writes
    to widget references held on the host ``ApplicationGUI`` instance (via the
    ``gui`` back-reference passed at construction time).

    Attributes:
        gui: Back-reference to the parent ``ApplicationGUI``.
    """

    def __init__(self, gui: Any) -> None:
        self.gui = gui
        self._last_live_analysis_metadata: dict[str, Any] = {}

    # ------------------------------------------------------------------
    # Convenience accessors (reduce ``self.gui.`` noise)
    # ------------------------------------------------------------------

    @property
    def _notebook(self) -> ttk.Notebook | None:
        return self.gui.notebook

    @property
    def _analysis_tab_frame(self) -> ttk.Frame | None:
        return self.gui.analysis_tab_frame

    @property
    def _zone_tab_frame(self) -> ttk.Frame | None:
        return self.gui.zone_tab_frame

    @property
    def _analysis_display(self) -> AnalysisDisplayWidget | None:
        return self.gui.analysis_display_widget

    @property
    def _canvas_manager(self) -> CanvasManager:
        return self.gui.canvas_manager

    @property
    def _state_synchronizer(self) -> StateSynchronizer:
        return self.gui.state_synchronizer

    @property
    def _validation_manager(self) -> ValidationManager:
        return self.gui.validation_manager

    @property
    def _widget_factory(self) -> WidgetFactory:
        return self.gui.widget_factory

    @property
    def _analysis_status_var(self) -> StringVar:
        return self.gui.analysis_status_var

    @property
    def _analysis_task_var(self) -> StringVar | None:
        return self.gui.analysis_task_var

    @property
    def _analysis_profile_var(self) -> StringVar:
        return self.gui.analysis_profile_var

    # ------------------------------------------------------------------
    # View toggling
    # ------------------------------------------------------------------

    def switch_to_analysis_view(self) -> None:
        """Switch to analysis progress view.

        If notebook doesn't exist yet (e.g., single video analysis from welcome screen),
        create the main control frame first.
        """
        log.info(
            "analysis_view_controller.switch_to_analysis.called",
            has_notebook=self._notebook is not None,
            has_analysis_tab=self._analysis_tab_frame is not None,
        )

        # Create main control frame if it doesn't exist
        if not self._notebook:
            log.info("analysis_view_controller.switch_to_analysis.creating_main_frame")
            self.gui.project_initializer.create_main_control_frame()

        if not self._notebook or not self._analysis_tab_frame:
            log.warning("analysis_view_controller.switch_to_analysis.missing_widgets_after_create")
            return

        self.gui.canvas_view_mode = "analysis"
        self._notebook.select(self._analysis_tab_frame)
        log.info("analysis_view_controller.switch_to_analysis.done")

    def switch_to_zones_view(self) -> None:
        """Switch to zone drawing view."""
        if not self._notebook or not self._zone_tab_frame:
            return

        self.gui.canvas_view_mode = "zones"
        self._notebook.select(self._zone_tab_frame)

    # ------------------------------------------------------------------
    # Analysis lifecycle
    # ------------------------------------------------------------------

    def start_analysis_view_mode(self) -> None:
        """Start analysis — immediately switch to analysis view and enable toggle."""
        log.info("analysis_view_controller.start.called")
        self.gui.analysis_active = True
        is_live_session_active = self._is_live_session_active()
        if is_live_session_active:
            log.info("analysis_view_controller.start.preserve_live_context")
        else:
            msg = _("Preparing the analysis...")
            self._analysis_status_var.set(msg)
            if self._analysis_display:
                self._analysis_display.set_status(msg)

            if self._analysis_task_var is not None:
                self._analysis_task_var.set(_("Preparing the analysis queue..."))
            self._state_synchronizer._set_analysis_metadata_defaults()

        self.reset_analysis_controls()
        self.gui.show_progress_bar()
        if self._analysis_display:
            self._analysis_display.enable_cancel_button()
        self.switch_to_analysis_view()

        # ── Defensive mode sync (race-condition guard) ─────────────────
        mode = self.gui._active_processing_mode
        if mode is ProcessingMode.MULTI_TRACK and hasattr(self.gui, "controller"):
            coordinator = getattr(self.gui.controller, "processing_coordinator", None)
            if coordinator is not None:
                coord_mode = getattr(coordinator, "_active_processing_mode", None)
                if coord_mode is not None and coord_mode is not mode:
                    mode = coord_mode
                    self.gui._active_processing_mode = mode

        if self._analysis_display:
            self._analysis_display.set_tracking_mode(mode.display_name)
            if self._analysis_display.track_selector_widget:
                state = "disabled" if mode is ProcessingMode.SINGLE_SUBJECT else "readonly"
                self._analysis_display.track_selector_widget.configure(state=state)

    def _is_live_session_active(self) -> bool:
        """Return True when the current processing state belongs to a live session."""
        controller = getattr(self.gui, "controller", None)
        state_manager = getattr(controller, "state_manager", None)
        get_processing_state = getattr(state_manager, "get_processing_state", None)
        state_flag = False
        if callable(get_processing_state):
            try:
                processing_state = get_processing_state()
            except Exception as exc:
                log.debug("analysis_view.live_state_probe.failed", error=str(exc))
                processing_state = None
            if processing_state is not None:
                state_flag = bool(getattr(processing_state, "is_live_session_active", False))

        if state_flag:
            return True

        live_camera_session_coordinator = getattr(
            controller, "live_camera_session_coordinator", None
        )
        is_active_fn = getattr(live_camera_session_coordinator, "is_live_session_active", None)
        if callable(is_active_fn):
            try:
                return bool(is_active_fn())
            except Exception as exc:
                log.debug("analysis_view.live_coordinator_probe.failed", error=str(exc))
                return False

        return False

    def stop_analysis_view_mode(self) -> None:
        """Stop analysis — disable toggle and return to zones view."""
        self.gui.analysis_active = False
        if self._analysis_display:
            self._analysis_display.clear_window_state()
            self._analysis_display.disable_cancel_button()
        self.gui.hide_progress_bar()
        self._analysis_status_var.set(_("No analysis in progress."))
        if self._analysis_task_var is not None:
            self._analysis_task_var.set(_("No task in progress."))
        self._state_synchronizer._set_analysis_metadata_defaults()
        self.reset_analysis_controls()
        self.switch_to_zones_view()

    # ------------------------------------------------------------------
    # Overlay & detection updates
    # ------------------------------------------------------------------

    def update_detection_overlay(
        self, detections: Any = None, report: Any = None, class_roles: Any = None
    ) -> None:
        """Update the detection overlay on the canvas.

        ``class_roles`` (``{class id: role token}``) comes from the overlay
        payload when the publisher knows the weight's explicit role map;
        otherwise the map the zone tab resolved for the project's weight
        (``gui.overlay_class_roles``) is used, and without either the boxes keep
        the 7.2 colours.
        """
        processing_mode = None
        if report:
            if hasattr(report, "mode"):
                processing_mode = report.mode
            elif isinstance(report, dict):
                processing_mode = report.get("mode")

        is_single_subject = processing_mode == ProcessingMode.SINGLE_SUBJECT

        if processing_mode is None and self.gui.controller:
            try:
                if hasattr(self.gui.controller, "_active_processing_mode"):
                    is_single_subject = (
                        self.gui.controller._active_processing_mode == ProcessingMode.SINGLE_SUBJECT
                    )
            except AttributeError:
                log.warning(
                    "analysis_view_controller.processing_mode_fallback.suppressed",
                    exc_info=True,
                )

        if class_roles is None:
            class_roles = getattr(self.gui, "overlay_class_roles", None)
        self._canvas_manager.renderer.update_overlay(
            detections,
            is_single_subject,
            class_roles=class_roles,
            class_names=getattr(self.gui, "overlay_class_names", None),
        )

    def update_processing_mode(self, report: ProcessingReport | None) -> None:
        """Update the UI to reflect the active tracking pipeline."""
        if report is None:
            return

        previous_mode = self.gui._active_processing_mode
        mode = report.mode
        self.gui._active_processing_mode = mode

        if self._analysis_display:
            self._analysis_display.set_tracking_mode(mode.display_name)

        if self._analysis_display and self._analysis_display.track_selector_widget:
            state = "disabled" if mode is ProcessingMode.SINGLE_SUBJECT else "readonly"
            self._analysis_display.track_selector_widget.configure(state=state)

        if mode is ProcessingMode.SINGLE_SUBJECT:
            if self._analysis_display:
                self._analysis_display.track_selector_var.set(all_tracks_label())
            self._state_synchronizer._update_track_options([all_tracks_label()])
        elif previous_mode is ProcessingMode.SINGLE_SUBJECT:
            options = self._widget_factory.build_track_options(self.gui._current_detections)
            self._state_synchronizer._update_track_options(options)

    # ------------------------------------------------------------------
    # Progress & metadata
    # ------------------------------------------------------------------

    def update_analysis_progress(self, value: float, status_text: str | None = None) -> None:
        """Update progress bar and status in the analysis overlay."""
        if self._analysis_display:
            if self._analysis_display.progress_bar:
                self._analysis_display.progress_bar["value"] = value * 100
            if status_text:
                self._analysis_display.set_status(status_text)

        if status_text:
            if self._analysis_display:
                self._analysis_display.set_status(status_text)
            self._analysis_status_var.set(status_text)
        self.gui.update_idletasks()

    def set_analysis_status(self, status_text: str) -> None:
        """Set the main analysis status without touching progress values."""
        if self._analysis_display:
            self._analysis_display.set_status(status_text)
        self._analysis_status_var.set(status_text)

    def _set_analysis_profile_text(self, profile_name: str) -> None:
        """Apply the active analysis profile label consistently."""
        text = (profile_name or "default").strip() or "default"
        label = _("Analysis configuration: {value}").format(value=text)
        self._analysis_profile_var.set(label)
        if self._analysis_display:
            self._analysis_display.set_profile(text)

    @staticmethod
    def _has_meaningful_analysis_metadata(metadata: dict[str, Any]) -> bool:
        """Return True when at least one metadata field has a usable value."""
        for key in (
            "group",
            "group_display_name",
            "day",
            "day_label",
            "subject",
            "subject_id",
            "profile",
            "experiment_id",
            "camera_index",
        ):
            if metadata.get(key) not in (None, "", "None"):
                return True
        return False

    def _prepare_analysis_metadata(self, metadata: dict | None) -> dict[str, Any]:
        """Preserve live metadata when subsequent live payloads are partial."""
        candidate = dict(metadata or {})
        if self._is_live_session_active():
            merged = merge_live_metadata(self._last_live_analysis_metadata, candidate)
            if self._has_meaningful_analysis_metadata(merged):
                self._last_live_analysis_metadata = dict(merged)
                return merged
            return candidate

        if self._has_meaningful_analysis_metadata(candidate):
            self._last_live_analysis_metadata = dict(candidate)
        else:
            self._last_live_analysis_metadata = {}
        return candidate

    def update_analysis_metadata(self, *, metadata: dict | None) -> None:
        """Update the metadata display for the currently processed video."""
        metadata = self._prepare_analysis_metadata(metadata)
        log.info(
            "analysis_view_controller.update_analysis_metadata.received",
            metadata_keys=list(metadata.keys()),
            metadata=metadata,
        )
        group_display = self._validation_manager.resolve_group_display(metadata)
        day_display = self._validation_manager.resolve_day_display(metadata)
        subject_display = self._validation_manager.resolve_subject_display(metadata)
        trial = live_trial.session_trial(metadata)
        log.info(
            "analysis_view_controller.update_analysis_metadata.resolved",
            group=group_display,
            day=day_display,
            subject=subject_display,
            trial=trial,
        )

        self._state_synchronizer._apply_analysis_metadata_strings(
            group_display,
            day_display,
            subject_display,
            trial,
        )

        profile_name = metadata.get("profile")
        if profile_name not in (None, "", "None"):
            self._set_analysis_profile_text(str(profile_name))

    def update_analysis_task_status(
        self,
        *,
        index: int | None = None,
        total: int | None = None,
        experiment_id: str | None = None,
        step: str | None = None,
    ) -> None:
        """Update the task summary indicating which video is being processed."""
        self._state_synchronizer.update_analysis_task_status(
            index=index,
            total=total,
            experiment_id=experiment_id,
            step=step,
        )

    def update_analysis_profile(self, profile_name: str) -> None:
        """Update the label describing the active analysis profile."""
        self._set_analysis_profile_text(profile_name)
        self.reset_analysis_controls()

    # ------------------------------------------------------------------
    # Controls & track selector
    # ------------------------------------------------------------------

    def reset_analysis_controls(self) -> None:
        """Reset track selector state and cached frames."""
        self.gui._current_detections = []
        self.gui._last_analysis_frame = None
        self.gui._analysis_overlay_image = None

        if self._analysis_display:
            self._analysis_display.track_selector_var.set(all_tracks_label())
            self._state_synchronizer._update_track_options([all_tracks_label()])

            if self._analysis_display.track_selector_widget:
                state = (
                    "disabled"
                    if self.gui._active_processing_mode is ProcessingMode.SINGLE_SUBJECT
                    else "readonly"
                )
                self._analysis_display.track_selector_widget.configure(state=state)

    def build_track_options(self, detections: list[tuple]) -> list[str]:
        """Build the list of track options from detection data."""
        observed: set[str] = set()
        for det in detections:
            if len(det) < 6:
                continue
            track_id = det[5]
            if track_id is None:
                continue
            text = str(track_id).strip()
            if text:
                observed.add(text)

        ordered = sorted(observed, key=str)
        return [all_tracks_label(), *ordered]

    # ------------------------------------------------------------------
    # Widget cleanup helpers
    # ------------------------------------------------------------------

    def cleanup_single_analysis_button(self) -> None:
        """Destroys the single-video buttons if they exist.

        Both live in ``fixed_button_frame``, which the project flows also use,
        so leaving either behind would surface a single-video control inside a
        project view.
        """
        from tkinter import TclError

        for attr in ("start_single_analysis_btn", "new_single_video_btn"):
            button = getattr(self.gui, attr, None)
            if button is None:
                continue
            if button.winfo_exists():
                button.destroy()
            setattr(self.gui, attr, None)

        zone_controls = getattr(self.gui, "zone_controls", None)
        if zone_controls:
            try:
                zone_controls.hide_single_analysis_options()
            except (TclError, AttributeError):
                log.warning(
                    "analysis_view_controller.hide_single_analysis_options.suppressed",
                    exc_info=True,
                )

    def reset_analysis_widgets(self) -> None:
        """Encapsula a limpeza e destruição de widgets da aba de análise."""
        self._state_synchronizer._reset_analysis_media()
        self._state_synchronizer._reset_analysis_progress_and_metadata()
        self._state_synchronizer._reset_roi_and_visual_frames()
        self._state_synchronizer._destroy_notebook_and_main_controls()
        self.gui.analysis_tab_frame = None
