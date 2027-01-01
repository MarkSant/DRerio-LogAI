"""Live Camera Session Coordinator - Phase 4.7 Decomposition.

Extracted from SessionCoordinator (Phase 3).

Responsibilities:
    - Live camera session lifecycle (start/stop/info)
    - Session configuration from dialogs
    - Live project recording sessions (from grid)
    - Batch session registration with LiveBatchCoordinator

Architecture:
    - Zero MainViewModel dependency
    - Pure dependency injection pattern
    - Delegates to LiveCameraService
    - Publishes events via EventBus
    - Updates StateManager for state tracking
"""

from __future__ import annotations

import datetime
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
from zebtrack.core.services.processing_interval_resolver import (
    resolve_processing_intervals,
    resolve_processing_offset,
)
from zebtrack.core.state_manager import StateCategory
from zebtrack.i18n import _
from zebtrack.ui import payloads
from zebtrack.ui.event_bus_v2 import Event, UIEvents
from zebtrack.ui.sentinels import (
    day_prefix,
    no_day_label,
    no_group_label,
    not_reported_label,
)
from zebtrack.utils.report_files import has_summary_excel_output

if TYPE_CHECKING:
    from zebtrack.coordinators.live_batch_coordinator import LiveBatchCoordinator
    from zebtrack.coordinators.live_calibration_coordinator import LiveCalibrationCoordinator
    from zebtrack.core.project.project_manager import ProjectManager
    from zebtrack.core.recording.live_camera_service import LiveCameraService
    from zebtrack.core.services.detector_service import DetectorService
    from zebtrack.core.state_manager import StateManager
    from zebtrack.settings import Settings
    from zebtrack.ui.event_bus_v2 import EventBusV2

log = structlog.get_logger()

LIVE_PROFILE_TOOLTIP_FALLBACK = "default"


def live_profile_display_default() -> str:
    """Label shown when a live session uses the project's default profile.

    A function, not a module constant: a constant would translate at import
    time, before a language has been installed.
    """
    return _("project default (default)")


# =============================================================================
# EXCEPTIONS
# =============================================================================


class LiveCameraSessionCoordinatorError(CoordinatorError):
    """Base exception for LiveCameraSessionCoordinator errors."""

    pass


# =============================================================================
# MAIN COORDINATOR
# =============================================================================


class TrialFolderError(LiveCameraSessionCoordinatorError):
    """A trial session's ``Tentativa_N/`` folder could not be resolved (TASK-089 S5)."""


class LiveCameraSessionCoordinator(BaseCoordinator):
    """Coordinator for live camera session lifecycle management.

    Phase 4.7 Decomposition — extracted from SessionCoordinator.

    Responsibilities:
        - Start/stop live camera analysis sessions
        - Session configuration from dialogs (start_live_camera_analysis)
        - Config-based session start (start_session_from_config)
        - Live project sessions from grid (start_live_project_session)
        - Batch session registration with LiveBatchCoordinator
    """

    def __init__(
        self,
        state_manager: StateManager,
        live_camera_service: LiveCameraService,
        project_manager: ProjectManager,
        detector_service: DetectorService,
        settings_obj: Settings,
        live_calibration_coordinator: LiveCalibrationCoordinator,
        event_bus: EventBusV2 | None = None,
        live_batch_coordinator: LiveBatchCoordinator | None = None,
        # UI components (temporary - being phased out)
        root: Any = None,
        view: Any = None,
    ):
        """Initialize LiveCameraSessionCoordinator with pure dependency injection.

        Args:
            state_manager: StateManager for centralized state tracking
            live_camera_service: LiveCameraService for live camera operations
            project_manager: ProjectManager for project data and zones
            detector_service: DetectorService for detection configuration
            settings_obj: Settings configuration object
            live_calibration_coordinator: For zone validation before recording
            event_bus: EventBus for UI notifications (optional)
            live_batch_coordinator: For batch session tracking (optional)
            root: Tkinter root window (legacy, being phased out)
            view: GUI view instance (legacy, being phased out)

        Note:
            CRITICAL: NEVER pass MainViewModel. All dependencies must be explicit.
        """
        super().__init__(state_manager=state_manager, event_bus=event_bus)

        # Core services
        self.live_camera_service = live_camera_service
        self.project_manager = project_manager
        self.detector_service = detector_service
        self.settings = settings_obj
        self.live_calibration_coordinator = live_calibration_coordinator
        self.live_batch_coordinator = live_batch_coordinator

        # UI components (temporary - being phased out)
        self.root = root
        self.view = view

        # Last published UI context for live-session completion restore.
        self._last_live_analysis_metadata: dict[str, Any] = {}
        self._last_live_experiment_id: str | None = None
        self._suppress_service_stop_callback = False

        # Session state
        self._active_live_session_id: str | None = None
        self._active_wizard_data: dict | None = None

        # Pending session state — populated when ensure_zones_before_recording()
        # defers (user must finish the polygon in the zone tab). The zone-tab
        # "▶️ Iniciar Gravação" button publishes LIVE_RECORDING_RESUME_REQUESTED
        # which triggers _on_resume_requested → resumes the stored call with
        # zones_validated=True.
        self._pending_live_context: dict[str, Any] | None = None
        #: ``model_selection`` as it was before this project's session touched it.
        #:
        #: Starting a live project session writes ``animal_method`` /
        #: ``aquarium_method`` / ``use_openvino`` into the SHARED settings and
        #: never put them back, so the project's choices became the defaults of
        #: whatever flow ran next. Captured on the first write, restored when the
        #: project goes away.
        self._model_selection_before_session: dict[str, Any] | None = None
        self._pending_live_kind: str | None = None  # "project" or "config"

        # Sessão armada aguardando o código 1 do Arduino (modo de gatilho
        # externo). Campo SEPARADO de ``_pending_live_context``: uma sessão pode
        # precisar dos dois portões em sequência (desenhar zonas e só então
        # esperar o sinal), e compartilhar o slot faria o segundo apagar o
        # primeiro. Ver ``_external_trigger_allows_start``.
        self._pending_trigger_context: dict[str, Any] | None = None
        # What the LAST ``start_live_project_session`` did (``live_start_outcome``):
        # set on every return path, reset at the top of each call. Callers show
        # their generic "Failed to start" only on FAILED_SILENT.
        self.last_start_outcome: LiveStartOutcome | None = None
        # Id of the live session the Arduino's code 1 started. While that
        # session runs, its code 0 belongs HERE (end of protocol) — see
        # ``owns_arduino_events``. Reset by every other start; a stopped session
        # has no id, so it owns nothing.
        self._triggered_session_id: str | None = None

        # Injetado por ``di_registrations`` DEPOIS do bootstrap (o manager é
        # criado lá, e este coordinator é construído antes). Serve para checar
        # conectividade antes de armar o gatilho — ver ``_arduino_manager``.
        self.arduino_manager: Any = None

        # Subscribe to resume / cancel buttons published by the zone tab UI.
        if self.event_bus is not None:
            self.event_bus.subscribe(
                UIEvents.LIVE_RECORDING_RESUME_REQUESTED,
                self._on_resume_requested,  # type: ignore[arg-type]
            )
            self.event_bus.subscribe(UIEvents.LIVE_RECORDING_CANCELLED, self._on_resume_cancelled)  # type: ignore[arg-type]

        if hasattr(self.live_camera_service, "on_session_stopped"):
            self.live_camera_service.on_session_stopped = self._on_live_service_session_stopped

        log.info(
            "live_camera_session_coordinator.initialized",
            has_live_camera_service=live_camera_service is not None,
        )

    def _on_project_manager_replaced(self, data: Any) -> None:
        """Adopt the new ProjectManager and drop the pending-session handshakes.

        Without this the coordinator keeps its constructor-time manager after a
        project close, and ``_resolve_session_paths`` lands the next live session's
        output inside the CLOSED project's directory.

        The pending contexts are cleared because they reference a project that is
        gone: resuming them would start a recording against stale paths and stale
        zone data. A handshake that can no longer be honoured must not survive into
        the next session — an armed trigger from the previous project would fire on
        the wrong run.
        """
        new_manager = (
            data.get("new_manager")
            if isinstance(data, dict)
            else getattr(data, "new_manager", None)
        )
        if not new_manager:
            return

        self.project_manager = new_manager
        self._pending_live_context = None
        self._pending_live_kind = None
        self._pending_trigger_context = None
        self._active_live_session_id = None
        self._triggered_session_id = None
        self._active_wizard_data = None
        self._restore_model_selection()

        log.info("live_camera_session_coordinator.project_manager_replaced")

    def _remember_model_selection(self) -> None:
        """Snapshot ``model_selection`` before this session overwrites it.

        Only the FIRST call in a project's lifetime records anything: later
        sessions of the same project must not overwrite the pre-project value
        with a mid-project one.
        """
        if getattr(self, "_model_selection_before_session", None) is not None:
            return
        model_selection = getattr(self.settings, "model_selection", None)
        if model_selection is None:
            return
        self._model_selection_before_session = {
            "animal_method": model_selection.animal_method,
            "aquarium_method": model_selection.aquarium_method,
            "use_openvino": model_selection.use_openvino,
        }

    def _restore_model_selection(self) -> None:
        """Put back what the project's sessions overwrote.

        Mirrors ``MultiAquariumCoordinator.temporary_mode``: a project-scoped
        write to the shared settings has to be undone when the project goes, or
        it becomes the next flow's default.
        """
        # ``getattr``: the close hook must survive a coordinator that never ran
        # its ``__init__`` (tests build it with ``object.__new__``). A project
        # close is not a place to raise over a bookkeeping attribute.
        remembered = getattr(self, "_model_selection_before_session", None)
        self._model_selection_before_session = None
        if not remembered:
            return
        model_selection = getattr(self.settings, "model_selection", None)
        if model_selection is None:
            return
        for field, value in remembered.items():
            try:
                setattr(model_selection, field, value)
            # except Exception justified: settings validation must never block a
            # project close; the stale value is cosmetic next to a wedged close.
            except Exception:
                log.warning(
                    "live_camera_session_coordinator.model_selection_restore_failed",
                    field=field,
                    exc_info=True,
                )
        log.info(
            "live_camera_session_coordinator.model_selection_restored",
            **remembered,
        )

    # =============================================================================
    # PENDING-SESSION HANDSHAKE (zone-tab "Iniciar Gravação" button)
    # =============================================================================

    def _publish_pending(self, ctx: dict[str, Any]) -> None:
        """Publish LIVE_RECORDING_PENDING for the supplied context.

        Reads ``last_polygon_source`` from the calibration coordinator so the
        downstream UI / completion metadata reflects whether the polygon was
        auto-detected or drawn manually.
        """
        if self.event_bus is None:
            return
        source = "manual"
        try:
            calib_source = self.live_calibration_coordinator.last_polygon_source
            if calib_source:
                source = calib_source
        except AttributeError:
            pass

        self.event_bus.publish(
            Event(
                type=UIEvents.LIVE_RECORDING_PENDING,
                data=payloads.LiveRecordingPendingPayload(
                    experiment_id=str(ctx.get("experiment_id", "")),
                    group=ctx.get("group"),
                    day=ctx.get("day"),
                    subject_id=ctx.get("subject"),
                    polygon_source=source,
                ),
                source="LiveCameraSessionCoordinator._publish_pending",
            )
        )

    def _on_resume_requested(
        self, payload: payloads.LiveRecordingResumeRequestedPayload | None = None
    ) -> None:
        """Resume a deferred live session after the user finishes the polygon."""
        if self._pending_live_context is None or self._pending_live_kind is None:
            log.info("live_camera_session_coordinator.resume.no_pending_context")
            return

        # Clear the calibration-coordinator pending flag so future calls bypass
        # the dialog gate and proceed directly to recording.
        try:
            self.live_calibration_coordinator.pending_zone_confirmation = False
        except AttributeError:
            pass

        ctx = self._pending_live_context
        kind = self._pending_live_kind
        self._pending_live_context = None
        self._pending_live_kind = None

        log.info(
            "live_camera_session_coordinator.resume.replaying",
            kind=kind,
            experiment_id=ctx.get("experiment_id"),
        )

        # Use root.after(0, ...) so we yield the Tk thread before re-entering
        # the recording start flow (which itself may dispatch UI events).
        def _replay() -> None:
            try:
                if kind == "project":
                    self.start_live_project_session(
                        day=ctx["day_int"],
                        group=ctx["group"],
                        subject=ctx["subject"],
                        duration_s=ctx.get("duration_s"),
                        camera_index_override=ctx.get("camera_index_override"),
                        camera_friendly_name_override=ctx.get("camera_friendly_name_override"),
                        zones_validated=True,
                        # The trial resolved before the deferral: re-arming must not
                        # re-suggest it (TASK-089, CONTRACTS §4.1).
                        **self._replay_trial_kwargs(ctx),
                    )
                elif kind == "config":
                    self.start_session_from_config(
                        config=ctx["config"],
                        zones_validated=True,
                    )
            # except Exception justified: replay invokes coordinator + service
            # subsystems with heterogeneous failure modes; log and surface to UI.
            except Exception as exc:
                log.error(
                    "live_camera_session_coordinator.resume.failed",
                    error=str(exc),
                    exc_info=True,
                )
                if self.event_bus is not None:
                    self.event_bus.publish(
                        Event(
                            type=UIEvents.UI_SHOW_ERROR,
                            data=payloads.MessagePayload(
                                title=_("Error resuming the recording"),
                                message=_("Failed to start the recording: {error}").format(
                                    error=exc
                                ),
                            ),
                        )
                    )

        if self.root is not None:
            self.root.after(0, _replay)
        else:
            _replay()

    def _resolve_session_paths(
        self,
        *,
        experiment_id: str | None = None,
        group: str | None = None,
        day: str | None = None,
        subject: str | None = None,
        override: Path | str | None = None,
        trial: int | None = None,
    ) -> tuple[Path | str | None, str | None]:
        """Resolve ``(output_base_dir, session_folder_name)`` for a live session.

        Three regimes:

        1. **Explicit override**: caller pre-computed the base dir → return it
           as-is, no folder-name override (session manager applies its legacy
           ``{experiment_id}_{timestamp}`` pattern).
        2. **Project + full metadata** (group / day / subject all present):
           use ``project_manager.resolve_results_directory`` to land inside
           ``<project>/Grupo_X/Dia_Y/Sujeito_Z/`` so live results sit beside
           pre-recorded results for the same subject. Folder name becomes
           ``live_{timestamp}`` to avoid colliding with pre-recorded files.
        3. **Project only** (missing metadata): fall back to
           ``<project>/live_analysis_sessions/`` with the legacy pattern so
           the folder still sits inside the project (resolving the CWD bug)
           without inventing a hierarchy that doesn't make sense yet.
        4. **No project**: return ``(None, None)``; ``LiveSessionManager``
           uses its CWD-relative default.

        A ``trial`` (a project with ``trials_per_day``, TASK-089) rides in the
        metadata handed to the resolver, which reads it as explicit and appends
        ``Tentativa_N/``: ``<project>/Grupo_X/Dia_Y/Sujeito_Z/Tentativa_N/live_<ts>/``.
        ``None`` passes exactly the metadata it always passed.

        A trial session NEVER falls back (regimes 3 and 4): a folder outside its
        ``Tentativa_N/`` is counted by nothing while its entry claims the trial.
        Anything short of the hierarchical folder raises :class:`TrialFolderError`.
        """
        if override is not None:
            return override, None

        project_path = getattr(self.project_manager, "project_path", None)
        if not project_path:
            if trial is not None:
                raise TrialFolderError("no project folder")
            return None, None

        # Hierarchical layout — requires all three fields so the resolver
        # doesn't fall back to "Grupo_Sem_Grupo/Dia_Indefinido/..." which
        # would be confusing.
        if group and day and subject and experiment_id:
            try:
                design: dict[str, Any] = {
                    "group": group,
                    "day": day,
                    "subject_id": subject,
                }
                live_trial.stamp_session_trial(design, trial)
                hierarchical = self.project_manager.resolve_results_directory(
                    experiment_id,
                    metadata=design,
                )
                timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                return Path(hierarchical), f"live_{timestamp}"
            # except Exception justified: metadata resolution touches user data
            # and may raise on malformed entries; fall back to legacy layout.
            except Exception as exc:
                log.warning(
                    "live_camera_session_coordinator.resolve_session_paths.hierarchical_failed",
                    experiment_id=experiment_id,
                    error=str(exc),
                )
                if trial is not None:
                    raise TrialFolderError(str(exc)) from exc

        if trial is not None:
            raise TrialFolderError("incomplete session metadata")
        return Path(project_path) / "live_analysis_sessions", None

    def _on_resume_cancelled(
        self, payload: payloads.LiveRecordingCancelledPayload | None = None
    ) -> None:
        """Discard the pending live session (user clicked "Cancelar Sessão")."""
        if self._pending_live_context is None:
            return
        log.info(
            "live_camera_session_coordinator.resume.cancelled",
            experiment_id=self._pending_live_context.get("experiment_id"),
        )
        self._pending_live_context = None
        self._pending_live_kind = None
        try:
            self.live_calibration_coordinator.pending_zone_confirmation = False
            self.live_calibration_coordinator.clear_last_polygon_source()
        except AttributeError:
            pass

    @staticmethod
    def _format_day_label_for_metadata(day_value: Any) -> str | None:
        """Build a stable ``day_label`` string from raw day metadata."""
        if day_value in (None, "", "None"):
            return None

        text = str(day_value).strip()
        if not text:
            return None

        lower_text = text.lower()
        # Both prefixes are the stored Portuguese spelling of a day, stripped
        # off inherited metadata before the localized prefix is applied below.
        if lower_text.startswith("dia_"):
            text = text[4:]
        elif lower_text.startswith("dia "):  # i18n: not-ui — stored metadata prefix
            text = text[4:]

        text = text.strip()
        if not text:
            return None

        return f"{day_prefix()} {text}"

    def _resolve_live_analysis_profile_name(self, metadata: dict[str, Any]) -> str:
        """Resolve the profile label that should be shown for a live session."""
        profile_name = None

        try:
            resolved = self.project_manager.resolve_analysis_profile(metadata)
            if isinstance(resolved, dict):
                candidate = resolved.get("name")
                if candidate not in (None, ""):
                    text = str(candidate).strip()
                    if text:
                        profile_name = text
        except Exception:
            log.debug(
                "live_camera_session_coordinator.resolve_analysis_profile.failed",
                exc_info=True,
            )

        project_data = getattr(self.project_manager, "project_data", {}) or {}
        if not isinstance(project_data, dict):
            project_data = {}

        fallback = (
            project_data.get("analysis_profile")
            or project_data.get("active_profile")
            or LIVE_PROFILE_TOOLTIP_FALLBACK
        )
        fallback_text = str(fallback).strip() or LIVE_PROFILE_TOOLTIP_FALLBACK
        if profile_name:
            return profile_name
        if fallback_text.lower() == LIVE_PROFILE_TOOLTIP_FALLBACK:
            return live_profile_display_default()
        return fallback_text

    def _apply_live_analysis_metadata_to_ui(self, metadata: dict[str, Any]) -> None:
        """Apply live metadata directly on the Tk thread as a fallback to event delivery."""
        controller = getattr(self.view, "analysis_view_controller", None) if self.view else None
        widget = getattr(self.view, "analysis_display_widget", None) if self.view else None

        if controller is None and widget is None:
            return

        def _apply() -> None:
            if controller is not None:
                controller.update_analysis_metadata(metadata=metadata)

            if widget is not None:
                group_value = metadata.get("group") or metadata.get("group_display_name")
                day_value = metadata.get("day_label") or metadata.get("day")
                subject_value = metadata.get("subject") or metadata.get("subject_id")
                widget.set_metadata(
                    group=str(group_value or no_group_label()),
                    day=str(day_value or no_day_label()),
                    subject=str(subject_value or not_reported_label()),
                    profile=str(metadata.get("profile") or live_profile_display_default()),
                    trial=live_trial.session_trial(metadata),
                )

        if self.root is not None:
            self.root.after(0, _apply)
        else:
            _apply()

    def _prepare_analysis_tab_for_live_session(self) -> None:
        """Prepara a aba "Análise" para QUALQUER nova sessão ao vivo.

        Deve ser chamado por TODOS os pontos de entrada que iniciam sessão
        (``start_live_session``, ``start_live_session_from_config`` e
        ``start_live_project_session`` — este último é o fluxo do grid de
        projetos ao vivo). A correção original ficava só em
        ``start_live_session``, então o fluxo de projeto continuava com o
        preview congelado na 2ª gravação (canvas sem re-inscrição e
        ``analysis_active`` desligado pela pós-análise do vídeo anterior).

        A lógica vive em ``live_session_ui_prep`` (compartilhada com
        ``RecordingSessionCoordinator``, que despacha gravações temporizadas
        de projeto live para o mesmo canvas integrado).
        """
        self._reset_live_progress_display()
        self._resubscribe_canvas_live_frames()
        self._activate_live_analysis_view()

    def _reset_live_progress_display(self) -> None:
        """Zera os contadores de progresso da aba Análise (ver live_session_ui_prep)."""
        live_session_ui_prep.reset_live_progress_display(self.view, self.root)

    def _resubscribe_canvas_live_frames(self) -> None:
        """Re-inscreve o canvas em UI_UPDATE_LIVE_FRAME (ver live_session_ui_prep)."""
        live_session_ui_prep.resubscribe_canvas_live_frames(getattr(self, "view", None))

    def _activate_live_analysis_view(self) -> None:
        """Religa ``gui.analysis_active`` e reabre a aba (ver live_session_ui_prep)."""
        live_session_ui_prep.activate_live_analysis_view(getattr(self, "view", None), self.root)

    def _emit_processing_count_event(self, count: int) -> None:
        """Publica só o evento do card "Processando" (sem mexer no estado).

        Use quando ``active_processing_count`` já foi atualizado junto de outra
        mudança de processing-state no MESMO ``_update_state`` (ex.: parada).
        """
        self._publish_event(
            UIEvents.UI_UPDATE_PROCESSING_COUNT,
            payloads.ProcessingCountPayload(count=count),
        )

    def _publish_active_processing_count(self, count: int) -> None:
        """Espelha o nº de aquários ao vivo no card "Processando" (e no estado).

        Cada sessão ao vivo cobre um aquário/sujeito (``animals_per_aquarium``
        conta como 1), então ``count`` é ``1`` durante a sessão e ``0`` ao parar.
        ``active_processing_count`` é a única mudança de processing-state aqui
        (start confirmado), então o update isolado mantém o snapshot coerente.
        """
        self._update_state(StateCategory.PROCESSING, active_processing_count=count)
        self._emit_processing_count_event(count)

    def _finalize_live_session_ui(
        self,
        *,
        cancelled: bool,
        publish_refresh: bool,
        service_success: bool = True,
    ) -> bool:
        """Finalize analysis-tab UI and coordinator state after live-session stop."""
        experiment_id = self._last_live_experiment_id
        self._active_live_session_id = None
        # The manual stop suppresses the service callback: forget here as well.
        live_trial.forget_started_trials(self.project_manager)
        # Zera o card "Processando" no MESMO update da parada (funil único) para
        # não expor snapshot incoerente (sessão inativa mas contador ainda >0).
        self._update_state(
            StateCategory.PROCESSING,
            is_live_session_active=False,
            active_processing_count=0,
        )
        self._emit_processing_count_event(0)

        self._publish_event(UIEvents.LIVE_SESSION_STOPPED, payloads.EmptyPayload())

        completion_step = (
            _("Live session interrupted.") if cancelled else _("Live session finished.")
        )
        status_text = _("Analysis interrupted.") if cancelled else _("Analysis finished.")

        self._publish_live_task_status(
            experiment_id=experiment_id,
            step=completion_step,
            progress_fraction=1.0,
        )
        self._set_live_analysis_ui_state(
            status_text=status_text,
            experiment_id=experiment_id,
            task_step=completion_step,
            switch_to_analysis=True,
            show_progress=False,
            disable_cancel=True,
            restore_metadata=True,
            live_controls=False,
        )

        if self._last_live_analysis_metadata:
            self._apply_live_analysis_metadata_to_ui(self._last_live_analysis_metadata)

        if self.event_bus:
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
            log.info("live_camera_session_coordinator.stop_live_session.buttons_restored")

        if hasattr(self, "view") and self.view and hasattr(self.view, "hide_progress_bar"):
            if self.root:
                self.root.after(0, self.view.hide_progress_bar)
                log.info("live_camera_session_coordinator.stop_live_session.progress_bar_hidden")
            else:
                self.view.hide_progress_bar()

        if hasattr(self, "view") and self.view and hasattr(self.view, "canvas_manager"):
            log.info("live_camera_session_coordinator.stop_live_session.unsubscribing_canvas")
            self.view.canvas_manager.unsubscribe_from_live_frames()
        else:
            log.warning(
                "live_camera_session_coordinator.stop_live_session.cannot_unsubscribe",
                has_view=hasattr(self, "view") and self.view is not None,
                has_canvas=hasattr(self.view, "canvas_manager")
                if hasattr(self, "view") and self.view
                else False,
            )

        # Só registra o lote em uma conclusão real. Em cancelamento manual
        # (``cancelled=True``) a sessão é descartada: a pasta já foi apagada por
        # ``stop_session(cancelled=True)`` e nada deve aparecer como tendo
        # arena/trajetória/relatório no projeto.
        if service_success and not cancelled and self._active_wizard_data:
            self._register_batch_session()

        if service_success:
            try:
                from zebtrack.core.project.video_manager import VideoManager

                VideoManager.clear_scan_cache()
            except Exception:
                log.debug(
                    "live_camera_session_coordinator.scan_cache_invalidate.failed",
                    exc_info=True,
                )

        if service_success and publish_refresh and self.event_bus is not None:
            self.event_bus.publish(
                Event(
                    type=UIEvents.PROJECT_VIEWS_REFRESH_REQUESTED,
                    data=payloads.ProjectViewsRefreshRequestedPayload(
                        reason="live_session_completed",
                        immediate=True,
                    ),
                    source="LiveCameraSessionCoordinator.stop_live_session",
                )
            )
            self.event_bus.publish(
                Event(
                    type=UIEvents.VIDEO_TREE_REFRESH_REQUESTED,
                    data=payloads.VideoTreeRefreshRequestedPayload(),
                    source="LiveCameraSessionCoordinator.stop_live_session",
                )
            )
            log.info("live_camera_session_coordinator.stop_live_session.refresh_published")

        log.info(
            "live_camera_session_coordinator.stop_live_session.success",
            success=service_success,
            cancelled=cancelled,
        )
        return service_success

    def _on_live_service_session_stopped(self, cancelled: bool) -> None:
        """Handle service-level automatic stop so the analysis tab reaches a final state."""
        # Any stop of the shared service, the legacy start path's sessions included:
        # the trial it was recording is in progress no more (S5 review round 2).
        live_trial.forget_started_trials(self.project_manager)
        if self._suppress_service_stop_callback or not self.is_live_session_active():
            return

        self._finalize_live_session_ui(
            cancelled=cancelled,
            publish_refresh=True,
            service_success=True,
        )

    def _publish_live_task_status(
        self,
        *,
        experiment_id: str | None = None,
        step: str | None = None,
        progress_fraction: float | None = None,
    ) -> None:
        """Publish live-session task text through the shared analysis task channel."""
        if self.event_bus is None:
            return

        self.event_bus.publish(
            Event(
                type=UIEvents.UI_UPDATE_ANALYSIS_TASK_STATUS,
                data=payloads.AnalysisTaskStatusPayload(
                    experiment_id=experiment_id,
                    step=step,
                    progress_fraction=progress_fraction,
                ),
                source="LiveCameraSessionCoordinator._publish_live_task_status",
            )
        )

    def _set_live_analysis_ui_state(
        self,
        *,
        status_text: str,
        experiment_id: str | None = None,
        task_step: str | None = None,
        switch_to_analysis: bool = False,
        show_progress: bool = False,
        disable_cancel: bool = False,
        restore_metadata: bool = False,
        live_controls: bool | None = None,
    ) -> None:
        """Apply live-session UI state on the Tk thread using legacy view refs.

        ``live_controls`` liga/desliga o par "Encerrar e Salvar" / "Cancelar" da
        aba Análise. ``None`` = não mexer (usado nos estados de pré-início, em
        que a sessão ainda pode falhar ao arrancar).
        """
        controller = getattr(self.view, "analysis_view_controller", None) if self.view else None
        widget = getattr(self.view, "analysis_display_widget", None) if self.view else None

        if controller is None and widget is None:
            return

        def _apply() -> None:
            if controller is not None:
                if switch_to_analysis:
                    controller.switch_to_analysis_view()
                controller.set_analysis_status(status_text)
                if task_step is not None:
                    controller.update_analysis_task_status(
                        index=None,
                        total=None,
                        experiment_id=experiment_id,
                        step=task_step,
                    )
                if restore_metadata and self._last_live_analysis_metadata:
                    controller.update_analysis_metadata(metadata=self._last_live_analysis_metadata)

            if widget is not None:
                if show_progress:
                    widget.show_progress()
                if disable_cancel:
                    widget.disable_cancel_button()
                if live_controls is not None and hasattr(widget, "set_live_session_controls"):
                    widget.set_live_session_controls(live_controls)

        if self.root is not None:
            if restore_metadata:
                self.root.after(0, lambda: self.root.after(0, _apply))
            else:
                self.root.after(0, _apply)
        else:
            _apply()

    def _publish_live_analysis_metadata(
        self,
        *,
        experiment_id: str,
        camera_index: int,
        group: Any = None,
        day: Any = None,
        subject: Any = None,
        trial: int | None = None,
    ) -> None:
        """Publish analysis metadata for live sessions.

        Preference order:
        1. Active video entry metadata (when available)
        2. Session metadata passed by the live start flow

        ``trial`` is the one the start already resolved, never the active video's:
        that video may be an earlier trial, and resolving again after the session
        started would suggest the NEXT trial (``note_trial_started``).
        """
        if self.event_bus is None:
            return

        metadata: dict[str, Any] = {}

        active_video = self.project_manager.get_active_zone_video()
        if active_video:
            active_entry = self.project_manager.find_video_entry(path=active_video)
            if active_entry:
                metadata.update(dict(active_entry.get("metadata") or {}))
                for key in ("group", "group_display_name", "day", "subject"):
                    value = active_entry.get(key)
                    if value not in (None, "") and key not in metadata:
                        metadata[key] = value

        if metadata.get("group") in (None, "") and group not in (None, ""):
            metadata["group"] = group
            metadata.setdefault("group_display_name", str(group))

        if metadata.get("day") in (None, "") and day not in (None, ""):
            metadata["day"] = day

        if metadata.get("subject") in (None, "") and subject not in (None, ""):
            metadata["subject"] = subject
            metadata.setdefault("subject_id", subject)

        if metadata.get("day_label") in (None, ""):
            day_label = self._format_day_label_for_metadata(metadata.get("day"))
            if day_label:
                metadata["day_label"] = day_label

        profile_name = metadata.get("profile")
        if profile_name in (None, "", "None"):
            metadata["profile"] = self._resolve_live_analysis_profile_name(metadata)
        else:
            normalized_profile = str(profile_name).strip()
            metadata["profile"] = (
                normalized_profile
                if normalized_profile
                else self._resolve_live_analysis_profile_name(metadata)
            )

        trial_policy.set_trial({"metadata": metadata}, trial)

        metadata.setdefault("experiment_id", experiment_id)
        metadata.setdefault("camera_index", camera_index)
        self._last_live_analysis_metadata = dict(metadata)
        self._last_live_experiment_id = experiment_id

        log.info(
            "live_camera_session_coordinator.publish_analysis_metadata",
            experiment_id=experiment_id,
            metadata_keys=list(metadata.keys()),
            group=metadata.get("group"),
            day=metadata.get("day"),
            subject=metadata.get("subject"),
        )
        self.event_bus.publish(
            Event(
                type=UIEvents.UI_UPDATE_ANALYSIS_METADATA,
                data=payloads.AnalysisMetadataPayload(metadata=metadata),
                source="LiveCameraSessionCoordinator._publish_live_analysis_metadata",
            )
        )
        self._apply_live_analysis_metadata_to_ui(metadata)

        # Audit Erro 5 round 4 (2026-05-25): publish the processing mode so
        # the "Modo de rastreamento" label reflects the project config
        # (single-subject for 1 animal/aquarium vs multi-track for 2+).
        # Without this, the label defaults to MULTI_TRACK regardless of
        # what the wizard recorded under ``animals_per_aquarium``. We pick
        # the mode based on the same rules ``_resolve_single_animal_mode``
        # uses in MultiAquariumCoordinator, kept local here to avoid the
        # cross-coordinator dependency.
        try:
            from zebtrack.core.video.processing_mode import ProcessingReport

            mode = self._resolve_live_processing_mode()
            if mode is not None:
                self.event_bus.publish(
                    Event(
                        type=UIEvents.UI_UPDATE_PROCESSING_MODE,
                        data=payloads.UpdateProcessingModePayload(
                            report=ProcessingReport(
                                mode=mode,
                                source="LiveCameraSessionCoordinator.publish_metadata",
                            )
                        ),
                        source="LiveCameraSessionCoordinator._publish_live_analysis_metadata",
                    )
                )
                log.info(
                    "live_camera_session_coordinator.publish_processing_mode",
                    mode=mode.name,
                )
        # except Exception justified: telemetry must not block recording.
        except Exception:
            log.debug(
                "live_camera_session_coordinator.publish_processing_mode.failed",
                exc_info=True,
            )

    def _resolve_live_processing_mode(self):
        """Determine SINGLE_SUBJECT vs MULTI_TRACK from project data.

        Delegates to ``single_subject_policy.resolve_project_single_subject``,
        the rule the tracker itself is configured with (#649). Logs which key
        resolved the mode, or which keys were present when none did.
        """
        from zebtrack.core.services.single_subject_policy import (
            resolve_project_single_subject,
        )
        from zebtrack.core.video.processing_mode import ProcessingMode

        project_data = getattr(self.project_manager, "project_data", {}) or {}
        # The same rule the tracker is configured with (#649), so the label
        # never says "single subject" while the tracker runs multi, or back.
        decision = resolve_project_single_subject(project_data)
        if decision is None:
            log.warning(
                "live_camera.processing_mode.keys_checked_no_match",
                keys_present=sorted(project_data),
            )
            return None

        mode = ProcessingMode.SINGLE_SUBJECT if decision.single else ProcessingMode.MULTI_TRACK
        log.info(
            "live_camera.processing_mode.resolved",
            source=decision.source,
            value=decision.value,
            mode=str(mode),
        )
        return mode

    def validate_dependencies(self) -> bool:
        """Validate that required dependencies are present.

        Returns:
            bool: True if all required dependencies are present

        Raises:
            CoordinatorValidationError: If required dependencies are missing
        """
        if self.live_camera_service is None:
            raise CoordinatorValidationError(
                "LiveCameraService is required but was None",
                context={
                    "coordinator": "LiveCameraSessionCoordinator",
                    "missing_dependency": "live_camera_service",
                },
            )
        if self.project_manager is None:
            raise CoordinatorValidationError(
                "ProjectManager is required but was None",
                context={
                    "coordinator": "LiveCameraSessionCoordinator",
                    "missing_dependency": "project_manager",
                },
            )
        return True

    # =============================================================================
    # LIVE SESSION LIFECYCLE
    # =============================================================================

    def start_live_session(
        self,
        camera_index: int = 0,
        duration_s: float = 60.0,
        experiment_id: str | None = None,
        analysis_interval_frames: int = 1,
        display_interval_frames: int = 1,
        record_video: bool = True,
        output_base_dir: Path | str | None = None,
        wizard_data: dict | None = None,
    ) -> bool:
        """Start a live camera analysis session.

        Zones are not a parameter: the session reads them from the project (the
        same source every live entry point uses), never from the caller.

        Args:
            camera_index: Camera device index to use
            duration_s: Session duration in seconds
            experiment_id: Optional experiment identifier
            analysis_interval_frames: Analyze every N frames (default: 1 = every frame)
            display_interval_frames: Display every N frames (default: 1 = every frame)
            record_video: Whether to record video during session
            output_base_dir: Custom output directory (default: live_analysis_sessions/)
            wizard_data: Batch metadata for LiveBatchCoordinator (v2.3.0)

        Returns:
            True if session started successfully, False otherwise

        Raises:
            LiveCameraSessionCoordinatorError: If session cannot be started
        """
        # Validate dependencies
        if not self.validate_dependencies():
            raise CoordinatorValidationError(
                "Dependencies not valid",
                coordinator="LiveCameraSessionCoordinator",
                operation="start_live_session",
            )

        # Generate session ID if not provided
        if experiment_id is None:
            timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            experiment_id = f"live_session_{timestamp}"

        log.info(
            "live_camera_session_coordinator.start_live_session.begin",
            camera_index=camera_index,
            duration_s=duration_s,
            experiment_id=experiment_id,
        )

        try:
            # Check if session already active
            if self.is_live_session_active():
                raise LiveCameraSessionCoordinatorError(
                    "Live session already active",
                    coordinator="LiveCameraSessionCoordinator",
                    operation="start_live_session",
                    active_session=self._active_live_session_id,
                )

            # Validate inputs
            self._validate_type(camera_index, int, "camera_index")
            if camera_index < 0:
                raise ValueError("camera_index must be >= 0")

            self._validate_type(duration_s, (int, float), "duration_s")
            if duration_s <= 0:
                raise ValueError("duration_s must be > 0")

            # Update state to active
            self._update_state(
                StateCategory.PROCESSING,
                is_live_session_active=True,
                camera_index=camera_index,
                experiment_id=experiment_id,
                duration_s=duration_s,
            )

            # Store active session ID
            self._active_live_session_id = experiment_id
            self._triggered_session_id = None
            self._active_wizard_data = wizard_data or {}

            # Prepara a aba "Análise" (zera contadores, re-inscreve o canvas e
            # religa o modo de análise) — ver _prepare_analysis_tab_for_live_session.
            self._prepare_analysis_tab_for_live_session()

            # Extract animals_per_aquarium from wizard_data if available
            animals_per_aquarium = wizard_data.get("animals_per_aquarium", 1) if wizard_data else 1
            use_countdown = bool((wizard_data or {}).get("use_countdown", False))
            countdown_duration_s = int((wizard_data or {}).get("countdown_duration_s", 0) or 0)

            # v2.3.1: Build analysis_config with batch metadata for video registration
            analysis_config = None
            if wizard_data:
                analysis_config = {
                    "group": wizard_data.get("experimental_group"),
                    "day": wizard_data.get("experiment_day"),
                    "subject_id": wizard_data.get("subject_id"),
                    "camera_index": camera_index,
                }

            prestart_step = (
                _("Countdown to start the live analysis.")
                if use_countdown and countdown_duration_s > 0
                else _("Starting the live analysis.")
            )
            self._publish_live_analysis_metadata(
                experiment_id=experiment_id,
                camera_index=camera_index,
                group=(wizard_data or {}).get("experimental_group"),
                day=(wizard_data or {}).get("experiment_day"),
                subject=(wizard_data or {}).get("subject_id"),
            )
            self._publish_live_task_status(
                experiment_id=experiment_id,
                step=prestart_step,
            )
            self._set_live_analysis_ui_state(
                status_text=prestart_step,
                experiment_id=experiment_id,
                task_step=prestart_step,
                show_progress=True,
            )

            # Delegate to LiveCameraService
            resolved_base, session_folder = self._resolve_session_paths(
                experiment_id=experiment_id,
                group=(wizard_data or {}).get("experimental_group"),
                day=(wizard_data or {}).get("experiment_day"),
                subject=(wizard_data or {}).get("subject_id"),
                override=output_base_dir,
            )
            success = self.live_camera_service.start_session(
                camera_index=camera_index,
                duration_s=duration_s,
                experiment_id=experiment_id,
                analysis_interval_frames=analysis_interval_frames,
                # The caller fixed the interval; the offset follows the one rule (#638).
                analysis_offset_frames=resolve_processing_offset(
                    analysis_interval_frames,
                    getattr(self.project_manager, "project_data", None),
                    self.settings,
                ),
                display_interval_frames=display_interval_frames,
                record_video=record_video,
                output_base_dir=resolved_base,
                session_folder_name=session_folder,
                animals_per_aquarium=animals_per_aquarium,
                use_external_preview=False,  # Use integrated canvas in Analysis tab
                analysis_config=analysis_config,
                zones_validated=True,
                use_countdown=use_countdown,
                countdown_duration_s=countdown_duration_s,
                # Ad hoc: the window comes from the dialog config, never from Settings.
                analysis_window=(wizard_data or {}).get("analysis_window"),
            )

            if not success:
                # Revert state on failure
                self._active_live_session_id = None
                self._update_state(
                    StateCategory.PROCESSING,
                    is_live_session_active=False,
                )
                raise LiveCameraSessionCoordinatorError(
                    "LiveCameraService failed to start session",
                    coordinator="LiveCameraSessionCoordinator",
                    operation="start_live_session",
                )

            # Publish success event
            self._publish_event(
                UIEvents.LIVE_SESSION_STARTED,
                {
                    "experiment_id": experiment_id,
                    "camera_index": camera_index,
                    "duration_s": duration_s,
                },
            )
            # Card "Processando" ao vivo: 1 aquário em sessão.
            self._publish_active_processing_count(1)

            # FIX Bug 3: Enable cancel button in integrated canvas mode
            if self.view and hasattr(self.view, "show_progress_bar"):
                if self.root:
                    self.root.after(0, self.view.show_progress_bar)
                    log.info(
                        "live_camera_session_coordinator.start_live_session.cancel_button_enabled",
                        via="show_progress_bar",
                    )
                else:
                    self.view.show_progress_bar()

            log.info(
                "live_camera_session_coordinator.start_live_session.success",
                experiment_id=experiment_id,
            )

            self._publish_live_analysis_metadata(
                experiment_id=experiment_id,
                camera_index=camera_index,
                group=(wizard_data or {}).get("experimental_group"),
                day=(wizard_data or {}).get("experiment_day"),
                subject=(wizard_data or {}).get("subject_id"),
            )
            running_step = _("Live analysis in progress.")
            self._publish_live_task_status(
                experiment_id=experiment_id,
                step=running_step,
            )
            self._set_live_analysis_ui_state(
                status_text=running_step,
                experiment_id=experiment_id,
                task_step=running_step,
                show_progress=True,
                live_controls=True,
            )

            return True

        except ValueError as e:
            log.error(
                "live_camera_session_coordinator.start_live_session.validation_error",
                error=str(e),
            )
            raise LiveCameraSessionCoordinatorError(
                f"Validation error: {e!s}",
                coordinator="LiveCameraSessionCoordinator",
                operation="start_live_session",
            ) from e

        except Exception as e:  # except Exception justified: service boundary catch-all
            log.error(
                "live_camera_session_coordinator.start_live_session.failed",
                experiment_id=experiment_id,
                error=str(e),
                exc_info=True,
            )

            # Clean up on failure
            self._active_live_session_id = None
            self._update_state(
                StateCategory.PROCESSING,
                is_live_session_active=False,
            )

            raise LiveCameraSessionCoordinatorError(
                f"Failed to start live session: {e!s}",
                coordinator="LiveCameraSessionCoordinator",
                operation="start_live_session",
                experiment_id=experiment_id,
            ) from e

    def stop_live_session(self, *, discard: bool = True) -> bool:
        """Stop the current live camera session.

        Args:
            discard: ``True`` (default, comportamento histórico do botão
                "Cancelar") descarta a sessão — pasta apagada, lote não
                registrado, sem pós-análise. ``False`` encerra ANTES do tempo
                mas PRESERVA tudo: a gravação segue para a pós-análise normal
                (trajetória, ``.xlsx``, ``.docx``) como se o timer tivesse
                expirado. É o caminho de "Encerrar e Salvar" e o da parada
                pedida pelo gatilho externo — um "pare" do firmware é fim de
                protocolo, não descarte.

        Returns:
            True if session stopped successfully, False otherwise
        """
        log.info("live_camera_session_coordinator.stop_live_session.begin", discard=discard)

        try:
            # Check if session active
            if not self.is_live_session_active():
                log.warning("live_camera_session_coordinator.stop_live_session.no_active_session")
                return False

            if not discard:
                return self._finish_live_session_keeping_data()

            # Delegate to service. Manual cancel/stop should not double-run the
            # service callback, so suppress it for this path and finalize here.
            # ``cancelled=True``: este é o caminho do botão "Cancelar" — a sessão
            # é sempre descartada (pasta apagada, lote não registrado).
            # The suppression lasts until the stop has FINISHED: with a Tk root
            # the service tears down on a worker and fires ``on_session_stopped``
            # later, from the Tk thread (A6-07). Clearing the flag in a
            # ``finally`` right after the call would let that late callback run
            # the finalization a second time.
            self._suppress_service_stop_callback = True

            def _after_stop(stopped: bool) -> None:
                self._suppress_service_stop_callback = False
                self._finalize_live_session_ui(
                    cancelled=True,
                    publish_refresh=stopped,
                    service_success=stopped,
                )

            try:
                service_result = self.live_camera_service.stop_session(
                    cancelled=True, on_stopped=_after_stop
                )
            except Exception:
                self._suppress_service_stop_callback = False
                raise
            return bool(service_result)

        except Exception as e:  # except Exception justified: graceful stop must not crash
            log.error(
                "live_camera_session_coordinator.stop_live_session.failed",
                error=str(e),
                exc_info=True,
            )
            return False

    def _confirm_adhoc_under_external_trigger(self) -> bool:
        """Ask before starting an ad-hoc session inside an external-trigger project.

        ``external_trigger_gate`` governs the two PROJECT recording paths; this
        one is different in kind — an ad-hoc session has no subject, no block
        and no protocol slot, so arming it and waiting for the Arduino would
        have nothing to resume into. The failure mode worth closing is the
        SILENT one: the session used to start the instant the button was
        clicked, ignoring a trigger the project declares, with nothing said.

        Returns ``True`` when there is no external trigger configured (the
        overwhelmingly common case, including "no project at all") or when the
        operator confirms.
        """
        project_data = getattr(self.project_manager, "project_data", None) or {}
        if not project_data.get("external_trigger_mode"):
            return True

        dialog_manager = getattr(getattr(self, "view", None), "dialog_manager", None)
        ask = getattr(dialog_manager, "ask_yes_no", None)
        if not callable(ask):
            # Sem UI para perguntar, seguir é o comportamento histórico; o log
            # deixa o rastro de que o gatilho foi ignorado.
            log.warning("live_camera_session_coordinator.adhoc_external_trigger.no_dialog")
            return True

        return bool(
            ask(
                _("External Trigger Configured"),
                _(
                    "The open project uses External Trigger Mode, but this is a "
                    "standalone live analysis: it starts recording NOW and does "
                    "not wait for the Arduino signal.\n\n"
                    "To record following the protocol, use the Progress grid "
                    "instead.\n\n"
                    "Start the standalone recording anyway?"
                ),
                icon="warning",
            )
        )

    def _finish_live_session_keeping_data(self) -> bool:
        """Encerrar agora, PRESERVANDO a gravação (botão "Encerrar e Salvar").

        Delega ao serviço, que entra no MESMO ``_on_session_complete`` do timer:
        threads paradas, recorder fechado, pós-análise disparada, relatórios
        gerados. O callback ``on_session_stopped`` NÃO é suprimido aqui — é ele
        que leva a aba Análise ao estado final, exatamente como numa conclusão
        natural. Suprimi-lo (como faz o caminho de descarte) deixaria a UI presa
        em "Análise em andamento" com a sessão já encerrada.
        """
        log.info("live_camera_session_coordinator.stop_live_session.keeping_data")
        try:
            return bool(self.live_camera_service.finish_session_early())
        # except Exception justified: encerramento toca câmera, threads e I/O.
        except Exception as exc:
            log.error(
                "live_camera_session_coordinator.finish_keeping_data.failed",
                error=str(exc),
                exc_info=True,
            )
            if self.event_bus is not None:
                self.event_bus.publish(
                    Event(
                        type=UIEvents.UI_SHOW_ERROR,
                        data=payloads.MessagePayload(
                            title=_("Error ending the recording"),
                            message=_("Failed to end the recording: {error}").format(error=exc),
                        ),
                        source="LiveCameraSessionCoordinator._finish_live_session_keeping_data",
                    )
                )
            return False

    def is_live_session_active(self) -> bool:
        """Check if a live session is currently active.

        Returns:
            True if session active, False otherwise
        """
        return self._active_live_session_id is not None

    # =============================================================================
    # BATCH SESSION REGISTRATION
    # =============================================================================

    def _register_batch_session(self):
        """Register completed session with LiveBatchCoordinator (v2.3.0).

        Internal method called after session stops successfully.
        Extracts batch metadata from wizard_data and registers with coordinator.

        Audit Erro 2/3 round 6 (2026-05-25): also persists the session into
        ``project_data["batches"]`` via a direct path when
        ``live_batch_coordinator`` is not wired — the listbox and Progresso
        grid both read from ``get_all_videos`` which only sees batches that
        live in ``project_data``. Skipping the coordinator path used to leave
        the listbox stuck on "Sessão planejada" forever even though the
        parquets were on disk.
        """
        if not self._active_wizard_data:
            return

        try:
            # Extract batch metadata
            group = self._active_wizard_data.get("experimental_group")
            day = self._active_wizard_data.get("experiment_day")
            subject_id = self._active_wizard_data.get("subject_id")

            # Only register if all batch fields present
            if not all([group, day, subject_id]):
                log.debug(
                    "live_camera_session_coordinator.batch_metadata_incomplete",
                    group=group,
                    day=day,
                    subject_id=subject_id,
                )
                return

            # Find video file in live session output
            video_path = self._find_video_in_live_session()
            if not video_path:
                log.warning("live_camera_session_coordinator.batch_registration_no_video")
                return

            # Register session
            metadata = {
                "group": group,
                "day": day,
                "subject_id": subject_id,
                "timestamp": datetime.datetime.now().isoformat(),
                "duration_s": self._active_wizard_data.get("recording_duration_s"),
                "camera_index": self._active_wizard_data.get("camera_index"),
            }
            live_trial.stamp_session_trial(
                metadata, live_trial.session_trial(self._active_wizard_data)
            )

            if self.live_batch_coordinator:
                batch_id = self.live_batch_coordinator.register_session(
                    experiment_id=self._active_live_session_id
                    or self._last_live_experiment_id
                    or "unknown",
                    video_path=video_path,
                    metadata=metadata,
                )

                log.info(
                    "live_camera_session_coordinator.batch_session_registered",
                    batch_id=batch_id,
                    group=group,
                    day=day,
                    subject_id=subject_id,
                )

                # Check if user marked as last session
                if self._active_wizard_data.get("is_batch_last_session"):
                    log.info(
                        "live_camera_session_coordinator.batch_marked_complete",
                        batch_id=batch_id,
                    )
                    self.live_batch_coordinator.mark_batch_complete(batch_id)
            else:
                # Fallback: no batch coordinator wired — persist directly to
                # ``project_data["batches"]`` so the Progresso/listbox still
                # update. This is the same write the coordinator would do via
                # ``LiveBatchCoordinator._persist_session_to_project_data``.
                self._persist_session_to_project_data_fallback(
                    experiment_id=self._active_live_session_id
                    or self._last_live_experiment_id
                    or "unknown",
                    video_path=video_path,
                    metadata=metadata,
                )
                log.info(
                    "live_camera_session_coordinator.batch_session_registered_fallback",
                    group=group,
                    day=day,
                    subject_id=subject_id,
                )

        except Exception as e:  # except Exception justified: non-critical fallback
            log.error(
                "live_camera_session_coordinator.batch_registration_failed",
                error=str(e),
                exc_info=True,
            )
        finally:
            # Clear wizard data after processing
            self._active_wizard_data = None

    def _persist_session_to_project_data_fallback(
        self,
        *,
        experiment_id: str,
        video_path: Path,
        metadata: dict,
    ) -> None:
        """Fallback writer for project_data["batches"] when no batch coord is wired.

        Mirrors ``LiveBatchCoordinator._persist_session_to_project_data`` so
        the listbox/Progresso receive the same canonical entry regardless of
        wiring. Skips cancelled sessions.
        """
        pm = getattr(self, "project_manager", None) or getattr(
            getattr(self, "controller", None), "project_manager", None
        )
        if pm is None or pm.project_data is None:
            log.debug("live_camera_session_coordinator.persist_fallback.no_pm")
            return

        results_dir = video_path.parent if video_path else None
        if results_dir and (results_dir / ".cancelled").exists():
            log.info(
                "live_camera_session_coordinator.persist_fallback.skipped_cancelled",
                experiment_id=experiment_id,
            )
            return

        video_path_str = video_path.as_posix() if isinstance(video_path, Path) else str(video_path)

        normalized_metadata = {
            "group": metadata.get("group"),
            "group_display_name": metadata.get("group"),
            "day": metadata.get("day"),
            "subject": metadata.get("subject_id"),
            "subject_id": metadata.get("subject_id"),
            "experiment_id": experiment_id,
            "timestamp": metadata.get("timestamp"),
            "is_live_session": True,
        }
        normalized_metadata = {
            k: v
            for k, v in normalized_metadata.items()
            if v is not None and (v != "" or isinstance(v, bool | int | float))
        }

        has_arena = has_rois = has_trajectory = False
        if results_dir and results_dir.exists():
            has_arena = bool(list(results_dir.glob("1_ProcessingArea_*.parquet")))
            has_rois = bool(list(results_dir.glob("2_AreasOfInterest_*.parquet")))
            has_trajectory = bool(list(results_dir.glob("3_CoordMovimento_*.parquet")))
        has_summary = has_summary_excel_output(results_dir) if results_dir else False

        video_entry: dict = {
            "path": video_path_str,
            "status": "processed" if has_trajectory else "recorded",
            "has_arena": has_arena,
            "has_rois": has_rois,
            "has_trajectory": has_trajectory,
            "has_complete_data": has_arena and has_rois and has_trajectory,
            "has_summary": has_summary,
            "zones_finalized": True,
            "metadata": normalized_metadata,
            "filename": (
                video_path.name if isinstance(video_path, Path) else Path(video_path_str).name
            ),
        }
        session_trial = live_trial.session_trial(metadata)
        if session_trial is not None:
            trial_policy.set_trial(video_entry, session_trial)

        # Idempotent insert.
        for batch in pm.project_data.get("batches", []):
            for entry in batch.get("videos", []):
                if entry.get("path") == video_path_str:
                    if session_trial is not None:
                        trial_policy.set_trial(entry, session_trial)
                    entry.update(
                        {
                            "status": video_entry["status"],
                            "has_arena": entry.get("has_arena") or video_entry["has_arena"],
                            "has_rois": entry.get("has_rois") or video_entry["has_rois"],
                            "has_trajectory": entry.get("has_trajectory")
                            or video_entry["has_trajectory"],
                            "has_summary": entry.get("has_summary") or video_entry["has_summary"],
                        }
                    )
                    entry["has_complete_data"] = bool(
                        entry.get("has_arena")
                        and entry.get("has_rois")
                        and entry.get("has_trajectory")
                    )
                    entry.setdefault("metadata", {}).update(normalized_metadata)
                    try:
                        pm.save_project()
                    # except Exception justified: persistence best-effort.
                    except Exception:
                        log.warning(
                            "live_camera_session_coordinator.persist_fallback.save_failed",
                            exc_info=True,
                        )
                    return

        pm.project_data.setdefault("batches", []).append(
            {
                "timestamp": datetime.datetime.now().isoformat(),
                "source": "live_camera",
                "videos": [video_entry],
            }
        )
        try:
            pm.save_project()
        # except Exception justified: persistence best-effort.
        except Exception:
            log.warning(
                "live_camera_session_coordinator.persist_fallback.save_failed",
                exc_info=True,
            )

    def _find_video_in_live_session(self) -> Path | None:
        """Find video file in current live session output directory.

        Returns:
            Path to video file, or None if not found
        """
        if not hasattr(self.live_camera_service, "current_output_dir"):
            return None

        output_dir = self.live_camera_service.current_output_dir
        if not output_dir or not Path(output_dir).exists():
            return None

        # Search for video file
        video_extensions = [".mp4", ".avi", ".mkv"]
        for ext in video_extensions:
            video_files = list(Path(output_dir).glob(f"*{ext}"))
            if video_files:
                return video_files[0]

        # Fallback: return expected path
        return Path(output_dir) / "live_recording.mp4"

    # =============================================================================
    # LIVE CAMERA ANALYSIS (Single video workflow)
    # =============================================================================

    def start_live_camera_analysis(self, camera_index: int | None = None):
        """Start a live camera analysis session (single video workflow).

        Delegates to LiveCameraService for thread management and coordination.

        Args:
            camera_index: Optional camera index. If provided, uses this camera directly
                         without showing the configuration dialog. If None, shows dialog.
        """
        log.info("live_camera_session_coordinator.live_analysis.start", camera_index=camera_index)

        config = {}

        # Get configuration from dialog or use defaults
        if camera_index is not None:
            # Use camera directly with default settings
            duration_s = 300.0
            if hasattr(self.settings, "live_analysis"):
                duration_s = self.settings.live_analysis.default_duration_s

            config = {
                "camera_index": camera_index,
                "duration_s": duration_s,
                "experiment_id": f"camera_{camera_index}",
                "analysis_interval_frames": 1,
                "display_interval_frames": 1,
                "record_video": True,
            }
        else:
            # Show configuration dialog
            if not self.root:
                log.error("live_camera_session_coordinator.live_analysis.no_root")
                return

            from zebtrack.ui.dialogs import LiveAnalysisDialog
            from zebtrack.ui.dialogs.live_analysis_dialog import TRIGGER_CONTEXT_KEYS

            project_data = getattr(self.project_manager, "project_data", None)
            if not isinstance(project_data, dict):
                project_data = {}
            dialog = LiveAnalysisDialog(
                self.root,
                settings_obj=self.settings,
                event_bus=self.event_bus,
                # #634: the window editor checks its rule against the SAME gate
                # as the project paths, and warns about ROIs the session lacks.
                trigger_context={
                    key: project_data[key] for key in TRIGGER_CONTEXT_KEYS if key in project_data
                },
                arduino_manager=self._arduino_manager(),
                roi_names_provider=self._adhoc_session_roi_names,
            )

            if not dialog.result:
                log.info("live_camera_session_coordinator.live_analysis.cancelled")
                return

            config = dialog.result

        # Delegate to unified start method
        self.start_session_from_config(config)

    def _adhoc_session_roi_names(self) -> list[str]:
        """ROI names of the zones an ad-hoc session records with.

        ``start_session_from_config`` reads ``project_manager.get_zone_data()``
        as the session's zones, so this is the list the window's ROI lines can
        match — not an open project's per-video ROIs. Empty until zones exist.
        """
        try:
            zone_data = self.project_manager.get_zone_data()
        # except Exception justified: zones may not exist before the zone gate;
        # "no ROIs yet" is the honest answer for the editor's warning.
        except Exception:
            log.debug("live_camera_session_coordinator.adhoc_rois.unavailable", exc_info=True)
            return []
        names = getattr(zone_data, "roi_names", None) or []
        return [str(name).strip() for name in names if str(name).strip()]

    def start_session_from_config(  # noqa: C901
        self, config: dict, *, zones_validated: bool = False
    ) -> bool:
        """Start live camera analysis with full configuration from SingleVideoConfigDialog.

        This method extracts all parameters from the config dictionary and delegates
        to LiveCameraService, ensuring intervals and other settings are respected.

        Args:
            config: Configuration dictionary from SingleVideoConfigDialog

        Returns:
            True if session started successfully, False otherwise
        """
        log.info(
            "live_camera_session_coordinator.live_analysis.start_from_config",
            config_keys=list(config.keys()),
        )

        # Extract configuration with defaults
        camera_index = config["camera_index"]

        # Duration: use from config (user-editable), fallback to setting or default
        duration_s = config.get("duration_s")
        if duration_s is None:
            if hasattr(self.settings, "live_analysis"):
                duration_s = self.settings.live_analysis.default_duration_s
            else:
                duration_s = 300.0  # 5 minutes default

        # Experiment ID
        experiment_id = config.get("experiment_id") or f"camera_{camera_index}"

        # Extract intervals from config (not hardcoded defaults!)
        # Resolvedor único, igual ao pré-gravado. O display NÃO é uma segunda
        # decisão: ele segue o intervalo de análise. Com análise=10 e
        # exibição=5, o overlay repintava em quadros SEM detecção nova, e o
        # preview mostrava uma caixa velha em metade dos quadros — visualmente
        # idêntico a um rastreador que parou de atualizar.
        _intervals = resolve_processing_intervals(
            config,
            getattr(self.project_manager, "project_data", None),
            self.settings,
        )
        analysis_interval_frames = _intervals.analysis
        analysis_offset_frames = _intervals.offset
        display_interval_frames = _intervals.display

        # Video recording (optional)
        record_video = config.get("record_video", True)
        use_countdown = bool(config.get("use_countdown", False))
        countdown_duration_s = int(config.get("countdown_duration_s", 0) or 0)

        # FIX: Update settings with dialog configuration BEFORE starting session
        animal_method = config.get("animal_method")
        aquarium_method = config.get("aquarium_method")
        use_openvino = config.get("use_openvino")
        use_single_subject_tracker = config.get("use_single_subject_tracker")

        self._remember_model_selection()

        if animal_method is not None:
            self.settings.model_selection.animal_method = animal_method
            log.info(
                "live_camera_session_coordinator.live_analysis.animal_method_updated",
                value=animal_method,
            )

        if aquarium_method is not None:
            self.settings.model_selection.aquarium_method = aquarium_method
            log.info(
                "live_camera_session_coordinator.live_analysis.aquarium_method_updated",
                value=aquarium_method,
            )

        if use_openvino is not None:
            self.settings.model_selection.use_openvino = use_openvino
            log.info(
                "live_camera_session_coordinator.live_analysis.use_openvino_updated",
                value=use_openvino,
            )

        if use_single_subject_tracker is not None:
            # Update detector service if already initialized
            if self.detector_service and self.detector_service.detector:
                self.detector_service.detector.set_single_subject_mode(use_single_subject_tracker)
                log.info(
                    "live_camera_session_coordinator.live_analysis.single_subject_updated",
                    value=use_single_subject_tracker,
                )

        log.info(
            "live_camera_session_coordinator.live_analysis.extracted_config",
            camera_index=camera_index,
            duration_s=duration_s,
            analysis_interval=analysis_interval_frames,
            display_interval=display_interval_frames,
            record_video=record_video,
            animal_method=animal_method,
            use_openvino=use_openvino,
            use_countdown=use_countdown,
            countdown_duration_s=countdown_duration_s,
        )

        # Check existing zones
        zone_data = self.project_manager.get_zone_data()
        log.info(
            "live_camera_session_coordinator.live_analysis.arena_check",
            has_predefined_arena=bool(zone_data and zone_data.polygon),
        )

        # Extract animals_per_aquarium for tracking configuration
        animals_per_aquarium = config.get("animals_per_aquarium", 1)
        log.info(
            "live_camera_session_coordinator.live_analysis.tracking_config",
            animals_per_aquarium=animals_per_aquarium,
        )

        # v2.2.0: Apply preferred mode if selected in wizard
        selected_mode = config.get("selected_live_mode")
        if selected_mode:
            self.live_camera_service.set_preferred_mode(selected_mode)
            log.info(
                "live_camera_session_coordinator.live_analysis.preferred_mode_applied",
                mode=selected_mode,
            )

        # Vídeo único ao vivo SEM projeto: monta a view principal (notebook +
        # abas) UMA vez, de forma SÍNCRONA, ANTES do gate de zonas. Espelha o
        # fluxo pré-gravado (``SingleVideoWorkflow.setup_zone_definition_for_single_video``).
        # Sem isto, o notebook só nascia tardiamente dentro de
        # ``switch_to_analysis_view`` (via ``root.after(0)``), abrindo brecha para
        # uma 2ª construção empilhar um segundo ``ttk.Notebook`` no root (Issue 2).
        # Construir aqui garante que o ``UI_SELECT_TAB(zone_tab)`` emitido por
        # ``ensure_zones_before_recording`` caia numa aba real e que o
        # ``switch_to_analysis_view`` posterior encontre o notebook já existente.
        # Auto-guarda em ``notebook is None`` → no-op no replay (zones_validated=True).
        if not self.project_manager.project_path:
            view = getattr(self, "view", None)
            project_initializer = getattr(view, "project_initializer", None)
            if (
                view is not None
                and project_initializer is not None
                and getattr(view, "notebook", None) is None
            ):
                project_initializer.create_main_control_frame()

        # Projeto de gatilho externo aberto + sessão AD-HOC: a sessão avulsa não
        # espera sinal nenhum, então começaria a gravar no instante do clique,
        # em silêncio, ignorando o protocolo que o projeto declara. Não recusamos
        # (a sessão avulsa é legítima — teste de câmera, ajuste de arena), mas
        # também não deixamos passar calado: o operador confirma.
        if not zones_validated and not self._confirm_adhoc_under_external_trigger():
            log.info("live_camera_session_coordinator.start_from_config.declined_external_trigger")
            return False

        # Ad-hoc flow (LiveAnalysisDialog) — gate through the same zone-validation
        # handshake as the live project flow so the user always gets a chance to
        # review/adjust the polygon before recording begins. When deferred, the
        # zone tab's "▶️ Iniciar Gravação" button replays this call with
        # ``zones_validated=True``.
        if not zones_validated:

            def _defer_config_session() -> None:
                pending_ctx = {
                    "experiment_id": experiment_id,
                    "config": config,
                    "group": config.get("experimental_group"),
                    "day": config.get("experiment_day"),
                    "subject": config.get("subject_id"),
                }
                self._pending_live_context = pending_ctx
                self._pending_live_kind = "config"
                self._publish_pending(pending_ctx)
                log.info(
                    "live_camera_session_coordinator.start_from_config.deferred",
                    experiment_id=experiment_id,
                )

            zones_ready = self.live_calibration_coordinator.ensure_zones_before_recording(
                # With a Tk root the camera/detection run on a worker and the
                # gate finishes later (A6-03): the deferral then runs from here.
                on_pending=_defer_config_session,
                camera_index=camera_index,
                # A perspectiva escolhida no diálogo decide QUAL peso a
                # auto-detecção carrega. Ela já viajava para o ``analysis_config``
                # do relatório, mas esse dicionário só é montado ADIANTE, depois
                # deste portão — então o detector de arena ficava com o default
                # ``lateral`` e não achava um tanque filmado de cima.
                perspective=(config.get("behavioral_analysis") or {}).get("aquarium_perspective"),
                # Mesma razão que a perspectiva: sem projeto não há
                # ``project_data`` onde persistir a escolha, e o único outro
                # canal seria escrever no ``Settings`` compartilhado.
                preserve_real_shape=config.get("preserve_real_aquarium_shape"),
            )
            if not zones_ready:
                if self.live_calibration_coordinator.calibration_in_progress is True:
                    log.info(
                        "live_camera_session_coordinator.start_from_config.calibrating",
                        experiment_id=experiment_id,
                    )
                elif self.live_calibration_coordinator.pending_zone_confirmation:
                    _defer_config_session()
                else:
                    log.info("live_camera_session_coordinator.start_from_config.zones_not_ready")
                return False

        # Mark the session active now that the zone gate has cleared and the
        # recording is about to start. Mirrors start_live_session so stop/cancel
        # and the UI live-context guards see a live session. Reverted on failure.
        self._active_live_session_id = experiment_id
        self._triggered_session_id = None
        self._update_state(
            StateCategory.PROCESSING,
            is_live_session_active=True,
            camera_index=camera_index,
            experiment_id=experiment_id,
            duration_s=duration_s,
        )

        # Prepara a aba "Análise" (zera contadores, re-inscreve o canvas e
        # religa o modo de análise) — ver _prepare_analysis_tab_for_live_session.
        self._prepare_analysis_tab_for_live_session()

        # v2.3.0: Build analysis_config with batch metadata for video registration.
        polygon_source = self.live_calibration_coordinator.last_polygon_source or "manual"
        analysis_config = {
            "group": config.get("experimental_group"),
            "day": config.get("experiment_day"),
            "subject_id": config.get("subject_id"),
            "camera_index": camera_index,
            "polygon_source": polygon_source,
            # Propaga a configuração comportamental (inclui ``aquarium_perspective``)
            # para a pós-análise/relatório. Sem isto, o fluxo sem-projeto perdia a
            # perspectiva escolhida (ex.: top_down) e o relatório caía no default
            # lateral (dividindo em geotaxia indevidamente).
            "behavioral_analysis": config.get("behavioral_analysis"),
            # Dimensões reais do aquário digitadas no LiveAnalysisDialog. Só o
            # fluxo AD-HOC (sem projeto) as propaga: um projeto live já tem
            # ``project_data["calibration"]`` vinda do wizard, e mandar estas
            # chaves adiante faria a pós-análise recalcular por cima dela.
            # Sem elas, ``pixelcm`` caía no default 1.0 e toda distância/
            # velocidade saía em PIXELS com rótulo de cm.
            "aquarium_width_cm": config.get("aquarium_width_cm"),
            "aquarium_height_cm": config.get("aquarium_height_cm"),
        }

        prestart_step = (
            _("Countdown to start the live analysis.")
            if use_countdown and countdown_duration_s > 0
            else _("Starting the live analysis.")
        )
        self._publish_live_analysis_metadata(
            experiment_id=experiment_id,
            camera_index=camera_index,
            group=config.get("experimental_group"),
            day=config.get("experiment_day"),
            subject=config.get("subject_id"),
        )
        self._publish_live_task_status(
            experiment_id=experiment_id,
            step=prestart_step,
        )
        self._set_live_analysis_ui_state(
            status_text=prestart_step,
            experiment_id=experiment_id,
            task_step=prestart_step,
            show_progress=True,
        )

        # Delegate to LiveCameraService.
        # When metadata (group/day/subject) is set, results land inside the
        # project's Grupo/Dia/Sujeito hierarchy alongside pre-recorded videos.
        resolved_base, session_folder = self._resolve_session_paths(
            experiment_id=experiment_id,
            group=config.get("experimental_group"),
            day=config.get("experiment_day"),
            subject=config.get("subject_id"),
            # Pasta de saída escolhida pelo usuário no diálogo (quando informada,
            # sobrepõe o padrão ``live_analysis_sessions/``).
            override=config.get("output_folder"),
        )
        success = self.live_camera_service.start_session(
            camera_index=camera_index,
            duration_s=duration_s,
            experiment_id=experiment_id,
            analysis_interval_frames=analysis_interval_frames,
            analysis_offset_frames=analysis_offset_frames,
            display_interval_frames=display_interval_frames,
            record_video=record_video,
            output_base_dir=resolved_base,
            session_folder_name=session_folder,
            animals_per_aquarium=animals_per_aquarium,
            use_external_preview=False,  # Use canvas in Analysis tab
            analysis_config=analysis_config,
            zones_validated=True,
            use_countdown=use_countdown,
            countdown_duration_s=countdown_duration_s,
            # Ad hoc: the window comes from the dialog config, never from Settings.
            analysis_window=config.get("analysis_window"),
        )

        if not success:
            # Service failed to start — revert the active-session flag so a later
            # stop/cancel doesn't think a phantom session is running.
            self._active_live_session_id = None
            self._update_state(
                StateCategory.PROCESSING,
                is_live_session_active=False,
            )

        if success:
            # Card "Processando" ao vivo: 1 aquário em sessão.
            self._publish_active_processing_count(1)
            self.live_calibration_coordinator.clear_last_polygon_source()
            self._publish_live_analysis_metadata(
                experiment_id=experiment_id,
                camera_index=camera_index,
                group=config.get("experimental_group"),
                day=config.get("experiment_day"),
                subject=config.get("subject_id"),
            )
            running_step = _("Live analysis in progress.")
            self._publish_live_task_status(
                experiment_id=experiment_id,
                step=running_step,
            )
            self._set_live_analysis_ui_state(
                status_text=running_step,
                experiment_id=experiment_id,
                task_step=running_step,
                show_progress=True,
                live_controls=True,
            )

        # UI feedback
        if success and self.event_bus:
            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_SET_STATUS,
                    data=payloads.StatusPayload(
                        message=_(
                            "Analysing camera {camera} (analysis: {analysis}f, display: {display}f)"
                        ).format(
                            camera=camera_index,
                            analysis=analysis_interval_frames,
                            display=display_interval_frames,
                        )
                    ),
                )
            )
        elif not success and self.event_bus:
            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_SHOW_ERROR,
                    data=payloads.ErrorOccurredPayload(
                        title=_("Analysis Error"),
                        message=_("Failed to start the analysis of camera {camera}.").format(
                            camera=camera_index
                        ),
                    ),
                )
            )

        return success

    # =============================================================================
    # EXTERNAL TRIGGER (Arduino starts/stops the recording)
    # =============================================================================

    def _arduino_manager(self) -> Any:
        """Localiza o ``ArduinoManager`` para sondar conectividade, ou ``None``.

        O manager é injetado no ``RecordingSessionCoordinator`` pela DI
        (``di_registrations``), não neste coordinator — daí a busca em cadeia.
        Devolver ``None`` é aceitável: o gate degrada para a decisão baseada só
        em configuração.
        """
        manager = getattr(self, "arduino_manager", None)
        if manager is not None:
            return manager
        for holder_name in ("recording_session_coordinator", "view"):
            holder = getattr(self, holder_name, None)
            candidate = getattr(holder, "arduino_manager", None)
            if candidate is not None:
                return candidate
        return None

    def _external_trigger_allows_start(
        self, project_data: dict[str, Any] | None, context: dict[str, Any]
    ) -> bool:
        """Decide se a gravação pode começar agora sob modo de gatilho externo.

        A regra é a de ``external_trigger_gate`` — a MESMA que o caminho legado
        de ``RecordingSessionCoordinator`` usa. Aqui só traduzimos a decisão em
        estado pendente e eventos de UI.

        Returns:
            True para gravar agora; False quando a sessão foi armada (aguardando
            o código 1 do Arduino) ou recusada por falta de Arduino.
        """
        from zebtrack.core.services.external_trigger_gate import (
            ExternalTriggerDecision,
            conflicting_triggers_message,
            decide_external_trigger,
            normalize_arduino_port,
        )

        decision = decide_external_trigger(project_data, self._arduino_manager())

        if decision is ExternalTriggerDecision.PROCEED:
            return True
        # Rejected: the error below is this call's own message. Armed: the notice.
        self.last_start_outcome = shown_or_silent(
            LiveStartOutcome.FAILED_SHOWN
            if decision is not ExternalTriggerDecision.ARM_AND_WAIT
            else LiveStartOutcome.ARMED_TRIGGER,
            self.event_bus,
        )

        if decision in (
            ExternalTriggerDecision.REJECT_NO_ARDUINO,
            ExternalTriggerDecision.REJECT_ARDUINO_OFFLINE,
            ExternalTriggerDecision.REJECT_CONFLICTING_TRIGGERS,
        ):
            offline = decision is ExternalTriggerDecision.REJECT_ARDUINO_OFFLINE
            log.error(
                "live_camera_session_coordinator.external_trigger.rejected",
                reason=decision.value,
                experiment_id=context.get("experiment_id"),
            )
            if self.event_bus is not None:
                port = normalize_arduino_port((project_data or {}).get("arduino_port"))
                if decision is ExternalTriggerDecision.REJECT_CONFLICTING_TRIGGERS:
                    message = conflicting_triggers_message()
                elif offline:
                    port_suffix = _(" (port {port})").format(port=port) if port else ""
                    message = _(
                        "This project uses External Trigger Mode, but the Arduino "
                        "is not connected{port}.\n\n"
                        "The recording was NOT started: it would wait forever for a "
                        "signal that has no way to arrive.\n\n"
                        "Check the cable, whether the port is in use by another "
                        "program (Arduino IDE, serial monitor), and reopen the "
                        "project to reconnect."
                    ).format(port=port_suffix)
                else:
                    message = _(
                        "This project has External Trigger Mode on, but no Arduino "
                        "configured.\n\n"
                        "The recording was NOT started: starting now would ignore the "
                        "external signal the protocol expects. Configure the Arduino "
                        "or turn the external trigger off in the project settings."
                    )
                self.event_bus.publish(
                    Event(
                        type=UIEvents.UI_SHOW_ERROR,
                        data=payloads.MessagePayload(
                            title=_("External Trigger Unavailable"),
                            message=message,
                        ),
                        source="LiveCameraSessionCoordinator._external_trigger_allows_start",
                    )
                )
            return False

        # ARM_AND_WAIT
        self._pending_trigger_context = dict(context)
        port = normalize_arduino_port((project_data or {}).get("arduino_port"))
        log.info(
            "live_camera_session_coordinator.external_trigger.armed",
            experiment_id=context.get("experiment_id"),
            port=port,
        )
        if self.event_bus is not None:
            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_SHOW_EXTERNAL_TRIGGER_NOTICE,
                    data=payloads.ExternalTriggerNoticePayload(
                        folder_name=str(context.get("folder_name") or ""),
                        day=context.get("day_int"),
                        group=context.get("group"),
                        cobaia=context.get("subject"),
                        port=port,
                    ),
                    source="LiveCameraSessionCoordinator._external_trigger_allows_start",
                )
            )
            self.event_bus.publish(
                Event(
                    type=UIEvents.UI_SET_STATUS,
                    data=payloads.StatusPayload(
                        message=_("Waiting for external signal... (port {port})").format(port=port)
                    ),
                    source="LiveCameraSessionCoordinator._external_trigger_allows_start",
                )
            )
        return False

    def mark_manual_window_event(self) -> bool:
        """The "Mark start/stop" button: a manual event for the live analysis window.

        Stamped with ``perf_counter`` at the click (Tk thread) and delivered to
        the window with the first frame captured after it (ADR-011).

        Returns:
            ``False`` when no live analysis window is running.
        """
        push = getattr(self.live_camera_service, "push_manual_condition_event", None)
        accepted = bool(push()) if callable(push) else False
        log.info(
            "live_camera_session_coordinator.analysis_window.manual_mark",
            accepted=accepted,
            session=self._active_live_session_id,
        )
        return accepted

    def owns_arduino_events(self) -> bool:
        """Whether the Arduino's 1/0 codes address THIS coordinator right now.

        True while a session is armed waiting for code 1, AND while the session
        that code 1 started is still running — its code 0 is the end of the
        protocol. Before this, ``MainViewModel`` only checked the pending arm:
        once code 1 cleared it, code 0 went to the legacy coordinator, which had
        no recording of its own and ignored it, so the grid session never
        stopped (AUDIT §2, ``main_view_model.py:421-446``).

        A session started any other way does not claim the codes: a numeric
        line from a sensor must not stop a recording nobody armed.
        """
        if self._pending_trigger_context is not None:
            return True
        session_id = self._active_live_session_id
        return session_id is not None and session_id == self._triggered_session_id

    def clear_pending_external_trigger(self) -> None:
        """Desarma a espera pelo gatilho e limpa o aviso na UI."""
        if self._pending_trigger_context is None:
            return
        self._pending_trigger_context = None
        if self.event_bus is not None:
            self.event_bus.publish(Event(type=UIEvents.UI_CLEAR_EXTERNAL_TRIGGER_NOTICE))

    def on_arduino_event(self, event_code: int) -> None:
        """Trata um código numérico vindo do Arduino (fluxo de gatilho externo).

        Código 1 inicia a sessão armada; 0 encerra a que estiver em curso (ou
        desarma a espera). Qualquer outro código é ignorado — a serial carrega
        ACKs textuais e outros tokens que não são comandos de gravação.

        Chamado a partir do laço Tk (ver ``MainViewModel.on_arduino_event``), já
        marshalado para fora da thread leitora do Arduino.
        """
        log.info("live_camera_session_coordinator.arduino.event_received", code=event_code)

        if event_code == 1:
            context = self._pending_trigger_context
            if context is None:
                log.warning("live_camera_session_coordinator.arduino.event.unexpected_start")
                return

            self._pending_trigger_context = None
            if self.event_bus is not None:
                self.event_bus.publish(Event(type=UIEvents.UI_CLEAR_EXTERNAL_TRIGGER_NOTICE))

            log.info(
                "live_camera_session_coordinator.arduino.triggering_recording",
                experiment_id=context.get("experiment_id"),
            )
            # ``zones_validated=True``: o portão de zonas já passou antes de
            # armarmos. ``external_trigger_armed=True``: não rearmar em loop.
            self.start_live_project_session(
                day=context["day_int"],
                group=context["group"],
                subject=context["subject"],
                duration_s=context.get("duration_s"),
                camera_index_override=context.get("camera_index_override"),
                camera_friendly_name_override=context.get("camera_friendly_name_override"),
                zones_validated=True,
                external_trigger_armed=True,
                # The trial resolved when the session was armed (TASK-089).
                **self._replay_trial_kwargs(context),
            )
        elif event_code == 0:
            if self._pending_trigger_context is not None:
                log.info("live_camera_session_coordinator.arduino.disarming")
                self.clear_pending_external_trigger()
            elif self.is_live_session_active():
                # ``discard=False``: o código 0 do firmware é FIM DE PROTOCOLO,
                # não cancelamento. Descartar aqui apagaria a gravação que o
                # próprio protocolo acabou de encerrar.
                log.info("live_camera_session_coordinator.arduino.stopping_recording")
                self.stop_live_session(discard=False)
        else:
            log.info("live_camera_session_coordinator.arduino.event.ignored", code=event_code)

    # =============================================================================
    # LIVE PROJECT SESSIONS
    # =============================================================================

    def _resolve_live_trial(
        self,
        project_data: dict[str, Any] | None,
        day: int,
        group: str,
        subject: str,
        explicit: int | None,
    ) -> live_trial.LiveTrialChoice:
        """The trial this start records (``live_trial.resolve_live_trial``).

        The project folder is scanned only when the trial must be suggested: an
        explicit trial (the block dialog, the Arduino's replay) never walks it.
        """
        return live_trial.resolve_live_trial(
            project_data,
            lambda: live_trial.completed_trials_for(self.project_manager, project_data),
            day=day,
            group=group,
            subject=subject,
            explicit=explicit,
        )

    def _show_start_error(self, title: str, message: str) -> LiveStartOutcome:
        """Publish a start's own error; the outcome says whether it reached the user."""
        if self.event_bus is None:
            return LiveStartOutcome.FAILED_SILENT
        self.event_bus.publish(
            Event(
                type=UIEvents.UI_SHOW_ERROR,
                data=payloads.MessagePayload(title=title, message=message),
                source="LiveCameraSessionCoordinator.start_live_project_session",
            )
        )
        return LiveStartOutcome.FAILED_SHOWN

    def _warn_if_trials_declaration_corrupt(self, project_data: dict[str, Any] | None) -> None:
        """Warn when ``trials_per_day`` is unreadable while trial folders exist (S5)."""
        if not live_trial.trials_declaration_lost(self.project_manager, project_data):
            return
        if self.event_bus is not None:
            self.event_bus.publish(
                Event(
                    type=UIEvents.SHOW_WARNING,
                    data=payloads.MessagePayload(
                        title=_("Trials are off for this recording"),
                        message=live_trial.trials_declaration_corrupt_message(),
                    ),
                    source="LiveCameraSessionCoordinator.start_live_project_session",
                )
            )

    @staticmethod
    def _replay_trial_kwargs(context: dict[str, Any]) -> dict[str, Any]:
        """``{"trial": n}`` for a deferred session that had one, else ``{}``.

        A deferral (zones, external trigger) replays the start with the trial it
        resolved; without trials the replay is exactly the call it always was.
        """
        trial = live_trial.session_trial(context)
        return {} if trial is None else {"trial": trial}

    def _publish_trial_refusal(
        self,
        choice: live_trial.LiveTrialChoice,
        project_data: dict[str, Any] | None,
        *,
        day: int,
        group: str,
        subject: str,
        explicit: int | None,
    ) -> LiveStartOutcome:
        """Tell the user why the start was refused; REFUSED_SHOWN when it reached them."""
        refusal = choice.refusal
        assert refusal is not None
        if self.event_bus is None:
            return LiveStartOutcome.FAILED_SILENT
        self.event_bus.publish(
            Event(
                type=UIEvents.UI_SHOW_ERROR,
                data=payloads.MessagePayload(
                    title=live_trial.refusal_title(refusal),
                    message=live_trial.refusal_message(
                        refusal,
                        day=day,
                        group=group,
                        subject=subject,
                        explicit=explicit,
                        trials_per_day=trial_policy.trials_per_day(project_data),
                    ),
                ),
                source="LiveCameraSessionCoordinator.start_live_project_session",
            )
        )
        return LiveStartOutcome.REFUSED_SHOWN

    def start_live_project_session(
        self,
        day: int,
        group: str,
        subject: str,
        duration_s: float | None = None,
        *,
        trial: int | None = None,
        camera_index_override: int | None = None,
        camera_friendly_name_override: str | None = None,
        zones_validated: bool = False,
        external_trigger_armed: bool = False,
    ) -> bool:
        """Start a live recording session for a Live project.

        This method replaces the legacy thread-based system in gui.py,
        using LiveCameraService for unified camera management.

        Args:
            day: Day number (from project grid)
            group: Group identifier
            subject: Subject/animal identifier
            duration_s: Optional duration override (uses project default if None)
            trial: The trial to record (TASK-089, CONTRACTS §4.1). Ignored in a
                project without ``trials_per_day``. ``None`` in a trials project
                records the next trial the cell lacks, and REFUSES (error shown,
                ``False``) when every trial is recorded: recording one again needs
                the trial to be named. The trial goes in the session folder
                (``Tentativa_N/``), the session metadata and the experiment id
                (``day{d}_{g}_{s}_t{n}``); the deferral contexts keep it.
            camera_index_override: If provided, skip the friendly-name resolver
                and use this index for THIS session only (no persistence).
            camera_friendly_name_override: Friendly name paired with the override
                (only logged for traceability).
            external_trigger_armed: True when this call is the replay fired by the
                Arduino's start code — skips the trigger gate so the session
                actually records instead of arming a second time.

        Returns:
            True if session started successfully, False otherwise.
            **False does NOT always mean failure**: ``last_start_outcome`` says what
            this call did (``live_start_outcome.LiveStartOutcome``), set on every
            return path. Callers show their generic error only when
            ``live_start_outcome.caller_must_report`` (FAILED_SILENT).
        """
        self.last_start_outcome = LiveStartOutcome.FAILED_SILENT
        # Validate project type
        if self.project_manager.get_project_type() != "live":
            log.error(
                "live_camera_session_coordinator.start_live_project_session.wrong_project_type"
            )
            return False

        # Extract project configuration
        project_data = self.project_manager.project_data

        # Trial (TASK-089): resolved ONCE, here, before any deferral, so the zone
        # and trigger replays record the trial the user started.
        explicit_trial = trial
        choice = self._resolve_live_trial(project_data, day, group, subject, trial)
        if choice.refusal is not None:
            self.last_start_outcome = self._publish_trial_refusal(
                choice,
                project_data,
                day=day,
                group=group,
                subject=subject,
                explicit=explicit_trial,
            )
            return False
        trial = choice.trial
        # Once per start: the zone and Arduino replays (the only callers passing
        # these flags) neither warn again nor scan the folder on the Tk thread.
        is_replay = zones_validated or external_trigger_armed
        if trial is None and not is_replay:
            self._warn_if_trials_declaration_corrupt(project_data)

        saved_camera_index = project_data.get("camera_index", 0)
        saved_camera_name = project_data.get("camera_friendly_name", "") or ""

        # Resolve camera by friendly name unless the caller already overrode it
        if camera_index_override is not None:
            camera_index = int(camera_index_override)
            log.info(
                "live_camera_session_coordinator.camera.override",
                index=camera_index,
                friendly_name=camera_friendly_name_override or "",
            )
        else:
            from zebtrack.core.services.wizard_service import WizardService

            resolved_index, status = WizardService.resolve_camera_index(
                saved_camera_index, saved_camera_name
            )
            if status == "MISSING":
                log.error(
                    "live_camera_session_coordinator.camera.missing",
                    saved_index=saved_camera_index,
                    saved_name=saved_camera_name,
                )
                self.last_start_outcome = self._show_start_error(
                    _("Camera not found"),
                    _(
                        "The camera saved in the project ('{name}') was not "
                        "detected.\n\n"
                        "Connect the right device or use 'Change camera' in "
                        "the recording dialog to pick another one."
                    ).format(name=saved_camera_name),
                )
                return False

            if status == "SHIFTED":
                log.info(
                    "live_camera_session_coordinator.camera.resolved.shifted",
                    saved_index=saved_camera_index,
                    actual_index=resolved_index,
                    friendly_name=saved_camera_name,
                )
            camera_index = resolved_index

        # Duration: use parameter, project default, or fallback
        if duration_s is None:
            duration_s = project_data.get("recording_duration_s", 300.0)

        # Intervals
        # Mesmo resolvedor do caminho avulso e do pré-gravado. Sem ``config``:
        # numa sessão de projeto quem manda é o ``project_data``.
        _intervals = resolve_processing_intervals(None, project_data, self.settings)
        analysis_interval_frames = _intervals.analysis
        analysis_offset_frames = _intervals.offset
        display_interval_frames = _intervals.display
        use_countdown = bool(project_data.get("use_countdown", False))
        countdown_duration_s = int(project_data.get("countdown_duration_s", 0) or 0)

        # Experiment ID for this session (``_t{n}`` only with a trial).
        experiment_id = live_trial.live_experiment_id(day, group, subject, trial)

        log.info(
            "live_camera_session_coordinator.live_project_session.start",
            project=self.project_manager.get_project_name(),
            experiment_id=experiment_id,
            trial=trial,
            camera_index=camera_index,
            duration_s=duration_s,
            use_countdown=use_countdown,
            countdown_duration_s=countdown_duration_s,
        )

        # v2.3.1: Ensure zones are defined before recording.
        # When the calibration coordinator defers (auto-detect approved or user
        # chose manual mode) ``ensure_zones_before_recording`` returns False and
        # sets pending_zone_confirmation=True. In that case we stash the call
        # context and publish LIVE_RECORDING_PENDING so the zone tab can show
        # the "▶️ Iniciar Gravação" button. The button publishes
        # LIVE_RECORDING_RESUME_REQUESTED which lands in _on_resume_requested
        # and replays this method with zones_validated=True.
        if not zones_validated:

            def _defer_project_session() -> None:
                pending_ctx = {
                    "experiment_id": experiment_id,
                    "day": f"Dia_{day}",
                    "day_int": day,
                    "group": group,
                    "subject": subject,
                    "duration_s": duration_s,
                    "camera_index_override": camera_index_override,
                    "camera_friendly_name_override": camera_friendly_name_override,
                }
                live_trial.stamp_session_trial(pending_ctx, trial)
                self._pending_live_context = pending_ctx
                self._pending_live_kind = "project"
                self._publish_pending(pending_ctx)
                log.info(
                    "live_camera_session_coordinator.live_project_session.deferred",
                    experiment_id=experiment_id,
                )

            # With a Tk root the camera/detection run on a worker and the gate
            # finishes later (A6-03): the deferral then runs from ``on_pending``.
            zones_ready = self.live_calibration_coordinator.ensure_zones_before_recording(
                on_pending=_defer_project_session
            )
            if not zones_ready:
                if self.live_calibration_coordinator.calibration_in_progress is True:
                    log.info(
                        "live_camera_session_coordinator.live_project_session.calibrating",
                        experiment_id=experiment_id,
                    )
                    # The calibration flow is on screen; it defers when it ends.
                    self.last_start_outcome = shown_or_silent(
                        LiveStartOutcome.DEFERRED_ZONES, self.event_bus
                    )
                elif self.live_calibration_coordinator.pending_zone_confirmation:
                    _defer_project_session()
                    self.last_start_outcome = shown_or_silent(
                        LiveStartOutcome.DEFERRED_ZONES, self.event_bus
                    )
                else:
                    log.info("live_camera_session_coordinator.live_project_session.zones_not_ready")
                return False

        # Portão do gatilho externo — DEPOIS do portão de zonas de propósito: o
        # polígono é trabalho do operador e deve estar pronto antes de ficarmos
        # esperando o sinal, senão o Arduino dispara numa sessão sem arena.
        trigger_ctx: dict[str, Any] = {
            "day_int": day,
            "group": group,
            "subject": subject,
            "duration_s": duration_s,
            "camera_index_override": camera_index_override,
            "camera_friendly_name_override": camera_friendly_name_override,
            "experiment_id": experiment_id,
            "folder_name": experiment_id,
        }
        live_trial.stamp_session_trial(trigger_ctx, trial)
        if not external_trigger_armed and not self._external_trigger_allows_start(
            project_data, trigger_ctx
        ):
            # ``_external_trigger_allows_start`` set the outcome (armed or rejected).
            return False

        # The session folder, BEFORE any state changes: a trial session whose
        # ``Tentativa_N/`` folder cannot be prepared records nothing (TASK-089 S5).
        try:
            resolved_base, session_folder = self._resolve_session_paths(
                experiment_id=experiment_id,
                group=group,
                day=f"Dia_{day}",
                subject=subject,
                trial=trial,
            )
        except TrialFolderError as exc:
            assert trial is not None
            log.error(
                "live_camera_session_coordinator.trial_folder_unavailable",
                experiment_id=experiment_id,
                error=str(exc),
            )
            self.last_start_outcome = self._show_start_error(
                _("Recording not started"),
                live_trial.trial_folder_unavailable_message(subject, trial, exc),
            )
            return False

        # v2.3.1: Increment session count to track recordings for zone reuse dialog
        self.live_calibration_coordinator.increment_session_count()

        # Mark the session active now that the zone gate has cleared and the
        # recording is about to start. Without this, stop/cancel later hits the
        # ``no_active_session`` guard (start_live_session sets this, but this
        # project entrypoint never did) and the UI live-context guards reset the
        # analysis-tab metadata to defaults. Reverted below if the service fails.
        self._active_live_session_id = experiment_id
        # Started by the Arduino's code 1: its code 0 must reach this session.
        self._triggered_session_id = experiment_id if external_trigger_armed else None
        self._update_state(
            StateCategory.PROCESSING,
            is_live_session_active=True,
            camera_index=camera_index,
            experiment_id=experiment_id,
            duration_s=duration_s,
        )

        # Prepara a aba "Análise" (zera contadores, re-inscreve o canvas e
        # religa o modo de análise). Este entrypoint NÃO passa por
        # start_live_session, então sem esta chamada a 2ª gravação do grid
        # recebia os frames mas o preview ficava congelado.
        self._prepare_analysis_tab_for_live_session()

        # v2.3.0: Store batch metadata for LiveBatchCoordinator registration
        self._active_wizard_data = {
            "experimental_group": group,
            "experiment_day": f"Dia_{day}",
            "subject_id": subject,
            "recording_duration_s": duration_s,
            "camera_index": camera_index,
            "is_batch_last_session": False,
        }
        live_trial.stamp_session_trial(self._active_wizard_data, trial)

        # Extract animals_per_aquarium from project data
        animals_per_aquarium = project_data.get("animals_per_aquarium", 1)

        # v2.3.0: Build analysis_config with batch metadata for video registration.
        # ``polygon_source`` is read from the calibration coordinator (auto vs
        # manual) so register_processing_outputs can stamp the session with the
        # provenance shown later in BlockDetailDialog.
        polygon_source = self.live_calibration_coordinator.last_polygon_source or "manual"
        analysis_config = {
            "group": group,
            "day": f"Dia_{day}",
            "subject_id": subject,
            "camera_index": camera_index,
            "polygon_source": polygon_source,
        }
        # Session metadata (CONTRACTS §4.1): the trial, only with trials.
        live_trial.stamp_session_trial(analysis_config, trial)

        prestart_step = (
            _("Countdown to start the live analysis.")
            if use_countdown and countdown_duration_s > 0
            else _("Starting the live analysis.")
        )
        self._publish_live_analysis_metadata(
            experiment_id=experiment_id,
            camera_index=camera_index,
            group=group,
            day=f"Dia_{day}",
            subject=subject,
            trial=trial,
        )
        self._publish_live_task_status(
            experiment_id=experiment_id,
            step=prestart_step,
        )
        self._set_live_analysis_ui_state(
            status_text=prestart_step,
            experiment_id=experiment_id,
            task_step=prestart_step,
            show_progress=True,
        )

        # Delegate to LiveCameraService (unified system).
        # Live project sessions always have full metadata, so the resolver
        # routes them into <project>/Grupo_X/Dia_Y/Sujeito_Z/live_{timestamp}/
        # alongside the pre-recorded artifacts for the same subject (resolved above).
        success = self.live_camera_service.start_session(
            camera_index=camera_index,
            duration_s=duration_s,
            experiment_id=experiment_id,
            analysis_interval_frames=analysis_interval_frames,
            analysis_offset_frames=analysis_offset_frames,
            display_interval_frames=display_interval_frames,
            record_video=True,  # Projects always record
            output_base_dir=resolved_base,
            session_folder_name=session_folder,
            animals_per_aquarium=animals_per_aquarium,
            use_external_preview=False,  # Use integrated canvas in Analysis tab
            analysis_config=analysis_config,
            zones_validated=True,
            use_countdown=use_countdown,
            countdown_duration_s=countdown_duration_s,
            # Live project: the project's analysis window (ADR-011).
            analysis_window=project_data.get("analysis_window"),
        )

        if not success:
            # Service failed to start — revert the active-session flag so a later
            # stop/cancel doesn't think a phantom session is running.
            self._active_live_session_id = None
            self._update_state(
                StateCategory.PROCESSING,
                is_live_session_active=False,
            )

        if success:
            self.last_start_outcome = LiveStartOutcome.STARTED
            # A trial being recorded counts as done for the next suggestion until its
            # trajectory reaches the disk (TASK-089 S5).
            live_trial.note_trial_started(
                self.project_manager,
                day=day,
                group=group,
                subject=subject,
                trial=trial,
                session_folder=(
                    Path(resolved_base) / session_folder
                    if resolved_base is not None and session_folder
                    else None
                ),
            )
            # Card "Processando" ao vivo: 1 aquário em sessão.
            self._publish_active_processing_count(1)
            # Polygon-source has been consumed for this session — reset so the next
            # session doesn't accidentally inherit a stale tag.
            self.live_calibration_coordinator.clear_last_polygon_source()
            self._publish_live_analysis_metadata(
                experiment_id=experiment_id,
                camera_index=camera_index,
                group=group,
                day=f"Dia_{day}",
                subject=subject,
                trial=trial,
            )
            # The trial being recorded is in the status line before the data is at
            # stake (TASK-089 S5): a suggested trial was never typed by the user.
            running_step = (
                _("Live analysis in progress.")
                if trial is None
                else live_trial.recording_trial_status(trial)
            )
            self._publish_live_task_status(
                experiment_id=experiment_id,
                step=running_step,
            )
            self._set_live_analysis_ui_state(
                status_text=running_step,
                experiment_id=experiment_id,
                task_step=running_step,
                show_progress=True,
                live_controls=True,
            )

        return success

    def __repr__(self) -> str:
        """Return string representation of LiveCameraSessionCoordinator."""
        return f"<LiveCameraSessionCoordinator(live_session={self.is_live_session_active()})>"
