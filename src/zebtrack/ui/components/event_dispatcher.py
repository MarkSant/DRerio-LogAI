"""Dispatcher de eventos para roteamento de eventos do EventBusV2.

Handles both Core-side dispatching (routing commands to orchestrators)
and UI-side dispatching (routing UI updates to widgets).
"""

import os
from collections.abc import Callable, Mapping
from dataclasses import fields, is_dataclass
from pathlib import Path
from tkinter import TclError
from typing import TYPE_CHECKING, Any, cast

import structlog

from zebtrack.core.services import live_trial
from zebtrack.i18n import _
from zebtrack.ui import payloads as payloads
from zebtrack.ui.components.analysis_view_controller import merge_live_metadata
from zebtrack.ui.event_bus_v2 import Event, EventBusV2, UIEvents
from zebtrack.ui.sentinels import no_day_label, no_group_label, not_reported_label
from zebtrack.ui.terminology import animal_model_of

if TYPE_CHECKING:
    from zebtrack.ui.gui import ApplicationGUI
else:
    ApplicationGUI = Any

log = structlog.get_logger()


def _payload_to_dict(payload: payloads.EventPayload | dict[str, Any]) -> dict[str, Any]:
    if isinstance(payload, dict):
        return payload
    if is_dataclass(payload) and not isinstance(payload, type):
        return {field.name: getattr(payload, field.name) for field in fields(payload)}
    return {}


def _payload_get(payload: payloads.EventPayload | dict[str, Any], key: str, default=None):
    if is_dataclass(payload) and not isinstance(payload, type):
        return getattr(payload, key, default)
    if isinstance(payload, dict):
        return payload.get(key, default)
    return default


class EventDispatcher:
    """Dispatcher for routing EventBusV2 events to appropriate handlers.

    Adapts to both MainViewModel (Core) and ApplicationGUI (UI) usage.
    """

    # Parameter passing modes
    MODE_NO_PARAMS = "no_params"
    MODE_KWARGS_ALL = "kwargs_all"
    MODE_KWARGS_GET = "kwargs_get"
    MODE_POSITIONAL = "positional"
    MODE_POSITIONAL_OPTIONAL = "positional_optional"

    def __init__(self, context: "EventBusV2 | ApplicationGUI | None"):
        """Initialize the event dispatcher.

        Args:
            context: Can be an EventBusV2 instance (Core usage)
                     or ApplicationGUI (UI usage).
        """
        self.log = structlog.get_logger()
        self.handlers: dict[UIEvents | str, Callable] = {}

        # Detect context type
        self.gui: ApplicationGUI | None = None
        self.event_bus: EventBusV2 | None = None

        if context is None:
            self.event_bus = None
        elif hasattr(context, "subscribe") and callable(getattr(context, "subscribe", None)):
            # Context behaves like EventBusV2 (preferred branch to keep mocks working)
            self.event_bus = cast(EventBusV2, context)
        elif hasattr(context, "event_bus"):
            # Context is likely ApplicationGUI
            self.gui = cast(ApplicationGUI, context)
            self.event_bus = cast(EventBusV2 | None, getattr(context, "event_bus", None))
        else:
            # Fallback/Unknown - treat as raw event bus reference
            self.event_bus = cast(EventBusV2, context)

        # Audit Erro 2 round 6 (2026-05-25): pending payload queues. If the
        # analysis_display_widget is not yet built when an event arrives
        # (e.g. the tab was constructed lazily or the user navigated away),
        # we stash the LAST payload so we can re-apply it as soon as the
        # widget becomes available. Single-slot per event type so we never
        # apply stale data.
        self._pending_analysis_metadata: Any | None = None
        self._pending_processing_stats: dict[str, Any] | None = None
        self._pending_processing_mode: Any | None = None
        self._last_analysis_metadata: dict[str, Any] = {}

    def _require_gui(self) -> "ApplicationGUI":
        if self.gui is None:
            raise RuntimeError("EventDispatcher requires ApplicationGUI context for UI events.")
        return self.gui

    @staticmethod
    def _finish_drawing_is_interactive_edit(gui: Any) -> bool:
        """True when "Finalizar Desenho" is acting on an interactive edit.

        An interactive edit is active when an editing zone is set (arena/ROI)
        AND there are edited polygon points. In that case "Finalizar Desenho"
        must be a benign no-op (the polygon is already complete) instead of
        running ``on_canvas_double_click``, which operates on the in-progress
        drawing and would revert the user's vertex adjustments. The actual
        commit is done by "Salvar Edição" / "Concluir".
        """
        cm = getattr(gui, "canvas_manager", None)
        editing = bool(
            getattr(cm, "current_editing_zone", None) or getattr(gui, "current_editing_zone", None)
        )
        has_edited_points = bool(getattr(gui, "edited_polygon_points", None))
        return editing and has_edited_points

    def _run_on_ui_thread(self, callback: Callable[[], None]) -> None:
        """Schedule callback on Tk main thread when possible.

        Falls back to direct execution when root/after is unavailable.
        """
        gui = self._require_gui()
        root = getattr(gui, "root", None)
        if root is not None and hasattr(root, "after"):
            try:
                root.after(0, callback)
                return
            except Exception:
                self.log.debug("event_dispatcher.ui_after_fallback", exc_info=True)
        callback()

    @staticmethod
    def _has_meaningful_analysis_metadata(metadata: dict[str, Any]) -> bool:
        """Return True when payload has at least one usable metadata field."""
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

    def _is_live_metadata_context(self) -> bool:
        """Return True while metadata events belong to a live-session flow."""
        gui = self._require_gui()
        controller = getattr(gui, "controller", None)

        state_manager = getattr(controller, "state_manager", None)
        get_processing_state = getattr(state_manager, "get_processing_state", None)
        if callable(get_processing_state):
            try:
                processing_state = get_processing_state()
            except Exception as exc:
                log.debug("event_dispatcher.live_state_probe.failed", error=str(exc))
                processing_state = None
            if processing_state is not None and bool(
                getattr(processing_state, "is_live_session_active", False)
            ):
                return True

        live_coordinator = getattr(controller, "live_camera_session_coordinator", None)
        if getattr(live_coordinator, "_pending_live_context", None):
            return True

        is_active_fn = getattr(live_coordinator, "is_live_session_active", None)
        if callable(is_active_fn):
            try:
                return bool(is_active_fn())
            except Exception as exc:
                log.debug("event_dispatcher.live_coordinator_probe.failed", error=str(exc))
                return False

        return False

    def _normalize_analysis_metadata(self, metadata: Any) -> dict[str, Any]:
        """Merge partial live metadata updates with the last valid live payload."""
        candidate = dict(metadata) if isinstance(metadata, dict) else {}

        if self._is_live_metadata_context():
            merged = merge_live_metadata(self._last_analysis_metadata, candidate)
            if self._has_meaningful_analysis_metadata(merged):
                self._last_analysis_metadata = dict(merged)
                return merged
            return candidate

        if self._has_meaningful_analysis_metadata(candidate):
            self._last_analysis_metadata = dict(candidate)
        else:
            self._last_analysis_metadata = {}
        return candidate

    # --- Core Dispatching Methods (Used by MainViewModel) ---

    def register_handler(
        self,
        event_name: UIEvents,
        handler: Callable,
        param_names: list[str] | None = None,
        mode: str = MODE_NO_PARAMS,
    ) -> None:
        """Register a handler for a specific event."""
        if not self.event_bus:
            self.log.warning("event_dispatcher.no_event_bus", event_name=event_name)
            return

        dispatcher = self._create_dispatcher(handler, param_names, mode)
        self.event_bus.subscribe(event_name, dispatcher)
        self.handlers[event_name] = dispatcher

    def _create_dispatcher(
        self,
        handler: Callable,
        param_names: list[str] | None,
        mode: str,
    ) -> Callable:
        """Create dispatcher function that adapts event data for the handler."""

        def dispatcher(payload: payloads.EventPayload) -> None:
            data = _payload_to_dict(payload)
            try:
                if mode == self.MODE_NO_PARAMS:
                    handler()
                elif mode == self.MODE_KWARGS_ALL:
                    handler(**data)
                elif mode == self.MODE_KWARGS_GET:
                    kwargs = {param: data.get(param) for param in (param_names or [])}
                    handler(**kwargs)
                elif mode == self.MODE_POSITIONAL:
                    args = [data[param] for param in (param_names or [])]
                    handler(*args)
                elif mode == self.MODE_POSITIONAL_OPTIONAL:
                    args = [data.get(param) for param in (param_names or [])]
                    handler(*args)
            except Exception as e:
                self.log.error("event_dispatcher.handler_error", error=str(e), mode=mode)

        return dispatcher

    def register_direct_handler(self, event_name: UIEvents, handler: Callable) -> None:
        """Register a direct handler (no parameter adaptation)."""
        if not self.event_bus:
            return
        self.event_bus.subscribe(event_name, handler)
        self.handlers[event_name] = handler

    def unregister_handler(self, event_name: UIEvents) -> None:
        """Remove a previously registered handler, if it exists."""
        dispatcher = self.handlers.pop(event_name, None)
        if not dispatcher or not self.event_bus:
            return

        unsubscribe = getattr(self.event_bus, "unsubscribe", None)
        if callable(unsubscribe):
            try:
                unsubscribe(event_name, dispatcher)
            except Exception as exc:
                self.log.warning(
                    "event_dispatcher.unsubscribe_failed",
                    event_name=event_name,
                    error=str(exc),
                )

    def get_registered_count(self) -> int:
        """Return the total number of handlers currently registered."""
        return len(self.handlers)

    # --- UI Dispatching Methods (Used by ApplicationGUI) ---

    def register_event_bus_handlers(self) -> None:
        """Register handlers specific to the GUI instance."""
        if not self.gui or not self.event_bus:
            return

        event_bus = self.event_bus

        # Class roles (ADR-009) are saved from the global model configuration
        # too, with no zone tab open, so this lives in the once-per-GUI wiring
        # rather than in the zone-tab subscriptions.
        event_bus.subscribe(
            UIEvents.CLASS_ROLES_CHANGED,
            self._on_class_roles_changed,
        )

    def subscribe_to_ui_events(self) -> None:  # noqa: C901
        """Subscribe to UI-related events.

        Cyclomatic complexity (~22) sits just above the project's strict
        threshold of 20 because this is the central UI event wiring table —
        breaking it apart would scatter related subscriptions and make the
        bus surface harder to audit. Suppressed deliberately.
        """
        if not self.gui or not self.event_bus:
            return

        gui = self._require_gui()
        event_bus = self.event_bus

        # Import UIEvents to use constants

        # Navigation & Lifecycle
        def _navigate_welcome(d: payloads.EventPayload) -> None:
            gui.widget_factory.create_welcome_frame()

        event_bus.subscribe(UIEvents.UI_NAVIGATE_TO_WELCOME, _navigate_welcome)

        def _navigate_project_view(d: payloads.EventPayload) -> None:
            gui.root.after(0, gui.project_initializer.load_project_view)

        event_bus.subscribe(UIEvents.UI_NAVIGATE_TO_PROJECT_VIEW, _navigate_project_view)

        def _on_project_closed(d: payloads.EventPayload) -> None:
            # The next project rebuilds the analysis tab, and the replay would show
            # this one's last animal and counters there.
            self._pending_analysis_metadata = None
            self._pending_processing_stats = None
            self._pending_processing_mode = None
            self._last_analysis_metadata = {}
            gui.state_synchronizer._destroy_notebook_and_main_controls()

        event_bus.subscribe(UIEvents.PROJECT_CLOSED, _on_project_closed)

        # Generic UI updates — schedule via root.after so the event bus handler
        # returns immediately and is not counted as "slow" by the timing monitor.
        def _show_info(d: payloads.EventPayload) -> None:
            gui.root.after(
                0,
                lambda: gui.dialog_manager.show_info(
                    _payload_get(d, "title", "Info"),
                    _payload_get(d, "message", ""),
                ),
            )

        def _show_warning(d: payloads.EventPayload) -> None:
            gui.root.after(
                0,
                lambda: gui.dialog_manager.show_warning(
                    _payload_get(d, "title", _("Warning")),
                    _payload_get(d, "message", ""),
                ),
            )

        def _show_error(d: payloads.EventPayload) -> None:
            gui.root.after(
                0,
                lambda: gui.dialog_manager.show_error(
                    _payload_get(d, "title", _("Error")),
                    _payload_get(d, "message", ""),
                ),
            )

        event_bus.subscribe(UIEvents.UI_SHOW_INFO, _show_info)
        event_bus.subscribe(UIEvents.UI_SHOW_WARNING, _show_warning)
        event_bus.subscribe(UIEvents.UI_SHOW_ERROR, _show_error)

        # ``SHOW_*`` são os MESMOS pedidos, publicados sem o prefixo ``UI_`` por
        # project_lifecycle_coordinator, project_workflow_adapter,
        # analysis_pipeline_runner, video_context_factory e
        # analysis_control_view_model. Só os ``UI_*`` tinham assinante, e
        # ``EventBusV2.publish`` abre com ``if not handlers: return`` — sem log,
        # sem erro. O sintoma era o assistente fechar sem criar projeto e sem
        # dizer por quê: a mensagem de "Configuração Inválida" ia para
        # ``SHOW_ERROR`` e morria ali.
        #
        # Assinar os dois nomes com o MESMO handler, em vez de renomear os
        # publicadores: os nomes sem prefixo estão espalhados pelo pipeline de
        # análise, e trocá-los lá só moveria o risco de um alias errado para
        # outro arquivo. Os payloads são idênticos (``MessagePayload``), então
        # o handler serve aos dois sem adaptação.
        event_bus.subscribe(UIEvents.SHOW_INFO, _show_info)
        event_bus.subscribe(UIEvents.SHOW_WARNING, _show_warning)
        event_bus.subscribe(UIEvents.SHOW_ERROR, _show_error)

        # External Triggers
        event_bus.subscribe(
            UIEvents.UI_SHOW_EXTERNAL_TRIGGER_NOTICE,
            lambda d: gui.dialog_manager.show_external_trigger_notice(
                _payload_get(d, "session_label", "") or _payload_get(d, "folder_name", ""),
                **(
                    {
                        k: v
                        for k, v in _payload_to_dict(d).items()
                        if k not in ("session_label", "folder_name")
                    }
                ),
            ),
        )
        event_bus.subscribe(
            UIEvents.UI_CLEAR_EXTERNAL_TRIGGER_NOTICE,
            lambda d: gui.dialog_manager.clear_external_trigger_notice(),
        )

        # Status updates.
        #
        # Marshalled: this arrives from WORKER threads on both pipelines — the
        # ProcessingMonitor thread while ReportGenerationCoordinator builds the
        # .docx, and LiveSessionManager during a live session. ``StringVar.set``
        # is a Tcl call, and Tcl is single-threaded, so writing it off the main
        # thread is undefined behaviour, not a style nit.
        #
        # BOTH names get the SAME marshalled handler. ``SET_STATUS`` (no ``UI_``
        # prefix) is the alias published by progress_notifier,
        # tracking_session_runner and analysis_control_view_model — and those
        # are worker-thread call sites too, so leaving the alias on a raw
        # ``status_var.set`` would let the unsafe write back in through the
        # side door while the prefixed name looked fixed.
        def _on_set_status(d: payloads.EventPayload) -> None:
            message = _payload_get(d, "message", "")
            self._run_on_ui_thread(lambda: gui.status_var.set(message))

        event_bus.subscribe(UIEvents.UI_SET_STATUS, _on_set_status)
        event_bus.subscribe(UIEvents.SET_STATUS, _on_set_status)

        # View navigation
        event_bus.subscribe(
            UIEvents.UI_SELECT_TAB,
            lambda d: gui.notebook.select(
                getattr(gui, f"{_payload_get(d, 'tab_name', '')}_frame", 0)
            )
            if gui.notebook
            else None,
        )

        # Single video zone setup (Decoupling from MainViewModel)
        event_bus.subscribe(
            UIEvents.SETUP_ZONE_DEFINITION_FOR_SINGLE_VIDEO,
            self._handle_setup_zone_definition_for_single_video,
        )

        # Analysis Updates
        # Audit Erro 2 round 6 (2026-05-25): stash the LAST stats payload so
        # ``drain_pending_to_widget`` can replay it once the analysis tab is
        # finally rendered. Without this, frames published before the tab
        # was built were dropped silently and the labels stuck on "-".
        def _on_processing_stats(d) -> None:
            stats = _payload_get(d, "stats", {}) or {}
            self._pending_processing_stats = dict(stats) if isinstance(stats, dict) else None
            widget = getattr(self.gui, "analysis_display_widget", None)
            if widget is None:
                log.debug(
                    "event_dispatcher.processing_stats.queued_widget_missing",
                    has_stats=bool(stats),
                )
                return
            # Published by the worker's monitor thread; the widget belongs to Tk.
            self._run_on_ui_thread(lambda: gui.state_synchronizer.update_processing_stats(**stats))

        event_bus.subscribe(
            UIEvents.UI_UPDATE_PROCESSING_STATS,
            _on_processing_stats,
        )

        # Card "Processando" ao vivo (nº de aquários sob análise AGORA). Atualiza
        # SÓ a chave "processing" nos dois widgets de status (Processamento e
        # Relatórios + Visão Geral); update_status_counts ignora chaves ausentes,
        # então os demais cards (Total/Pendentes/...) não são tocados.
        def _on_processing_count(d) -> None:
            count = _payload_get(d, "count", 0)

            def _apply() -> None:
                for attr in ("processing_reports_widget", "project_overview_widget"):
                    widget = getattr(gui, attr, None)
                    if widget is not None and hasattr(widget, "update_status_counts"):
                        widget.update_status_counts({"processing": count})

            self._run_on_ui_thread(_apply)

        event_bus.subscribe(
            UIEvents.UI_UPDATE_PROCESSING_COUNT,
            _on_processing_count,
        )

        # Audit Erro 2 round 4 (2026-05-25): wrap with diagnostics. The
        # publish from live_camera_session_coordinator was reaching the
        # event bus (publisher log confirms data), but the widget never
        # received it. We log at THREE points so the next run pinpoints
        # where the chain breaks: (1) subscriber lambda invoked,
        # (2) UI-thread callback dispatched, (3) controller method actually
        # called. If only (1) appears, the after(0,...) wrapper is failing.
        # If (1)+(2) appear but not (3), the controller reference is stale.
        def _on_analysis_metadata(d) -> None:
            payload_metadata = self._normalize_analysis_metadata(_payload_get(d, "metadata"))
            normalized_payload = {"metadata": payload_metadata}
            try:
                log.info(
                    "event_dispatcher.analysis_metadata.received_in_subscriber",
                    has_gui=self.gui is not None,
                    has_controller=bool(getattr(self.gui, "analysis_view_controller", None)),
                    metadata_keys=list(payload_metadata.keys()),
                )
            # except Exception justified: telemetry must never raise into bus.
            except Exception:
                log.debug(
                    "event_dispatcher.analysis_metadata.diag_log_failed",
                    exc_info=True,
                )

            # Audit Erro 2 round 6 (2026-05-25): stash the LAST metadata
            # payload so ``drain_pending_to_widget`` can replay it once the
            # widget is finally rendered.
            self._pending_analysis_metadata = normalized_payload

            def _dispatch(payload=normalized_payload) -> None:
                try:
                    log.info(
                        "event_dispatcher.analysis_metadata.ui_thread_dispatched",
                    )
                    controller = getattr(self.gui, "analysis_view_controller", None)
                    if controller is None:
                        log.warning(
                            "event_dispatcher.analysis_metadata.controller_missing",
                        )
                        return
                    controller.update_analysis_metadata(metadata=_payload_get(payload, "metadata"))
                # except Exception justified: surface UI failures explicitly
                # rather than silently dropping into the Tk callback eater.
                except Exception as exc:
                    log.error(
                        "event_dispatcher.analysis_metadata.dispatch_failed",
                        error=str(exc),
                        exc_info=True,
                    )

            self._run_on_ui_thread(_dispatch)

        event_bus.subscribe(
            UIEvents.UI_UPDATE_ANALYSIS_METADATA,
            _on_analysis_metadata,
        )
        # Audit Erro 2 round 5 (2026-05-25): the diagnostic logs round 4
        # added didn't appear in user logs — confirm subscription was
        # actually registered. Also register a SECOND, sync-direct handler
        # as a redundant safety net: if the async one is silently dropping,
        # this one still updates the StringVars.
        log.info(
            "event_dispatcher.subscribed_to_analysis_metadata",
            event_bus_id=id(event_bus),
            event_name=str(UIEvents.UI_UPDATE_ANALYSIS_METADATA),
        )

        def _on_analysis_metadata_backup(d) -> None:
            """Backup handler scheduled on the UI thread via ``root.after(0, ...)``.

            Round 5 originally invoked Tkinter ``StringVar.set`` from the
            publisher thread as a "safety net" — Copilot review (PR #388,
            comment 3300599873) correctly flagged that this violates the
            project rule "worker → UI must go through root.after(0, ...)"
            and can intermittently crash/hang Tk. The backup is now also
            UI-thread-scheduled; if the original async dispatch silently
            fails (e.g. controller attr missing during a tab switch), this
            second one still runs through the Tk event loop and updates the
            StringVars from the main thread.
            """

            def _apply(payload=d) -> None:
                try:
                    payload_metadata = _payload_get(payload, "metadata") or {}
                    log.info(
                        "event_dispatcher.analysis_metadata.backup_invoked",
                        has_data=bool(payload_metadata),
                        keys=list(payload_metadata.keys())
                        if isinstance(payload_metadata, dict)
                        else None,
                    )
                    controller = getattr(self.gui, "analysis_view_controller", None)
                    if controller is not None:
                        controller.update_analysis_metadata(metadata=payload_metadata)
                        return

                    widget = getattr(self.gui, "analysis_display_widget", None)
                    if widget is None:
                        log.warning("event_dispatcher.analysis_metadata.backup_widget_missing")
                        return
                    group = payload_metadata.get("group") or no_group_label()
                    day = (
                        payload_metadata.get("day")
                        or payload_metadata.get("day_label")
                        or no_day_label()
                    )
                    subject = (
                        payload_metadata.get("subject")
                        or payload_metadata.get("subject_id")
                        or not_reported_label()
                    )
                    if hasattr(widget, "set_metadata"):
                        widget.set_metadata(
                            group=str(group),
                            day=str(day),
                            subject=str(subject),
                            trial=live_trial.session_trial(payload_metadata),
                        )
                    profile = payload_metadata.get("profile") or "default"
                    if hasattr(widget, "set_profile"):
                        widget.set_profile(str(profile))
                # except Exception justified: backup must surface failure to
                # logs rather than abort the publish.
                except Exception as exc:
                    log.error(
                        "event_dispatcher.analysis_metadata.backup_failed",
                        error=str(exc),
                        exc_info=True,
                    )

            self._run_on_ui_thread(_apply)

        event_bus.subscribe(
            UIEvents.UI_UPDATE_ANALYSIS_METADATA,
            _on_analysis_metadata_backup,
        )

        event_bus.subscribe(
            UIEvents.UI_UPDATE_SOCIAL_SUMMARY,
            lambda d: self._run_on_ui_thread(
                lambda: gui.state_synchronizer.update_social_summary(**_payload_to_dict(d))
            ),
        )
        event_bus.subscribe(
            UIEvents.UI_UPDATE_ANALYSIS_TASK_STATUS,
            lambda d: self._run_on_ui_thread(
                lambda: gui.state_synchronizer.update_analysis_task_status(**_payload_to_dict(d))
            ),
        )
        event_bus.subscribe(
            UIEvents.UI_UPDATE_DETECTION_OVERLAY,
            lambda d: self._run_on_ui_thread(
                lambda: gui.analysis_view_controller.update_detection_overlay(
                    detections=_payload_get(d, "detections"),
                    report=_payload_get(d, "report"),
                    class_roles=_payload_get(d, "class_roles"),
                )
            ),
        )

        # Project View Updates
        event_bus.subscribe(
            UIEvents.UI_VIDEO_HIERARCHY_SNAPSHOT_UPDATED,
            lambda d: gui.video_selector_manager.on_video_hierarchy_snapshot_updated(
                _payload_get(d, "snapshot", [])
            ),
        )

        # Marshalled: ``refresh_project_views`` rebuilds Treeview rows
        # synchronously, and the video-completion path publishes this from the
        # ProcessingMonitor thread (output registration, then completion).
        def _on_refresh_project_views(d: payloads.EventPayload) -> None:
            reason = _payload_get(d, "reason")
            # ``bool(...)``, not the _payload_get default: the payload declares
            # these as ``bool | None = None``, so the attribute always exists
            # and the default never applies — an omitted flag arrived as None
            # and was forwarded into a parameter typed ``bool``.
            append_summary = bool(_payload_get(d, "append_summary", False))
            immediate = bool(_payload_get(d, "immediate", False))
            self._run_on_ui_thread(
                lambda: gui.video_selector_manager.refresh_project_views(
                    reason=reason,
                    append_summary=append_summary,
                    immediate=immediate,
                )
            )

        event_bus.subscribe(UIEvents.UI_REFRESH_PROJECT_VIEWS, _on_refresh_project_views)

        # Weight Management
        event_bus.subscribe(
            UIEvents.UI_SET_ACTIVE_WEIGHT,
            lambda d: self._run_on_ui_thread(
                lambda: gui.weight_hardware_manager.set_active_weight_in_dropdown(
                    _payload_get(d, "weight_name")
                )
            ),
        )
        # Published from StateManager observers, which run on its thread pool:
        # every subscriber below that touches a widget is marshalled (A6-09).
        event_bus.subscribe(
            UIEvents.UI_UPDATE_OPENVINO_STATUS,
            lambda d: self._run_on_ui_thread(
                lambda: gui.weight_hardware_manager.update_openvino_status_display(
                    str(_payload_get(d, "status")) if _payload_get(d, "status") else "Unknown"
                )
            ),
        )
        event_bus.subscribe(
            UIEvents.UI_UPDATE_OPENVINO_CHECKBOX,
            lambda d: self._run_on_ui_thread(
                lambda: gui.weight_hardware_manager.update_openvino_checkbox(
                    bool(_payload_get(d, "is_checked", False))
                )
            ),
        )
        event_bus.subscribe(
            UIEvents.UI_UPDATE_WEIGHTS_LIST,
            lambda d: gui.weight_hardware_manager.update_weights_dropdown(
                list(_payload_get(d, "weights", []))
            ),
        )

        # Arduino / Hardware
        event_bus.subscribe(
            UIEvents.UI_UPDATE_ARDUINO_STATUS,
            lambda d: gui.arduino_dashboard_widget.update_status(
                bool(_payload_get(d, "connected", False)),
                str(_payload_get(d, "port")) if _payload_get(d, "port") else None,
            )
            if gui.arduino_dashboard_widget
            else None,
        )
        event_bus.subscribe(
            UIEvents.UI_APPEND_ARDUINO_LOG,
            lambda d: gui.arduino_dashboard_widget.append_log(str(_payload_get(d, "message") or ""))
            if gui.arduino_dashboard_widget
            else None,
        )
        event_bus.subscribe(
            UIEvents.ARDUINO_PORT_UPDATE_REQUESTED,
            self._handle_arduino_port_update,
        )

        # View Navigation & Modes
        def _handle_navigate_to_analysis(d):
            log.info("event_dispatcher.navigate_to_analysis_view.received")
            # Published by the StateManager observer pool (A6-09).
            self._run_on_ui_thread(gui.analysis_view_controller.start_analysis_view_mode)

        log.info(
            "event_dispatcher.subscribing_navigation",
            event_name=UIEvents.UI_NAVIGATE_TO_ANALYSIS_VIEW,
            event_bus_id=id(event_bus),
        )
        event_bus.subscribe(UIEvents.UI_NAVIGATE_TO_ANALYSIS_VIEW, _handle_navigate_to_analysis)
        event_bus.subscribe(
            UIEvents.UI_UPDATE_PROCESSING_MODE,
            self._handle_update_processing_mode,
        )

        # General UI
        event_bus.subscribe(
            UIEvents.UI_UPDATE_BUTTON_STATE,
            lambda d: gui.update_button_state(
                _payload_get(d, "button_name"),
                _payload_get(d, "state"),
            ),
        )
        event_bus.subscribe(
            UIEvents.UI_DISPLAY_FRAME,
            lambda d: gui.canvas_manager.update_video_frame(
                _payload_get(d, "frame"),  # type: ignore[arg-type]  # frame is Any from payload
                _payload_get(d, "detections"),
                class_roles=_payload_get(d, "class_roles"),
            ),
        )
        event_bus.subscribe(
            UIEvents.UI_DISPLAY_VIDEO_FRAME,
            lambda d: gui.canvas_manager.display_roi_video_frame(_payload_get(d, "video_path")),
        )

        # Zone Updates
        # Both are published by the StateManager observer pool on every project
        # open/close, so they are marshalled onto the Tk thread (A6-09).
        event_bus.subscribe(
            UIEvents.UI_REDRAW_ZONES,
            lambda d: self._run_on_ui_thread(
                lambda: gui.canvas_manager.redraw_zones_from_project_data(
                    _payload_get(d, "zone_data")
                )
            ),
        )
        event_bus.subscribe(
            UIEvents.UI_UPDATE_ZONE_LIST,
            lambda d: self._run_on_ui_thread(gui.canvas_manager.update_zone_listbox),
        )

        # Weight Management Interactive Requests
        event_bus.subscribe(
            UIEvents.UI_REQUEST_WEIGHT_TYPE,
            lambda d: gui.weight_hardware_manager.handle_request_weight_type(
                str(_payload_get(d, "filepath")) if _payload_get(d, "filepath") else ""
            ),
        )
        event_bus.subscribe(
            UIEvents.UI_REQUEST_WEIGHT_ACTION,
            lambda d: gui.weight_hardware_manager.handle_request_weight_action(
                str(_payload_get(d, "filepath")) if _payload_get(d, "filepath") else "",
                str(_payload_get(d, "weight_type")) if _payload_get(d, "weight_type") else "",
            ),
        )

    def _handle_arduino_port_update(self, data: payloads.EventPayload) -> None:
        """Reconnect the Arduino immediately when the user picks a new port.

        The dashboard's "Reverificar Portas" stores the chosen port in
        ``project_data["arduino_port"]`` and emits this event. Now that the
        ``ArduinoManager`` is a live singleton (``controller.arduino_manager``),
        reconnect on the new port right away and reflect the result in the
        dashboard, instead of deferring to the next recording.
        """
        if not self.gui:
            return
        gui = self._require_gui()

        port = str(_payload_get(data, "port") or "").strip()
        if not port:
            return

        controller = getattr(gui, "controller", None)
        manager = getattr(controller, "arduino_manager", None)
        settings = getattr(controller, "settings", None)
        dashboard = getattr(gui, "arduino_dashboard_widget", None)
        if manager is None or settings is None:
            log.warning("event_dispatcher.arduino_port_update.no_manager", port=port)
            return

        baud_rate = settings.arduino.baud_rate
        handshake = settings.arduino.handshake
        ack = settings.arduino.ack
        try:
            connected = bool(manager.connect(port, baud_rate, handshake=handshake, ack=ack))
        # except Exception justified: serial reconnection — hardware I/O boundary.
        except Exception as exc:
            connected = False
            log.error("event_dispatcher.arduino_port_update.failed", port=port, error=str(exc))

        log.info("event_dispatcher.arduino_port_update", port=port, connected=connected)
        if dashboard is not None:
            dashboard.update_status(connected=connected, port=port if connected else None)
            dashboard.append_log(
                _("✓ Reconnected on port {port}.").format(port=port)
                if connected
                else _("✗ Could not connect on port {port}.").format(port=port)
            )

    def _handle_update_processing_mode(self, data: payloads.EventPayload) -> None:
        """Handle UI_UPDATE_PROCESSING_MODE event.

        Expected payload: {"report": ProcessingReport}

        Audit Erro 2 round 6 (2026-05-25): stash the last payload so
        ``drain_pending_to_widget`` can re-apply it after the tab is built.
        """
        # Stash before any guard so the drain path always has the latest.
        self._pending_processing_mode = data

        if not self.gui:
            return

        gui = self._require_gui()
        if getattr(gui, "analysis_display_widget", None) is None:
            log.debug("event_dispatcher.processing_mode.queued_widget_missing")
            return
        report = _payload_get(data, "report")
        gui.state_synchronizer.update_processing_mode(report)

    def drain_pending_to_widget(self) -> None:
        """Re-apply the last stashed analysis-tab payloads.

        Audit Erro 2 round 6 (2026-05-25): the live session publishes
        metadata + stats + tracking-mode events at session start, but the
        ``analysis_display_widget`` may not exist yet (lazy tab build, or
        the user navigated away). Without replay, the labels stuck on
        "Grupo: --" / "Modo de rastreamento: --" / "Frames: -" forever.
        Call this from ``ApplicationGUI`` (or wherever the widget is set)
        right after the widget reference becomes available.
        """
        if self.gui is None:
            return
        widget = getattr(self.gui, "analysis_display_widget", None)
        if widget is None:
            return

        state_sync = getattr(self.gui, "state_synchronizer", None)
        controller = getattr(self.gui, "analysis_view_controller", None)

        # 1) Metadata: prefer the controller path, fall back to the widget
        # directly (same logic the regular subscriber uses).
        if self._pending_analysis_metadata is not None:
            payload = self._pending_analysis_metadata
            metadata = _payload_get(payload, "metadata") or {}
            try:
                if controller is not None:
                    controller.update_analysis_metadata(metadata=metadata)
                elif hasattr(widget, "set_metadata") and isinstance(metadata, dict):
                    widget.set_metadata(
                        group=str(metadata.get("group") or no_group_label()),
                        day=str(metadata.get("day") or metadata.get("day_label") or no_day_label()),
                        subject=str(
                            metadata.get("subject")
                            or metadata.get("subject_id")
                            or not_reported_label()
                        ),
                        trial=live_trial.session_trial(metadata),
                    )
                log.info(
                    "event_dispatcher.drain.analysis_metadata_applied",
                    via="controller" if controller else "widget_set_metadata",
                )
            # except Exception justified: drain best-effort.
            except Exception as exc:
                log.error(
                    "event_dispatcher.drain.analysis_metadata_failed",
                    error=str(exc),
                    exc_info=True,
                )

        # 2) Processing stats: replay through state_synchronizer.
        if self._pending_processing_stats is not None and state_sync is not None:
            try:
                state_sync.update_processing_stats(**self._pending_processing_stats)
                log.info(
                    "event_dispatcher.drain.processing_stats_applied",
                    keys=list(self._pending_processing_stats.keys()),
                )
            # except Exception justified: drain best-effort.
            except Exception as exc:
                log.error(
                    "event_dispatcher.drain.processing_stats_failed",
                    error=str(exc),
                    exc_info=True,
                )

        # 3) Tracking mode: replay through state_synchronizer.
        if self._pending_processing_mode is not None and state_sync is not None:
            try:
                report = _payload_get(self._pending_processing_mode, "report")
                if hasattr(state_sync, "update_processing_mode"):
                    state_sync.update_processing_mode(report)
                log.info("event_dispatcher.drain.processing_mode_applied")
            # except Exception justified: drain best-effort.
            except Exception as exc:
                log.error(
                    "event_dispatcher.drain.processing_mode_failed",
                    error=str(exc),
                    exc_info=True,
                )

    def _handle_setup_zone_definition_for_single_video(self, data: payloads.EventPayload) -> None:
        """Handler for single video zone setup event."""
        payload = _payload_to_dict(data)
        self.log.info(
            "event_dispatcher._handle_setup_zone_definition_for_single_video.called",
            has_gui=bool(self.gui),
            video_path=payload.get("video_path"),
        )
        if not self.gui:
            self.log.error("event_dispatcher._handle_setup_zone_definition_for_single_video.no_gui")
            return
        gui = self._require_gui()
        video_path = payload.get("video_path")
        config = payload.get("config")
        if video_path and config is not None:
            if hasattr(gui, "single_video_workflow"):
                self.log.info(
                    "event_dispatcher._handle_setup_zone_definition_for_single_video.calling_gui_method"
                )
                gui.single_video_workflow.setup_zone_definition_for_single_video(video_path, config)
            else:
                self.log.error(
                    "gui.missing_method", method="setup_zone_definition_for_single_video"
                )
        else:
            self.log.error(
                "event_dispatcher._handle_setup_zone_definition_for_single_video.missing_data",
                has_video_path=bool(video_path),
                has_config=config is not None,
            )

    def subscribe_zone_component_events(self) -> None:
        """Subscribe to events emitted by ZoneControlsWidget."""
        if not self.gui or not self.event_bus:
            return

        gui = self._require_gui()
        event_bus = self.event_bus

        # Barnes arena assistant (#633): the button only shows for a Barnes
        # project, re-checked whenever a project opens or the zone list redraws.
        event_bus.subscribe(UIEvents.ZONE_BARNES_ASSISTANT_OPEN, self._open_barnes_assistant)
        event_bus.subscribe(
            UIEvents.PROJECT_OPENED,
            lambda d: self._run_on_ui_thread(self.refresh_barnes_assistant_visibility),
        )
        event_bus.subscribe(
            UIEvents.UI_UPDATE_ZONE_LIST,
            lambda d: self._run_on_ui_thread(self.refresh_barnes_assistant_visibility),
        )
        self.refresh_barnes_assistant_visibility()

        # Drawing Actions
        event_bus.subscribe(
            UIEvents.ZONE_AUTO_DETECT_CLICKED,
            lambda d: gui.single_video_workflow.on_auto_detect_clicked(
                stabilization_frames=_payload_get(d, "stabilization_frames")
            ),
        )
        event_bus.subscribe(
            UIEvents.ZONE_DRAW_ARENA, lambda d: gui.canvas_manager.start_main_arena_drawing()
        )
        event_bus.subscribe(
            UIEvents.ZONE_DRAW_ROI, lambda d: gui.canvas_manager.start_roi_drawing()
        )

        # ROI Templates
        event_bus.subscribe(
            UIEvents.ZONE_TEMPLATE_APPLY,
            lambda d: gui._on_apply_roi_template(),
        )
        event_bus.subscribe(
            UIEvents.ZONE_TEMPLATE_SAVE,
            lambda d: gui.roi_template_manager.save_template(),
        )
        event_bus.subscribe(
            UIEvents.ZONE_TEMPLATE_IMPORT,
            lambda d: gui.dialog_manager.import_and_apply_roi_template(),
        )

        def _clear_applied_templates(_: payloads.EventPayload) -> None:
            gui.roi_template_manager.clear_applied_template_drawings()

        event_bus.subscribe(
            UIEvents.ZONE_TEMPLATE_CLEAR_APPLIED,
            _clear_applied_templates,
        )

        # Video Selector
        event_bus.subscribe(
            UIEvents.ZONE_VIDEO_SEARCH_CHANGED,
            lambda d: gui._filter_video_tree(),
        )
        event_bus.subscribe(
            UIEvents.ZONE_VIDEO_DOUBLE_CLICK,
            lambda d: gui.canvas_manager.load_selected_video_frame(),
        )
        event_bus.subscribe(
            UIEvents.ZONE_VIDEO_FRAME_LOAD,
            lambda d: gui.canvas_manager.load_selected_video_frame(),
        )

        # Zone List
        event_bus.subscribe(
            UIEvents.ZONE_AQUARIUM_SELECTED,
            lambda d: gui.canvas_manager.update_zone_listbox(),
        )
        # Processing mode change (parallel vs sequential for multi-aquarium)
        event_bus.subscribe(
            UIEvents.ZONE_PROCESSING_MODE_CHANGED,
            lambda d: gui.canvas_manager.update_processing_mode(
                _payload_get(d, "sequential", False)
            ),
        )
        event_bus.subscribe(
            UIEvents.ZONE_LIST_ITEM_DOUBLE_CLICK,
            lambda d: gui.canvas_manager.edit_selected_zone_vertices(),
        )
        event_bus.subscribe(
            UIEvents.ZONE_LIST_ITEM_RIGHT_CLICK,
            lambda d: gui.menu_manager.show_roi_context_menu(
                x=_payload_get(d, "x", 0),
                y=_payload_get(d, "y", 0),
                item_id=_payload_get(d, "item_id"),
            ),
        )

        # Interactive Editing
        event_bus.subscribe(UIEvents.ZONE_SAVE_ARENA, lambda d: gui.canvas_manager.save_arena())
        event_bus.subscribe(
            UIEvents.ZONE_DISCARD_ARENA, lambda d: gui.canvas_manager.discard_arena()
        )

        def _handle_finish_drawing(d):
            # Em modo de EDIÇÃO interativa (ex.: polígono auto-detectado ou
            # reutilizado com vértices ajustados), o polígono já está completo.
            # "Finalizar Desenho" NÃO deve salvar nem encerrar a edição: salvar
            # aqui (save_arena) removia a barra de botões — impedindo "Salvar
            # Edição" — e redesenhava revertendo o polígono à auto-detecção; e
            # on_canvas_double_click reverteria o polígono (opera sobre o
            # desenho-em-andamento, não sobre edited_polygon_points). Mantém a
            # edição e a barra intactas e orienta o usuário a usar "Salvar
            # Edição" (o commit real). "Concluir" também salva a edição ativa.
            if EventDispatcher._finish_drawing_is_interactive_edit(gui):
                if hasattr(gui, "set_status"):
                    gui.set_status(_("Position adjusted. Click 'Save Edit' to confirm."))
                return
            gui.canvas_manager.event_handler.on_canvas_double_click(None)
            if hasattr(gui, "set_status"):
                gui.set_status(_("✓ Drawing finished. Click 'Save Edit' to confirm."))

        def _handle_open_roi_settings(_d):
            """Send the user to the ROI section of the Advanced Settings tab.

            The Zone tab only SUMMARISES the effective rule now; this is the
            single editor for the rule and all of its parameters.
            """
            widget = getattr(gui, "config_editor_widget", None)
            notebook = getattr(gui, "notebook", None)
            if widget is None or notebook is None:
                # The Advanced Settings tab is not built in every layout (e.g.
                # a live project before the analysis widgets are mounted). Say
                # so instead of silently doing nothing on a click.
                gui.set_status(_("Advanced Settings tab is not available yet."))
                return
            try:
                notebook.select(widget)
            # except TclError justified: the tab may not be attached to this
            # notebook; fall back to a status message rather than crashing the
            # Tk callback.
            except TclError:
                gui.set_status(_("Advanced Settings tab is not available yet."))
                return
            focus = getattr(widget, "focus_roi_section", None)
            if callable(focus):
                focus()

        event_bus.subscribe(UIEvents.ZONE_OPEN_ROI_SETTINGS, _handle_open_roi_settings)
        event_bus.subscribe(UIEvents.ZONE_FINISH_DRAWING, _handle_finish_drawing)
        event_bus.subscribe(
            UIEvents.ZONE_CONCLUDE_VIDEO,
            lambda d: gui.zone_control_builder._on_conclude_video(),
        )

        # Zone Context Menu Actions (Copy/Paste/Delete)
        event_bus.subscribe(
            UIEvents.ZONE_COPY_ZONES,
            lambda d: gui.canvas_manager.copy_zones_from_video(_payload_get(d, "video_path")),
        )
        event_bus.subscribe(
            UIEvents.ZONE_PASTE_ZONES,
            lambda d: gui.canvas_manager.paste_zones_to_video(_payload_get(d, "video_path")),
        )
        event_bus.subscribe(
            UIEvents.ZONE_DELETE_ZONES,
            lambda d: gui.canvas_manager.delete_zones_from_video(_payload_get(d, "video_path")),
        )

        # Multi-Aquarium Success
        event_bus.subscribe(
            UIEvents.ZONE_MULTI_AUTO_DETECT_SUCCESS,
            lambda d: gui.canvas_manager.on_multi_auto_detect_success(_payload_to_dict(d)),
        )

        # Multi-Aquarium Assignment Dialog (Triggered by CanvasManager)
        event_bus.subscribe(
            UIEvents.ZONE_SHOW_AQUARIUM_ASSIGNMENT_DIALOG,
            self._on_show_aquarium_assignment_dialog,
        )

        # Analysis window (ADR-011) saved by the zone tab's panel.
        event_bus.subscribe(
            UIEvents.ANALYSIS_WINDOW_SPEC_CHANGED,
            self._on_analysis_window_spec_changed,
        )

        # -- v8 F5: live analysis window phase (ADR-011) --
        event_bus.subscribe(
            UIEvents.ANALYSIS_WINDOW_STATE_CHANGED,
            self._on_analysis_window_state_changed,
        )

    # ------------------------------------------------------------------
    # Barnes arena assistant (#633)
    # ------------------------------------------------------------------

    def _barnes_project_manager(self) -> Any | None:
        gui = self.gui
        controller = getattr(gui, "controller", None) if gui is not None else None
        return getattr(controller, "project_manager", None) if controller is not None else None

    def _is_barnes_project(self) -> bool:
        """The ONE question the button asks: does the profile say ``barnes``?"""
        from zebtrack.core.services.experiment_profile import (
            ProtocolId,
            resolve_experiment_profile,
        )

        project_manager = self._barnes_project_manager()
        project_data = getattr(project_manager, "project_data", None)
        if not isinstance(project_data, Mapping):
            return False
        return resolve_experiment_profile(project_data).protocol is ProtocolId.BARNES

    def refresh_animal_terminology(self) -> None:
        """Word the Zones tab's arena controls for the open project's animal model.

        Display only (ui/terminology); a zebrafish or legacy project, or no project
        at all, keeps today's text. Runs wherever the Barnes button is refreshed,
        i.e. on project open and on every zone-list update.
        """
        gui = self.gui
        controls = getattr(gui, "zone_controls", None) if gui is not None else None
        setter = getattr(controls, "set_animal_model", None)
        if not callable(setter):
            return
        project_data = getattr(self._barnes_project_manager(), "project_data", None)
        setter(animal_model_of(project_data if isinstance(project_data, Mapping) else None))

    def refresh_barnes_assistant_visibility(self) -> None:
        """Show the Zones tab's Barnes assistant button only for a Barnes project."""
        self.refresh_animal_terminology()
        gui = self.gui
        controls = getattr(gui, "zone_controls", None) if gui is not None else None
        setter = getattr(controls, "set_barnes_assistant_visible", None)
        if not callable(setter):
            return
        setter(self._is_barnes_project())

    @staticmethod
    def _barnes_target_video(project_manager: Any, gui: Any) -> str | None:
        """The video (or live snapshot) whose zones the Zones tab is editing.

        Live projects keep their zones under the reference-frame key, as
        ``MultiAquariumCoordinator.save_manual_arena`` does.
        """
        target: str | None = None
        if project_manager.get_project_type() == "live":
            target = (
                project_manager.get_last_zone_video() or project_manager.get_active_zone_video()
            )
        else:
            target = project_manager.get_active_zone_video() or getattr(
                gui, "pending_single_video_path", None
            )
        return str(target) if target else None

    @staticmethod
    def _barnes_video_label(video: Mapping[str, Any]) -> str:
        """Display label of a project video: group / day / subject / file name."""
        raw = video.get("metadata")
        metadata: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        parts = [str(metadata[key]) for key in ("group", "day", "subject") if metadata.get(key)]
        parts.append(Path(str(video.get("path", ""))).name)
        return " / ".join(parts)

    def _barnes_detect_table(self, video_path: Path | str) -> list[tuple[float, float]] | None:
        """Run the Zones tab's own arena auto-detection and return the outline.

        Goes through ``ZONE_AUTO_DETECT`` (one arena), i.e. the same
        ``MultiAquariumCoordinator.run_aquarium_detection`` the "Detect" button
        reaches; that path saves the outline as the video's arena. The detection
        reports nothing back, so the arena is compared before and after: an
        UNCHANGED outline means nothing was detected (a stale arena is never
        presented as a detection).
        """
        gui = self._require_gui()
        project_manager = self._barnes_project_manager()
        if project_manager is None:
            return None
        controls = getattr(gui, "zone_controls", None)
        frames_var = getattr(controls, "stabilization_frames_var", None)
        try:
            frames = max(1, int(frames_var.get())) if frames_var is not None else 10
        except (TypeError, ValueError):
            frames = 10

        def arena() -> list[tuple[float, float]]:
            polygon = project_manager.get_zone_data(video_path, fallback_to_global=False).polygon
            return [(float(p[0]), float(p[1])) for p in polygon]

        before = arena()
        self.publish_event(
            UIEvents.ZONE_AUTO_DETECT,
            payloads.ZoneAutoDetectPayload(
                video_path=os.fspath(video_path),
                stabilization_frames=frames,
                expected_count=1,
            ),
        )
        after = arena()
        if not after or after == before:
            self.log.info("event_dispatcher.barnes_assistant.table_not_detected")
            return None
        return after

    def _open_barnes_assistant(self, _data: payloads.EventPayload) -> None:
        """Handle ``ZONE_BARNES_ASSISTANT_OPEN``: open the assistant on the shown frame."""
        from zebtrack.analysis.protocols.barnes.contract import (
            LAYOUT_METADATA_KEY,
            BarnesLayout,
            parse_barnes_params,
            parse_barnes_video_inputs,
        )
        from zebtrack.analysis.protocols.base import (
            protocol_inputs_for,
            protocol_inputs_of_entry,
        )
        from zebtrack.core.detection.barnes_geometry import (
            BarnesGeometryError,
            ellipse_from_polygon,
        )
        from zebtrack.core.services.experiment_profile import (
            ProtocolId,
            resolve_experiment_profile,
        )
        from zebtrack.ui.dialogs.barnes_layout_dialog import (
            BarnesAssistantInputs,
            BarnesLayoutDialog,
            OtherVideo,
        )

        gui = self._require_gui()
        project_manager = self._barnes_project_manager()
        if project_manager is None or not self._is_barnes_project():
            self.refresh_barnes_assistant_visibility()
            gui.dialog_manager.show_warning(
                _("Barnes assistant"),
                _("The Barnes assistant is only available in a Barnes-maze project."),
            )
            return
        canvas_manager = getattr(gui, "canvas_manager", None)
        frame = getattr(canvas_manager, "_raw_bg_image", None) or getattr(
            gui, "_original_image", None
        )
        target = self._barnes_target_video(project_manager, gui)
        if frame is None or not target:
            gui.dialog_manager.show_warning(
                _("Barnes assistant"),
                _("Load a video frame (or the camera snapshot) in the Zones tab first."),
            )
            return

        profile = resolve_experiment_profile(project_manager.project_data)
        params, param_warnings = parse_barnes_params(profile.protocol_params)
        for warning in param_warnings:
            self.log.warning("event_dispatcher.barnes_assistant.param_warning", warning=warning)

        zone_data = project_manager.get_zone_data(target, fallback_to_global=False)
        cached = BarnesLayout.from_metadata((zone_data.metadata or {}).get(LAYOUT_METADATA_KEY))
        initial_table = None
        if cached is None and len(zone_data.polygon) >= 4:
            try:
                initial_table = ellipse_from_polygon(
                    [(float(p[0]), float(p[1])) for p in zone_data.polygon]
                )
            except BarnesGeometryError:
                self.log.info("event_dispatcher.barnes_assistant.arena_not_an_ellipse")

        entry = project_manager.find_video_entry(path=target)
        video_inputs, _input_warnings = parse_barnes_video_inputs(
            protocol_inputs_for(protocol_inputs_of_entry(entry), ProtocolId.BARNES)
        )
        trial_type = video_inputs.trial_type.value if video_inputs.trial_type else None

        is_live = project_manager.get_project_type() == "live"
        is_snapshot = Path(target).suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".tif"}
        target_key = os.path.normcase(os.path.abspath(target))
        others: list[OtherVideo] = []
        if not is_live:
            for video in project_manager.get_all_videos() or []:
                path = video.get("path") if isinstance(video, Mapping) else None
                if not path or os.path.normcase(os.path.abspath(str(path))) == target_key:
                    continue
                if not os.path.isfile(str(path)):
                    continue
                others.append(OtherVideo(path=str(path), label=self._barnes_video_label(video)))

        inputs = BarnesAssistantInputs(
            video_path=target,
            frame=frame,
            params=params,
            background_source=target if os.path.isfile(target) else None,
            initial_table=initial_table,
            cached_layout=cached,
            trial_type=trial_type,
            trial_type_editable=entry is not None,
            other_videos=tuple(others),
            can_detect_table=not (is_live or is_snapshot),
        )
        self.log.info(
            "event_dispatcher.barnes_assistant.open",
            video=Path(target).name,
            cached=cached is not None,
            others=len(others),
        )
        if self.event_bus is None:
            return
        BarnesLayoutDialog(
            gui.root,
            self.event_bus,
            inputs,
            detect_table=self._barnes_detect_table,
        )

    def _on_class_roles_changed(self, data: payloads.EventPayload) -> None:
        """Re-resolve the zone tab's view of the weight and say when it applies.

        The roles are read when the detector loads (live) and when the worker
        starts (pre-recorded), so a recording already running keeps the old ones;
        the status bar says so. The zone tab's context re-reads the project's
        effective weight, which recolours the overlays and refreshes the class
        names offered by the analysis-window editor.
        """
        gui = self._require_gui()
        if _payload_get(data, "class_roles") is None:
            message = _("Class roles back to automatic. They apply from the next detection run.")
        else:
            message = _("Class roles saved. They apply from the next detection run.")
        self.log.info(
            "event_dispatcher.class_roles_changed",
            scope=_payload_get(data, "scope"),
            weight=_payload_get(data, "weight_name"),
            source=_payload_get(data, "source"),
        )

        def _apply() -> None:
            gui.status_var.set(message)
            context = getattr(gui, "class_roles_context", None)
            refresh = getattr(context, "refresh", None)
            if callable(refresh):
                refresh()

        self._run_on_ui_thread(_apply)

    def _on_analysis_window_spec_changed(self, data: payloads.EventPayload) -> None:
        """Tell the researcher what saving the analysis window changes — and when.

        Results already on disk keep the window they were computed with: the unified
        report recomputes its summaries, an individual report does not. Saying so
        on the status bar is what stops a researcher from reopening an old report and
        expecting it to have moved. Published on the Tk thread by the panel, but routed through
        ``_run_on_ui_thread`` like every other status write.
        """
        gui = self._require_gui()
        if _payload_get(data, "spec") is None:
            message = _("Analysis window removed: the whole recording will be analysed.")
        else:
            message = _("Analysis window saved.")
        message += " " + _(
            "The next unified report recalculates the summaries; generate the individual "
            "reports again."
        )
        self.log.info(
            "event_dispatcher.analysis_window_spec_changed",
            spec_hash=_payload_get(data, "spec_hash"),
        )
        self._run_on_ui_thread(lambda: gui.status_var.set(message))

    def _on_analysis_window_state_changed(self, data: payloads.EventPayload) -> None:
        """Show where the analysis window is.

        Live: on the trigger banner and the status bar. Pre-recorded: on the
        Video Analysis tab (badge and progress-bar marks).

        Published on the Tk thread (``root.after``), but routed through
        ``_run_on_ui_thread`` like every other widget write.
        """
        gui = self._require_gui()
        state = str(_payload_get(data, "state", "") or "")
        t_s = _payload_get(data, "t_s")
        if isinstance(data, payloads.AnalysisWindowStatePayload) and data.source == "video":
            # A pre-recorded video: the live banner would say "Recording".
            self.log.info(
                "event_dispatcher.video_analysis_window_state_changed",
                video=data.video_index,
                aquarium_id=data.aquarium_id,
                state=state,
                start_t_s=data.start_t_s,
                start_frame=data.start_frame,
                t_s=t_s,
                frame=data.frame,
                reason=data.reason,
            )
            widget = getattr(gui, "analysis_display_widget", None)
            if widget is None:
                return
            video = data
            self._run_on_ui_thread(
                lambda: widget.set_window_state(
                    state,
                    aquarium_id=video.aquarium_id,
                    video_index=video.video_index,
                    t_s=video.t_s,
                    frame=video.frame,
                    reason=video.reason,
                    start_t_s=video.start_t_s,
                    start_frame=video.start_frame,
                )
            )
            return
        on_start_not_met = _payload_get(data, "on_start_not_met")
        self.log.info(
            "event_dispatcher.analysis_window_state_changed",
            state=state,
            t_s=t_s,
            reason=_payload_get(data, "reason"),
        )
        dialog_manager = getattr(gui, "dialog_manager", None)
        if dialog_manager is None:
            return
        aquarium_id = _payload_get(data, "aquarium_id")
        self._run_on_ui_thread(
            lambda: dialog_manager.show_analysis_window_state(
                state, t_s=t_s, on_start_not_met=on_start_not_met, aquarium_id=aquarium_id
            )
        )

    @staticmethod
    def _publish_error(gui: "ApplicationGUI", title: str, message: str) -> None:
        """Publish UI_SHOW_ERROR, falling back to the dialog manager."""
        bus = getattr(gui.controller, "ui_event_bus", None)
        if bus is not None:
            bus.publish(
                Event(
                    type=UIEvents.UI_SHOW_ERROR,
                    data=payloads.MessagePayload(title=title, message=message),
                )
            )
            return
        dialog_manager = getattr(gui, "dialog_manager", None)
        if dialog_manager is not None:
            dialog_manager.show_error(title, message)

    def _on_show_aquarium_assignment_dialog(self, data: payloads.EventPayload) -> None:
        """Handle ZONE_SHOW_AQUARIUM_ASSIGNMENT_DIALOG event.

        Opens the assignment dialog and publishes completion event if confirmed.
        """
        if not self.gui:
            return

        payload = _payload_to_dict(data)

        gui = self._require_gui()

        video_path = payload.get("video_path")
        available_groups = list(payload.get("available_groups") or [])

        self.log.info(
            "aquarium_assignment_dialog.showing",
            video_path=video_path,
            available_groups=available_groups,
        )
        configs, apply_to_all = gui.dialog_manager.show_aquarium_assignment_dialog(
            available_groups=available_groups,
            video_path=video_path,
            multi_aquarium_config=payload.get("multi_aquarium_config"),
            entry_metadata=payload.get("entry_metadata"),
        )

        self.log.info(
            "aquarium_assignment_dialog.result",
            has_configs=bool(configs),
            apply_to_all=apply_to_all,
            video_path=video_path,
        )

        if configs:
            # Convert AquariumConfig objects to dicts for serialization
            configs_as_dicts = []
            for c in configs:
                if hasattr(c, "model_dump"):
                    # Pydantic v2
                    configs_as_dicts.append(c.model_dump())
                elif hasattr(c, "dict"):
                    # Pydantic v1
                    configs_as_dicts.append(c.dict())
                elif isinstance(c, dict):
                    configs_as_dicts.append(c)
                else:
                    # Fallback: convert attributes manually
                    configs_as_dicts.append(
                        {
                            "aquarium_id": getattr(c, "aquarium_id", 0),
                            "group": getattr(c, "group", ""),
                            "subject_id": getattr(c, "subject_id", ""),
                            "day": getattr(c, "day", "1"),
                        }
                    )

            self.log.info(
                "aquarium_assignment_dialog.publishing_completion",
                video_path=video_path,
                configs_count=len(configs_as_dicts),
            )

            self.publish_event(
                UIEvents.ZONE_AQUARIUM_ASSIGNMENT_COMPLETED,
                payloads.ZoneAquariumAssignmentCompletedPayload(
                    configs=configs_as_dicts,
                    apply_to_all=apply_to_all,
                    video_path=video_path or "",
                ),
            )

    # --- High-Level UI Action Handlers ---

    def publish_event(
        self, event_type: UIEvents, data: payloads.EventPayload | dict | None = None
    ) -> bool:
        """Publish an event through the event bus.

        Args:
            event_type: UIEvents enum member identifying the event.
            data: Optional dictionary with event data.

        Returns:
            True if event was successfully published, False otherwise.
        """
        if not self.validate_event_payload(event_type, _payload_to_dict(data or {})):
            return False

        if not self.event_bus:
            return False

        self.event_bus.publish(event_type, data)
        return True

    def validate_event_payload(self, event_type: UIEvents, data: dict) -> bool:
        """Validate the payload for specific events to ensure contract integrity.

        Args:
            event_type: UIEvents enum member identifying the event.
            data: Payload data.

        Returns:
            True if valid, False otherwise.
        """
        if event_type == UIEvents.ZONE_AQUARIUM_ASSIGNMENT_COMPLETED:
            if not isinstance(data.get("configs"), list):
                self.log.error("event_validation.configs_not_list", event=event_type)
                return False
            if "video_path" not in data:
                self.log.error("event_validation.missing_video_path", event=event_type)
                return False
        elif event_type == UIEvents.ZONE_AQUARIUM_SELECTED:
            if not isinstance(data.get("aquarium_id"), int):
                self.log.error("event_validation.aquarium_id_not_int", event=event_type)
                return False
        elif event_type == UIEvents.ZONE_MULTI_AUTO_DETECT_SUCCESS:
            if not isinstance(data.get("polygons"), list):
                self.log.error("event_validation.polygons_not_list", event=event_type)
                return False
        return True

    def handle_analyze_single_video_clicked(self, video_path: Path | str | None = None) -> None:
        """Handle the 'Analyze Single Video' action.

        Opens the SingleVideoConfigDialog to configure analysis parameters,
        then publishes the VIDEO_ANALYZE_SINGLE event with the configuration.
        """
        self.log.info("event_dispatcher.handle_analyze_single_video_clicked.START")

        if not self.gui:
            self.log.error("event_dispatcher.handle_analyze_single_video_clicked.no_gui")
            return

        gui = self._require_gui()

        # Import the dialog
        from zebtrack.ui.dialogs import SingleVideoConfigDialog

        self.log.info("event_dispatcher.handle_analyze_single_video_clicked.dialog_imported")

        # Get settings from controller
        settings = None
        if hasattr(gui, "controller") and gui.controller:
            settings = getattr(gui.controller, "settings", None)
        self.log.info(
            "event_dispatcher.handle_analyze_single_video_clicked.settings_retrieved",
            has_settings=bool(settings),
        )

        # Open configuration dialog
        self.log.info("event_dispatcher.handle_analyze_single_video_clicked.opening_dialog")
        selected_video_path = str(video_path) if video_path is not None else None
        dialog = SingleVideoConfigDialog(
            gui.root,
            settings_obj=settings,
            event_bus=gui.event_bus,
            video_path=selected_video_path,
        )
        self.log.info(
            "event_dispatcher.handle_analyze_single_video_clicked.dialog_closed",
            has_result=bool(dialog.result),
        )

        if not dialog.result:
            self.log.info("event_dispatcher.handle_analyze_single_video_clicked.user_cancelled")
            return  # User cancelled

        # Get configuration from dialog
        config = dialog.result
        video_path = selected_video_path or config.get("video_path")
        config["video_path"] = video_path
        self.log.info(
            "event_dispatcher.handle_analyze_single_video_clicked.config_retrieved",
            video_path=video_path,
            has_config=bool(config),
        )

        if not video_path:
            self.log.warning("event_dispatcher.handle_analyze_single_video_clicked.no_video_path")
            return

        # Publish the event for single video analysis with full configuration
        self.log.info(
            "event_dispatcher.handle_analyze_single_video_clicked.publishing_event",
            event_name=UIEvents.VIDEO_ANALYZE_SINGLE,
            video_path=video_path,
        )
        self.publish_event(
            UIEvents.VIDEO_ANALYZE_SINGLE,
            payloads.VideoAnalyzeSinglePayload(video_path=video_path, config=config),
        )
        self.log.info("event_dispatcher.handle_analyze_single_video_clicked.event_published")
