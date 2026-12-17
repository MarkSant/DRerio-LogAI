"""Recording Session Coordinator - Phase 4.7 Decomposition.

Extracted from SessionCoordinator (Phase 3).

Responsibilities:
    - Recording session lifecycle (start/stop/info)
    - External Arduino trigger handling
    - Recording scheduling (via RecordingService or LiveCameraService)
    - Zone confirmation event handling for deferred recordings

Architecture:
    - Zero MainViewModel dependency
    - Pure dependency injection pattern
    - Delegates to RecordingService and LiveCameraService
    - Publishes events via EventBus
    - Updates StateManager for state tracking
"""

from __future__ import annotations

import datetime
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from zebtrack.coordinators import live_session_ui_prep
from zebtrack.coordinators.base_coordinator import (
    BaseCoordinator,
    CoordinatorError,
    CoordinatorValidationError,
)
from zebtrack.core.services import live_trial, trial_policy
from zebtrack.core.services.live_start_outcome import LiveStartOutcome, shown_or_silent
from zebtrack.core.services.processing_interval_resolver import resolve_processing_offset
from zebtrack.core.state_manager import StateCategory
from zebtrack.i18n import _
from zebtrack.ui import payloads as payloads
from zebtrack.ui.event_bus_v2 import Event, UIEvents

if TYPE_CHECKING:
    from zebtrack.coordinators.live_calibration_coordinator import LiveCalibrationCoordinator
    from zebtrack.core.project.project_manager import ProjectManager
    from zebtrack.core.recording.live_camera_service import LiveCameraService
    from zebtrack.core.recording.recording_service import RecordingService
    from zebtrack.core.state_manager import StateManager
    from zebtrack.io.arduino_manager import ArduinoManager
    from zebtrack.settings import Settings
    from zebtrack.ui.event_bus_v2 import EventBusV2

log = structlog.get_logger()


# =============================================================================
# EXCEPTIONS
# =============================================================================


class RecordingSessionCoordinatorError(CoordinatorError):
    """Base exception for RecordingSessionCoordinator errors."""

    pass


# =============================================================================
# MAIN COORDINATOR
# =============================================================================


class RecordingSessionCoordinator(BaseCoordinator):
    """Coordinator for recording session lifecycle management.

    Phase 4.7 Decomposition — extracted from SessionCoordinator.

    Responsibilities:
        - Start/stop recording sessions (manual and external trigger)
        - Arduino event handling (trigger_recording, on_arduino_event)
        - Recording scheduling via RecordingService or LiveCameraService
        - Zone confirmation event handling to resume deferred recordings
    """

    def __init__(
        self,
        state_manager: StateManager,
        recording_service: RecordingService,
        live_camera_service: LiveCameraService,
        project_manager: ProjectManager,
        settings_obj: Settings,
        live_calibration_coordinator: LiveCalibrationCoordinator,
        event_bus: EventBusV2 | None = None,
        arduino_manager: ArduinoManager | None = None,
        # UI components (temporary - being phased out)
        root: Any = None,
        view: Any = None,
    ):
        """Initialize RecordingSessionCoordinator with pure dependency injection.

        Args:
            state_manager: StateManager for centralized state tracking
            recording_service: RecordingService for recording operations
            live_camera_service: LiveCameraService for live analysis dispatch
            project_manager: ProjectManager for project data and zones
            settings_obj: Settings configuration object
            live_calibration_coordinator: For zone validation before recording
            event_bus: EventBus for UI notifications (optional)
            arduino_manager: ArduinoManager for hardware control (optional)
            root: Tkinter root window (legacy, being phased out)
            view: GUI view instance (legacy, being phased out)

        Note:
            CRITICAL: NEVER pass MainViewModel. All dependencies must be explicit.
        """
        super().__init__(state_manager=state_manager, event_bus=event_bus)

        # Core services
        self.recording_service = recording_service
        self.live_camera_service = live_camera_service
        self.project_manager = project_manager
        self.settings = settings_obj
        self.live_calibration_coordinator = live_calibration_coordinator
        self.arduino_manager = arduino_manager

        # UI components (temporary - being phased out)
        self.root = root
        self.view = view

        # Session state
        self._pending_external_trigger: dict | None = None
        self._pending_recording_context: dict[str, Any] | None = None
        self._pending_recording_trigger_source: str | None = None
        self._pending_recording_project_data: dict[str, Any] | None = None
        # What the last ``start_recording`` did (``live_start_outcome``).
        self.last_start_outcome: LiveStartOutcome | None = None

        # The plain RecordingService path (legacy Record button, external trigger)
        # reports through these callbacks. Nothing wired them, so a timed
        # recording never stopped by itself and its status and error messages
        # reached nobody (A2-13).
        if recording_service is not None:
            recording_service.set_ui_callbacks(
                {
                    "stop_recording_callback": self.stop_recording,
                    "show_error": self._show_service_error,
                    "set_status": self._show_service_status,
                    "update_button_state": self._update_service_button,
                }
            )

        log.info(
            "recording_session_coordinator.initialized",
            has_recording_service=recording_service is not None,
            has_live_camera_service=live_camera_service is not None,
            has_arduino=arduino_manager is not None,
        )

        if self.event_bus:
            self._setup_event_listeners()

    def _on_project_manager_replaced(self, data: Any) -> None:
        """Adopt the new ProjectManager and drop the deferred-recording state.

        ``_on_zone_saved`` resumes a deferred recording whenever
        ``_pending_recording_context`` is set. If a project is closed while a
        recording is deferred, that context still points at the old project's paths
        and zone data — saving an arena in an unrelated flow would then resume a
        recording that should never start. Same reasoning for the armed external
        trigger: it belongs to the closed project's session.
        """
        new_manager = (
            data.get("new_manager")
            if isinstance(data, dict)
            else getattr(data, "new_manager", None)
        )
        if not new_manager:
            return

        self.project_manager = new_manager
        self._pending_external_trigger = None
        self._pending_recording_context = None
        self._pending_recording_trigger_source = None
        self._pending_recording_project_data = None

        log.info("recording_session_coordinator.project_manager_replaced")

    def validate_dependencies(self) -> bool:
        """Validate that required dependencies are present.

        Returns:
            bool: True if all required dependencies are present

        Raises:
            CoordinatorValidationError: If required dependencies are missing
        """
        if self.recording_service is None:
            raise CoordinatorValidationError(
                "RecordingService is required but was None",
                context={
                    "coordinator": "RecordingSessionCoordinator",
                    "missing_dependency": "recording_service",
                },
            )
        if self.live_camera_service is None:
            raise CoordinatorValidationError(
                "LiveCameraService is required but was None",
                context={
                    "coordinator": "RecordingSessionCoordinator",
                    "missing_dependency": "live_camera_service",
                },
            )
        if self.project_manager is None:
            raise CoordinatorValidationError(
                "ProjectManager is required but was None",
                context={
                    "coordinator": "RecordingSessionCoordinator",
                    "missing_dependency": "project_manager",
                },
            )
        return True

    # =============================================================================
    # RECORDING SESSION LIFECYCLE
    # =============================================================================

    def start_recording(
        self,
        day: int | None = None,
        group: str | None = None,
        cobaia: str | None = None,
        context: dict[str, Any] | None = None,
        project_data: dict[str, Any] | None = None,
        *,
        trigger_source: str = "manual",
        output_path: str | Path | None = None,
        experiment_id: str | None = None,
        duration: int | float | None = None,
        zones_validated: bool = False,
    ) -> bool:
        """Start a recording session (live mode) with zone validation.

        Consolidated from RecordingSessionOrchestrator and RecordingCoordinator.

        Args:
            day: Day number (legacy parameter from RecordingSessionOrchestrator)
            group: Group identifier (legacy parameter)
            cobaia: Subject/animal identifier (legacy parameter)
            context: Recording context with session details (preferred)
            project_data: Project configuration dictionary
            trigger_source: Source of the recording trigger (manual/external)
            output_path: Recording destination when context is omitted
            experiment_id: Experiment identifier when context is omitted
            duration: Optional recording duration (seconds)
            zones_validated: If True, skip zone validation

        Returns:
            True if recording started successfully, False otherwise

        Raises:
            RecordingSessionCoordinatorError: If recording cannot be started
        """
        # Validate dependencies
        if not self.validate_dependencies():
            raise CoordinatorValidationError(
                "Cannot start recording - dependencies invalid",
                context={"trigger_source": trigger_source},
            )

        log.info("recording_session_coordinator.recording.start", trigger_source=trigger_source)

        # What this call did (``live_start_outcome``): set on every return path.
        self.last_start_outcome = LiveStartOutcome.FAILED_SILENT

        # Clear any pending external trigger
        self._clear_external_trigger_wait()

        # Build context from legacy parameters if needed (BEFORE zone validation)
        if context is None and (day is not None or output_path is None):
            # Legacy code path from RecordingSessionOrchestrator
            # OR called from UI without any parameters - need to ask user
            explicit_trial: int | None = None
            if not all((day, group, cobaia)):
                if not self.view:
                    raise RecordingSessionCoordinatorError(
                        "Cannot request recording details without view",
                        coordinator="RecordingSessionCoordinator",
                    )
                details = self.view.ask_recording_details_unified()
                if not details:
                    log.warning("recording_session_coordinator.recording.cancelled_by_user")
                    self.last_start_outcome = LiveStartOutcome.CANCELLED
                    return False
                day, group, cobaia = details["day"], details["group"], details["cobaia"]
                # ``details["trial"]`` (TASK-089, CONTRACTS §4.1): optional, read
                # through the one rule.
                explicit_trial = live_trial.session_trial(details)

            project_data = project_data or self.project_manager.project_data or {}

            # Trial (TASK-089): the same rule as the Progress grid's start path, and
            # its ``Tentativa_N/live_<ts>/`` folder; ``None`` = refused (already told).
            trial_session = self._resolve_trial_session(
                project_data, day, group, cobaia, explicit_trial
            )
            if trial_session is None:
                return False
            trial, trial_folder = trial_session

            # Save session details if valid
            if day is not None and group is not None:
                self.project_manager.save_last_session_details(int(day), str(group))

            # Create output folder (a trial session: its own, prepared above)
            folder_name, output_folder = trial_folder or (
                f"D{day}_G{group}_S{cobaia}",
                os.path.join(
                    str(self.project_manager.project_path or ""), f"D{day}_G{group}_S{cobaia}"
                ),
            )
            os.makedirs(output_folder, exist_ok=True)

            # Setup Arduino if needed
            from zebtrack.core.services.external_trigger_gate import normalize_arduino_port

            arduino_enabled = bool(project_data.get("use_arduino"))

            # Build recording context
            context = {
                "day": day,
                "group": group,
                "cobaia": cobaia,
                "folder_name": folder_name,
                "output_folder": output_folder,
                "arduino_enabled": arduino_enabled,
                "arduino_port": normalize_arduino_port(project_data.get("arduino_port")),
            }
            if trial is not None:
                context["experiment_id"] = live_trial.live_experiment_id(day, group, cobaia, trial)
                context["session_folder_name"] = folder_name
                live_trial.stamp_session_trial(context, trial)

            # Inject camera dimensions AND index into context (if camera available)
            camera_width = None
            camera_height = None
            camera_index = getattr(self.settings.camera, "index", 0)  # Default from settings

            camera = self.live_calibration_coordinator.camera
            if camera and hasattr(camera, "is_open") and camera.is_open:
                camera_width = getattr(camera, "actual_width", None)
                camera_height = getattr(camera, "actual_height", None)
                # Prefer camera's actual index if available
                if hasattr(camera, "index"):
                    camera_index = camera.index

            context["camera_width"] = camera_width
            context["camera_height"] = camera_height

            # Use project camera index if available, otherwise fallback to detected/settings
            project_camera_index = project_data.get("camera_index") if project_data else None
            if project_camera_index is not None:
                context["camera_index"] = int(project_camera_index)
            else:
                context["camera_index"] = camera_index

            # Handle external trigger (may wait for signal); it sets the outcome.
            if self._handle_external_trigger(context, arduino_enabled):
                return False  # Waiting for trigger, or refused with its own error

        elif context is None:
            # Special code path: explicit output_path provided programmatically
            # (not from UI button click)
            if output_path is None:
                raise ValueError("output_path is required when context is not provided")
            if experiment_id is None:
                raise ValueError("experiment_id is required when context is not provided")

            inferred_folder = experiment_id or Path(str(output_path)).stem
            context = {
                "output_folder": str(output_path),
                "folder_name": inferred_folder,
                "experiment_id": experiment_id,
                "duration": duration,
            }

        # Save context for potential zone confirmation workflow
        self._pending_recording_context = context
        self._pending_recording_project_data = (
            project_data or self.project_manager.project_data or {}
        )
        self._pending_recording_trigger_source = trigger_source

        # Ensure zones are defined before recording
        calibrator = self.live_calibration_coordinator
        # ``on_abandoned``: with a Tk root the gate can end later, on the Tk
        # thread, without zones (A6-03); the saved context goes then.
        if not zones_validated and not calibrator.ensure_zones_before_recording(
            on_abandoned=self._clear_pending_recording_context
        ):
            # Check if we're waiting for zone confirmation
            if calibrator.pending_zone_confirmation:
                # Don't clear context - will be resumed later
                log.info("recording_session_coordinator.recording.waiting_for_zones")
                self.last_start_outcome = shown_or_silent(
                    LiveStartOutcome.DEFERRED_ZONES, self.event_bus
                )
                return False
            else:
                # User cancelled or error - clear context
                self._clear_pending_recording_context()
                return False

        # Increment session count after successful zone validation
        self.live_calibration_coordinator.increment_session_count()

        # Delegate to RecordingService
        self._schedule_recording(
            context, self._pending_recording_project_data, trigger_source=trigger_source
        )

        # Clear context after successful start
        self._clear_pending_recording_context()
        self.last_start_outcome = LiveStartOutcome.STARTED
        self._note_trial_session(context)

        # FIX: Navigate to Analysis View to show recording progress
        if self.event_bus:
            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_NAVIGATE_TO_ANALYSIS_VIEW,
                    data=payloads.EmptyPayload(),
                )
            )
            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_UPDATE_ANALYSIS_TASK_STATUS,
                    data=payloads.AnalysisTaskStatusPayload(step=_("Starting the recording...")),
                )
            )

        return True

    def _resolve_live_trial(
        self,
        project_data: dict[str, Any],
        day: Any,
        group: Any,
        cobaia: Any,
        explicit: int | None,
    ) -> live_trial.LiveTrialChoice:
        """The trial this start records: the rule both live start paths share.

        The project folder is scanned only when the trial must be suggested.
        """
        return live_trial.resolve_live_trial(
            project_data,
            lambda: live_trial.completed_trials_for(self.project_manager, project_data),
            day=day,
            group=group,
            subject=cobaia,
            explicit=explicit,
        )

    def _resolve_trial_session(
        self,
        project_data: dict[str, Any],
        day: Any,
        group: Any,
        cobaia: Any,
        explicit_trial: int | None,
    ) -> tuple[int | None, tuple[str, str] | None] | None:
        """``(trial, trial folder)`` of this start; ``None`` when it must not record.

        Without trials: ``(None, None)``, the legacy ``D{d}_G{g}_S{s}`` folder as
        always. A refused trial or a trial folder that cannot be made publishes its
        own error and sets ``last_start_outcome`` (TASK-089 S5).
        """
        choice = self._resolve_live_trial(project_data, day, group, cobaia, explicit_trial)
        if choice.refusal is not None:
            self.last_start_outcome = self._publish_trial_refusal(
                choice,
                project_data,
                day=day,
                group=group,
                cobaia=cobaia,
                explicit=explicit_trial,
            )
            return None
        if choice.trial is None:
            if self.event_bus and live_trial.trials_declaration_lost(
                self.project_manager, project_data
            ):
                self.event_bus.publish(
                    Event(
                        type=UIEvents.SHOW_WARNING,
                        data=payloads.MessagePayload(
                            title=_("Trials are off for this recording"),
                            message=live_trial.trials_declaration_corrupt_message(),
                        ),
                    )
                )
            return None, None
        # ``Grupo_X/Dia_YY/Sujeito_ZZ/Tentativa_N/live_<ts>/`` (CONTRACTS §3.5) and
        # NOWHERE else: a trial folder that cannot be made records nothing.
        prepared = self._prepare_trial_folder(day, group, cobaia, choice.trial)
        if prepared is None:
            return None
        return choice.trial, prepared

    def _prepare_trial_folder(
        self, day: Any, group: Any, cobaia: Any, trial: int
    ) -> tuple[str, str] | None:
        """``(folder_name, folder)`` of a trial session, created; ``None`` = refused.

        A trial session never falls back to an untrialed folder (TASK-089 S5): on any
        failure the user is told, the outcome is recorded and nothing is recorded.
        """
        try:
            folder_name, output_folder = self._trial_session_folder(day, group, cobaia, trial)
            os.makedirs(output_folder, exist_ok=True)
        # except Exception justified: the resolver reads user data and the folder is
        # on disk (OneDrive); every failure means "no trial folder".
        except Exception as exc:
            log.error(
                "recording_session_coordinator.trial_folder_unavailable",
                trial=trial,
                error=str(exc),
            )
            self.last_start_outcome = self._show_start_error(
                _("Recording not started"),
                live_trial.trial_folder_unavailable_message(cobaia, trial, exc),
            )
            return None
        return folder_name, output_folder

    def _note_trial_session(self, context: dict[str, Any]) -> None:
        """A started trial session: counted for the next suggestion, named in the status.

        Until its trajectory is on disk the folder scan does not see it (TASK-089 S5).
        """
        session_trial = live_trial.session_trial(context)
        if session_trial is None:
            return
        live_trial.note_trial_started(
            self.project_manager,
            day=context.get("day"),
            group=context.get("group"),
            subject=context.get("cobaia"),
            trial=session_trial,
            session_folder=context.get("output_folder"),
        )
        if self.event_bus:
            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_SET_STATUS,
                    data=payloads.StatusPayload(
                        message=live_trial.recording_trial_status(session_trial)
                    ),
                )
            )

    def _show_start_error(self, title: str, message: str) -> LiveStartOutcome:
        """Publish a start's own error; the outcome says whether it reached the user."""
        if not self.event_bus:
            return LiveStartOutcome.FAILED_SILENT
        self.event_bus.publish(
            Event(
                type=UIEvents.UI_SHOW_ERROR,
                data=payloads.ErrorOccurredPayload(title=title, message=message),
            )
        )
        return LiveStartOutcome.FAILED_SHOWN

    def _publish_trial_refusal(
        self,
        choice: live_trial.LiveTrialChoice,
        project_data: dict[str, Any],
        *,
        day: Any,
        group: Any,
        cobaia: Any,
        explicit: int | None,
    ) -> LiveStartOutcome:
        """Tell the user why the start was refused; REFUSED_SHOWN when it reached them."""
        refusal = choice.refusal
        assert refusal is not None
        if not self.event_bus:
            return LiveStartOutcome.FAILED_SILENT
        self.event_bus.publish(
            Event(
                type=UIEvents.UI_SHOW_ERROR,
                data=payloads.ErrorOccurredPayload(
                    title=live_trial.refusal_title(refusal),
                    message=live_trial.refusal_message(
                        refusal,
                        day=day,
                        group=group,
                        subject=cobaia,
                        explicit=explicit,
                        trials_per_day=trial_policy.trials_per_day(project_data),
                    ),
                ),
            )
        )
        return LiveStartOutcome.REFUSED_SHOWN

    def _trial_session_folder(
        self, day: Any, group: Any, cobaia: Any, trial: int
    ) -> tuple[str, str]:
        """``(folder_name, folder)`` of a trial session: ``.../Tentativa_N/live_<ts>``.

        The SAME folder the Progress grid's start path writes and
        ``get_completed_trials`` counts; the resolver appends ``Tentativa_N`` from
        the trial in the metadata (read as explicit).
        """
        design: dict[str, Any] = {
            "group": group,
            "day": f"Dia_{day}",
            "subject_id": str(cobaia),
        }
        live_trial.stamp_session_trial(design, trial)
        trial_dir = self.project_manager.resolve_results_directory(
            live_trial.live_experiment_id(day, group, cobaia, trial),
            metadata=design,
        )
        folder_name = f"live_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
        return folder_name, str(Path(trial_dir) / folder_name)

    def _clear_pending_recording_context(self):
        """Clear pending recording context."""
        self._pending_recording_context = None
        self._pending_recording_project_data = None
        self._pending_recording_trigger_source = None

    def stop_recording(self) -> bool:
        """Stop the current recording session.

        Returns:
            True if recording stopped successfully, False otherwise
        """
        log.info("recording_session_coordinator.recording.stop")

        # Clear any pending external trigger
        if self._pending_external_trigger:
            self._clear_external_trigger_wait()

        try:
            # Check if recording
            recording_state = self.state_manager.get_recording_state()
            if not recording_state or not recording_state.is_recording:
                log.warning("recording_session_coordinator.stop_recording.not_recording")
                return False

            # Delegate to RecordingService
            self.recording_service.stop_session()
            # The trial being recorded is in progress no more (S5 review round 2).
            live_trial.forget_started_trials(self.project_manager)

            # Update state
            self._update_state(
                StateCategory.RECORDING,
                is_recording=False,
                output_path=None,
                experiment_id=None,
                duration=None,
            )

            # Invalidate the VideoManager scan cache so the next refresh
            # picks up the newly written 1_ProcessingArea_*.parquet for the
            # just-stopped recording. Without this, has_arena stays False for
            # up to TTL (30 s) and "Controle Principal" shows trajectory ✓
            # but arena ✗ — audit Erro 3 (2026-05-25).
            try:
                from zebtrack.core.project.video_manager import VideoManager

                VideoManager.clear_scan_cache()
            except Exception:
                log.debug(
                    "recording_session_coordinator.scan_cache_invalidate.failed",
                    exc_info=True,
                )

            # Publish events
            self._publish_event(UIEvents.RECORDING_STOPPED, payloads.EmptyPayload())
            if self.event_bus:
                self.event_bus.publish(
                    Event(
                        type=UIEvents.UI_UPDATE_BUTTON_STATE,
                        data=payloads.UpdateButtonStatePayload(
                            button_name="start_rec", state="normal"
                        ),
                    )
                )
                self.event_bus.publish(
                    Event(
                        type=UIEvents.UI_UPDATE_BUTTON_STATE,
                        data=payloads.UpdateButtonStatePayload(
                            button_name="stop_rec", state="disabled"
                        ),
                    )
                )

            log.info("recording_session_coordinator.stop_recording.success")
            return True

        except Exception as e:  # except Exception justified: graceful stop must not crash
            log.error(
                "recording_session_coordinator.stop_recording.failed",
                error=str(e),
                exc_info=True,
            )
            return False

    def is_recording(self) -> bool:
        """Check if a recording is currently in progress.

        Returns:
            True if recording, False otherwise
        """
        recording_state = self.state_manager.get_recording_state()
        return recording_state is not None and recording_state.is_recording

    # =============================================================================
    # EXTERNAL TRIGGER HANDLING
    # =============================================================================

    def _handle_external_trigger(self, context: dict, arduino_enabled: bool) -> bool:
        """Handle external trigger setup for recording.

        A REGRA vive em ``external_trigger_gate.decide_external_trigger`` — a
        mesma que ``LiveCameraSessionCoordinator`` consulta. Aqui fica só a
        tradução da decisão em eventos de UI e estado pendente deste coordinator.

        Args:
            context: Recording context with session details
            arduino_enabled: Mantido por compatibilidade com os call sites; a
                disponibilidade do Arduino é lida de ``project_data["use_arduino"]``
                dentro do gate, para os dois caminhos concordarem sempre.

        Returns:
            bool: **True = não prossiga com a gravação agora.** Cobre DOIS
            desfechos diferentes — sessão armada aguardando o sinal, e sessão
            recusada (sem Arduino ou Arduino offline). O call site só precisa
            saber que deve parar; qual dos dois foi, e a mensagem
            correspondente, já foram publicados como evento de UI aqui dentro.
            False = gatilho desligado, siga para a gravação normalmente.
        """
        from zebtrack.core.services.external_trigger_gate import (
            ExternalTriggerDecision,
            conflicting_triggers_message,
            decide_external_trigger,
        )

        # Deliberately unused: the gate is the source of truth (see docstring).
        # NOT named _ -- that would rebind gettext for the rest of this
        # function, where the rejection messages call it.
        _unused_arduino_enabled = arduino_enabled
        project_data = self.project_manager.project_data or {}
        decision = decide_external_trigger(project_data, getattr(self, "arduino_manager", None))

        if decision in (
            ExternalTriggerDecision.REJECT_NO_ARDUINO,
            ExternalTriggerDecision.REJECT_ARDUINO_OFFLINE,
            ExternalTriggerDecision.REJECT_CONFLICTING_TRIGGERS,
        ):
            self.last_start_outcome = shown_or_silent(LiveStartOutcome.FAILED_SHOWN, self.event_bus)
            if decision is ExternalTriggerDecision.REJECT_CONFLICTING_TRIGGERS:
                message = conflicting_triggers_message()
            elif decision is ExternalTriggerDecision.REJECT_ARDUINO_OFFLINE:
                message = _(
                    "The Arduino is not connected — check the cable "
                    "and whether the port is in use by another program."
                )
            else:
                message = _("External trigger mode requires a configured Arduino.")
            if self.event_bus:
                self.event_bus.publish(
                    Event(
                        type=UIEvents.UI_SHOW_ERROR,
                        data=payloads.ErrorOccurredPayload(
                            title=_("External Trigger Unavailable"),
                            message=message,
                        ),
                    )
                )
            return True

        if decision is ExternalTriggerDecision.ARM_AND_WAIT:
            self.last_start_outcome = shown_or_silent(
                LiveStartOutcome.ARMED_TRIGGER, self.event_bus
            )
            self._pending_external_trigger = context
            port = context.get("arduino_port", "")
            if self.event_bus:
                self.event_bus.publish(
                    Event(
                        type=UIEvents.UI_SHOW_EXTERNAL_TRIGGER_NOTICE,
                        data=payloads.ExternalTriggerNoticePayload(
                            folder_name=context["folder_name"],
                            day=context.get("day"),
                            group=context.get("group"),
                            cobaia=context.get("cobaia"),
                            port=port,
                        ),
                    )
                )
                self.event_bus.publish(
                    Event(
                        type=UIEvents.UI_SET_STATUS,
                        data=payloads.StatusPayload(
                            message=_("Waiting for external signal... (port {port})").format(
                                port=port
                            )
                        ),
                    )
                )
            return True

        return False

    def trigger_recording(self, event_code: int | None = None):
        """Trigger a pending recording session from external Arduino event.

        Args:
            event_code: Optional Arduino event code that triggered recording.
        """
        if not self._pending_external_trigger:
            log.warning(
                "recording_session_coordinator.external_trigger.no_pending", code=event_code
            )
            return

        context = self._pending_external_trigger
        self._pending_external_trigger = None

        if self.event_bus:
            self.event_bus.publish(Event(type=UIEvents.UI_CLEAR_EXTERNAL_TRIGGER_NOTICE))
        project_data = self.project_manager.project_data or {}
        self._schedule_recording(context, project_data, trigger_source="external")
        # The armed start returned before ``_note_trial_session``: the session the
        # Arduino started is named in the status and counted as in progress here.
        self._note_trial_session(context)

    def on_arduino_event(self, event_code: int):
        """Handle Arduino event signals for external trigger control.

        Args:
            event_code: Integer code from Arduino (1 for start, 0 for stop).
        """
        log.info("recording_session_coordinator.arduino.event_received", code=event_code)

        if event_code == 1:
            if self._pending_external_trigger:
                log.info("recording_session_coordinator.arduino.triggering_recording")
                self.trigger_recording(event_code)
            else:
                log.warning("recording_session_coordinator.arduino.event.unexpected_start")
        elif event_code == 0:
            if self.is_recording() or self._pending_external_trigger:
                log.info("recording_session_coordinator.arduino.stopping_recording")
                self.stop_recording()
        else:
            log.info("recording_session_coordinator.arduino.event.ignored", code=event_code)

    def _clear_external_trigger_wait(self):
        """Clear external trigger wait state."""
        if not self._pending_external_trigger:
            return

        self._pending_external_trigger = None
        if self.event_bus:
            self.event_bus.publish(Event(type=UIEvents.UI_CLEAR_EXTERNAL_TRIGGER_NOTICE))
            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_UPDATE_BUTTON_STATE,
                    data=payloads.UpdateButtonStatePayload(button_name="start_rec", state="normal"),
                )
            )
            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_UPDATE_BUTTON_STATE,
                    data=payloads.UpdateButtonStatePayload(
                        button_name="stop_rec", state="disabled"
                    ),
                )
            )
            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_SET_STATUS,
                    data=payloads.StatusPayload(message=_("Ready.")),
                )
            )

    # =============================================================================
    # RECORDING SCHEDULING
    # =============================================================================

    def _schedule_recording(
        self,
        context: dict,
        project_data: dict,
        *,
        trigger_source: str,
    ) -> None:
        """Schedule a recording session via RecordingService OR LiveCameraService.

        Args:
            context: Recording context
            project_data: Project configuration
            trigger_source: Source of trigger (manual/external)
        """
        # Check if this should be a Live Analysis session (Smart Recording)
        if context.get("is_live_analysis"):
            log.info("recording_session_coordinator.schedule.dispatching_to_live_camera")

            # Extract parameters for LiveCameraService
            camera_index = context.get("camera_index", 0)
            # Duration: use context duration (if set) or project default
            duration_s = context.get("duration")
            if duration_s is None:
                duration_s = float(project_data.get("recording_duration_s", 300))

            # Experiment ID
            experiment_id = context.get("experiment_id")
            if not experiment_id:
                # Construct from folder name components
                experiment_id = (
                    f"{context.get('day', 'D')}_"
                    f"{context.get('group', 'G')}_"
                    f"{context.get('cobaia', 'S')}"
                )

            output_folder = context.get("output_folder")

            # Other settings
            analysis_interval = int(project_data.get("analysis_interval_frames", 1))

            # v2.3.1: Build analysis_config with batch metadata for video registration
            analysis_config = {
                "group": context.get("group"),
                "day": context.get("day"),
                "subject_id": context.get("cobaia"),
                "camera_index": camera_index,
            }
            # The trial goes into the session metadata next to subject_id, only
            # with trials (TASK-089, CONTRACTS §4.1).
            session_trial = live_trial.session_trial(context)
            live_trial.stamp_session_trial(analysis_config, session_trial)
            # A trial session folder is named, not invented by the session manager:
            # it is ``Tentativa_N/live_<ts>/`` itself (see ``_trial_session_folder``).
            # Without a trial the call is exactly the one it always was.
            folder_kwargs: dict[str, Any] = {"output_base_dir": output_folder}
            session_folder_name = context.get("session_folder_name")
            if session_trial is not None and session_folder_name and output_folder:
                folder_kwargs = {
                    "output_base_dir": str(Path(str(output_folder)).parent),
                    "session_folder_name": session_folder_name,
                }

            # Prepara a aba "Análise" (zera contadores, re-inscreve o canvas e
            # religa o modo de análise) ANTES de iniciar a sessão — mesmo
            # tratamento dos 3 entrypoints do LiveCameraSessionCoordinator.
            # Este despacho usa o canvas integrado (use_external_preview=False),
            # então sem a preparação a 2ª gravação recebia os frames mas o
            # preview ficava congelado (canvas desinscrito no stop anterior e
            # analysis_active desligado pela pós-análise).
            live_session_ui_prep.prepare_analysis_tab_for_live_session(self.view, self.root)

            # Delegate to LiveCameraService
            success = self.live_camera_service.start_session(
                camera_index=camera_index,
                duration_s=duration_s,
                experiment_id=experiment_id,
                analysis_interval_frames=analysis_interval,
                analysis_offset_frames=resolve_processing_offset(
                    analysis_interval, project_data, self.settings
                ),
                display_interval_frames=1,  # Default
                record_video=True,
                **folder_kwargs,
                animals_per_aquarium=1,
                use_external_preview=False,  # Use integrated canvas in Analysis tab
                analysis_config=analysis_config,
                # Legacy project path: the project's analysis window (ADR-011).
                analysis_window=project_data.get("analysis_window"),
            )

            if success:
                # Update state to RECORDING
                self._update_state(
                    StateCategory.RECORDING,
                    is_recording=True,
                    output_path=output_folder,
                    experiment_id=experiment_id,
                    duration=duration_s,
                )

                # FIX Bug 3: Enable cancel button in integrated canvas mode
                if self.view and hasattr(self.view, "show_progress_bar"):
                    if self.root:
                        self.root.after(0, self.view.show_progress_bar)
                        log.info(
                            "recording_session_coordinator.schedule.cancel_button_enabled",
                            via="show_progress_bar",
                        )
                    else:
                        self.view.show_progress_bar()

            return

        # --- FALLBACK TO DUMB RECORDING (RecordingService) ---

        # Update state optimistically
        effective_output = context.get("output_folder")
        effective_experiment = context.get("experiment_id") or context.get("folder_name")
        effective_duration = context.get("duration")

        pre_state_update: dict[str, Any] = {
            "is_recording": True,
            "output_path": str(effective_output) if effective_output else None,
            "experiment_id": effective_experiment,
        }
        if effective_duration is not None:
            pre_state_update["duration"] = effective_duration

        self._update_state(StateCategory.RECORDING, **pre_state_update)

        # Delegate to service
        self.recording_service.schedule_recording(
            context=context,
            project_data=project_data,
            trigger_source=trigger_source,
        )

    # =============================================================================
    # EVENT LISTENERS
    # =============================================================================

    def _show_service_error(self, title: str, message: str) -> None:
        self._publish_event(
            UIEvents.SHOW_ERROR, payloads.MessagePayload(title=title, message=message)
        )

    def _show_service_status(self, message: str) -> None:
        self._publish_event(UIEvents.UI_SET_STATUS, payloads.StatusPayload(message=message))

    def _update_service_button(self, button: str, state: str) -> None:
        self._publish_event(
            UIEvents.UI_UPDATE_BUTTON_STATE,
            payloads.UpdateButtonStatePayload(button_name=button, state=state),
        )

    def _setup_event_listeners(self):
        """Setup event listeners for coordination."""
        if not self.event_bus:
            return

        # Listen for zone saving events to resume pending recording
        self.event_bus.subscribe(UIEvents.ZONE_SAVE_ARENA, self._on_zone_saved)

    def _on_zone_saved(self, data: payloads.EventPayload | None = None) -> None:
        """Handle zone saved event to resume pending recording."""
        if not self.live_calibration_coordinator.pending_zone_confirmation:
            return

        # Só retoma (e só reseta a flag COMPARTILHADA) quando ESTE coordinator
        # realmente possui uma gravação pendente. Sem ``_pending_recording_context``,
        # a sessão pendente pertence ao ``LiveCameraSessionCoordinator`` (fluxo
        # live, retomado por ``LIVE_RECORDING_RESUME_REQUESTED`` do botão
        # "Iniciar Gravação"/"Concluir"). Nesse caso, clicar "Salvar Edição"
        # (que publica ZONE_SAVE_ARENA) NÃO pode ser
        # tratado como confirmação de zonas: resetar a flag aqui corrompia o
        # handshake live, disparava o caminho de gravação errado e fazia a
        # auto-detecção reaparecer por cima da edição do usuário.
        if not self._pending_recording_context:
            log.debug(
                "recording_session_coordinator.zone_saved.ignored_no_local_context",
            )
            return

        log.info("recording_session_coordinator.zone_saved.resuming_recording")

        # Reset flag
        self.live_calibration_coordinator.pending_zone_confirmation = False

        # Resume recording (context is guaranteed present at this point).
        if self._pending_recording_context:
            context = self._pending_recording_context

            # CRITICAL: Detect if we are in a live project workflow to enable Live Analysis dispatch
            if self.project_manager.get_project_type() == "live":
                context["is_live_analysis"] = True
                log.info("recording_session_coordinator.zone_saved.promoted_to_live_analysis")

            output_path = context.get("output_folder")

            # CRITICAL: Mark as live analysis to use integrated canvas (not external window)
            context["use_external_preview"] = False

            # Use after() to ensure UI thread is free and avoid recursion
            if self.view and hasattr(self.view, "root"):
                self.view.root.after(
                    500,
                    lambda: self.start_recording(
                        context=context, output_path=output_path, zones_validated=True
                    ),
                )
            else:
                self.start_recording(context=context, output_path=output_path, zones_validated=True)

    def __repr__(self) -> str:
        """Return string representation of RecordingSessionCoordinator."""
        return (
            f"<RecordingSessionCoordinator("
            f"recording={self.is_recording()}, "
            f"has_arduino={self.arduino_manager is not None}"
            f")>"
        )
