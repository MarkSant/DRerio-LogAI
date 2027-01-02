"""Analysis, reporting, and configuration widget builders."""

from __future__ import annotations

import math
import os
import tkinter as tk
from collections.abc import Mapping, MutableMapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from tkinter import ttk
from typing import Any

import structlog
import yaml
from pydantic import ValidationError

from zebtrack.analysis.protocols.barnes.contract import parse_barnes_params, window_ceiling_s
from zebtrack.analysis.summary_window import mark_summaries_outdated, restore_summary_marks
from zebtrack.core.exceptions import ProjectError
from zebtrack.core.services import trial_policy
from zebtrack.core.services.experiment_profile import (
    ANIMAL_MODEL_KEY,
    PROTOCOL_KEY,
    PROTOCOL_PARAMS_KEY,
    AnimalModel,
    ProtocolId,
    resolve_experiment_profile,
    set_protocol_param,
)
from zebtrack.core.services.project_settings_snapshot import build_project_settings_snapshot
from zebtrack.core.services.roi_rule_resolver import (
    DEFAULT_BBOX_OVERLAP_BASIS,
    DEFAULT_BUFFER_RADIUS_VALUE,
    DEFAULT_MIN_BBOX_OVERLAP_RATIO,
    DEFAULT_ROI_INCLUSION_RULE,
    resolve_roi_rule,
)
from zebtrack.i18n import _
from zebtrack.settings import Settings
from zebtrack.ui import payloads as payloads
from zebtrack.ui.event_bus_v2 import UIEvents

log = structlog.get_logger()

#: ``settings.behavioral_analysis`` field -> key of the project's
#: ``behavioral_config`` (the names ``project_settings_snapshot``,
#: ``behavioral_policy`` and the wizard use). The Advanced Settings form speaks the
#: settings names; a project stores the project names (#695).
SETTINGS_TO_PROJECT_BEHAVIOURAL_KEYS: tuple[tuple[str, str], ...] = (
    ("default_thigmotaxis_distance_cm", "thigmotaxis_distance_cm"),
    ("default_geotaxis_distance_cm", "geotaxis_distance_cm"),
    ("default_geotaxis_num_zones", "geotaxis_num_zones"),
    ("default_geotaxis_bottom_zones", "geotaxis_bottom_zones"),
    ("aquarium_perspective", "aquarium_perspective"),
    ("geotaxis_mode", "geotaxis_mode"),
    ("max_plausible_speed_cm_s", "max_plausible_speed_cm_s"),
)


def project_behavioral_config(
    validated_behavioural: Any, existing: dict[str, Any] | None
) -> dict[str, Any]:
    """The project's ``behavioral_config`` after an Advanced Settings save.

    The form's values are written under the PROJECT key names, merged over the
    existing block so the keys the form does not edit (``geotaxis_enabled``) are
    kept. Until #695 the settings model was dumped as-is, so the project held
    ``default_thigmotaxis_distance_cm`` that no project reader looks up.
    """
    merged = dict(existing) if isinstance(existing, dict) else {}
    dumped = validated_behavioural.model_dump()
    for settings_key, project_key in SETTINGS_TO_PROJECT_BEHAVIOURAL_KEYS:
        if settings_key in dumped:
            merged[project_key] = dumped[settings_key]
    return merged


#: ``project_data`` key of the analysis window (``analysis_window_panel.PROJECT_KEY``;
#: ``zebtrack.ui.components`` imports this module, so it cannot be imported here).
ANALYSIS_WINDOW_KEY = "analysis_window"

#: ``project_data`` keys a project save from this tab may write; restored when it fails.
_PROJECT_KEYS_WRITTEN = (
    "analysis_interval_frames",
    "display_interval_frames",
    "analysis_offset_frames",
    "video_processing",
    "behavioral_config",
    "analysis_parameters",
    "roi_settings",
    ANALYSIS_WINDOW_KEY,
)

#: Two ceilings closer than this (s) are the same one.
_CEILING_TOL_S = 1e-6


@dataclass(frozen=True, slots=True)
class TrialCeilingPlan:
    """What saving the Barnes trial ceiling will do to the open project.

    Attributes:
        ceiling_s: The ceiling to store.
        changed: The project's effective ceiling changes, so every summary on disk
            was measured with another one. False when only an invalid stored value
            is replaced by the default the metrics already used.
        window: The Barnes window rebuilt with the ceiling, accepted by the
            researcher; ``None`` leaves the stored window alone.
    """

    ceiling_s: float
    changed: bool
    window: dict[str, Any] | None = None


#: ``Settings.video_processing`` fields a project stores for itself; the others (the
#: output FPS, the retry strategy...) belong to the session.
_PROJECT_VIDEO_FIELDS = (
    "processing_interval",
    "display_interval",
    "processing_offset",
    "single_animal_per_aquarium",
    "freezing_velocity_threshold",
    "freezing_min_duration_s",
    "sharp_turn_threshold_deg_s",
)

#: ``Settings`` sections a project stores whole (and every ``roi_*`` field).
_PROJECT_SECTIONS = ("trajectory_smoothing", "behavioral_analysis")


def project_form_settings(
    shared: Settings, project_data: dict[str, Any] | None, baseline: Any = None
) -> Settings:
    """The settings the Advanced Settings form shows, and saves over, for a project.

    What the project stores comes from ``build_project_settings_snapshot``, the same
    object its runs and reports use; what a project has no place for (recorder, output
    FPS, models) is the session's. ``shared`` is never modified.
    """
    snapshot = build_project_settings_snapshot(shared, project_data, baseline=baseline)
    form = shared.model_copy(deep=True)
    for name in _PROJECT_VIDEO_FIELDS:
        form.video_processing.__dict__[name] = getattr(snapshot.video_processing, name)
    for name in type(snapshot).model_fields:
        if name in _PROJECT_SECTIONS or name.startswith("roi_"):
            form.__dict__[name] = getattr(snapshot, name)
    return form


def _changed_values(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """The values of ``after`` that differ from ``before``, nested as they are."""
    changes: dict[str, Any] = {}
    for key, value in after.items():
        old = before.get(key)
        if isinstance(value, dict) and isinstance(old, dict):
            nested = _changed_values(old, value)
            if nested:
                changes[key] = nested
        elif value != old:
            changes[key] = value
    return changes


def session_settings_with(shared: Settings, changes: Mapping[str, Any]) -> Settings:
    """``shared`` with a project save's ``changes``, as a new object.

    A change may be valid only next to the project's other values (an interval below
    the session's own offset): that group is left out, and the project still has it.
    """
    from zebtrack.ui.components.validation_manager import ValidationManager

    roi = {key: value for key, value in changes.items() if key.startswith("roi_")}
    groups = [{key: value} for key, value in changes.items() if key not in roi]
    session = shared
    # The ROI rule and its parameters are validated together: one group.
    for group in [*groups, roi]:
        merged = ValidationManager._deep_merge_dicts(session.model_dump(), group)
        try:
            session = type(shared).model_validate(merged)
        except ValidationError as exc:
            log.warning(
                "analysis_widgets.session_settings.change_not_taken",
                fields=sorted(group),
                error=str(exc),
            )
    return session


def _without_project_values(edited: Mapping[str, Any]) -> dict[str, Any]:
    """The edits of a project save that the project has no place for.

    Everything else stays in the project: handed to the session, it became the value of
    the next project that stores none, although the save says CURRENT PROJECT ONLY.
    """
    changes: dict[str, Any] = {}
    for key, value in edited.items():
        if key in _PROJECT_SECTIONS or key.startswith("roi_"):
            continue
        if key == "video_processing":
            value = {k: v for k, v in value.items() if k not in _PROJECT_VIDEO_FIELDS}
        if value != {}:
            changes[key] = value
    return changes


def _adopt_settings(shared: Settings, source: Settings) -> None:
    """Make ``shared`` hold the values of ``source``, already validated as a whole.

    Assigned one by one, each field is validated against the OLD value of the others:
    picking the buffered ROI rule together with its radius was refused because the
    radius still was 0.
    """
    for name in type(source).model_fields:
        shared.__dict__[name] = getattr(source, name)


def profile_form_values(project_data: Mapping[str, Any] | None) -> dict[str, Any]:
    """The experiment profile the form shows: Barnes with its parameters, else generic.

    Only the Barnes protocol has a field in this form. Every other project (and no
    project) gets the legacy profile, so the form looks as it did before that field
    existed, also right after a Barnes project was shown in it.
    """
    profile = resolve_experiment_profile(project_data=project_data)
    if profile.protocol is not ProtocolId.BARNES:
        return {
            ANIMAL_MODEL_KEY: AnimalModel.ZEBRAFISH.value,
            PROTOCOL_KEY: ProtocolId.GENERIC.value,
        }
    return {
        ANIMAL_MODEL_KEY: profile.animal_model.value,
        PROTOCOL_KEY: profile.protocol.value,
        PROTOCOL_PARAMS_KEY: {profile.protocol.value: dict(profile.protocol_params)},
    }


def trial_ceiling_notice(project_data: Mapping[str, Any] | None) -> str:
    """Why the project's Barnes window and trial ceiling disagree (empty: they do not)."""
    profile = resolve_experiment_profile(project_data=project_data)
    if profile.protocol is not ProtocolId.BARNES or project_data is None:
        return ""
    ceiling = parse_barnes_params(profile.protocol_params)[0].max_trial_s
    window = window_ceiling_s(project_data.get(ANALYSIS_WINDOW_KEY))
    if window is None or math.isclose(window, ceiling, abs_tol=_CEILING_TOL_S):
        return ""
    return _(
        "The analysis window of this project stops at most {window} s after the start, but "
        "the trial ceiling is {ceiling} s: the Barnes metrics use the shorter, {used} s, and "
        "each report says so. To make the window follow the ceiling, use 'Barnes maze preset' "
        "in the Analysis Window panel of the Zones tab (it replaces the window's conditions) "
        "and save it."
    ).format(window=f"{window:g}", ceiling=f"{ceiling:g}", used=f"{min(window, ceiling):g}")


#: ``Settings.video_processing`` fields the per-video metrics are computed with.
_METRIC_VIDEO_FIELDS = frozenset(
    {"freezing_velocity_threshold", "freezing_min_duration_s", "sharp_turn_threshold_deg_s"}
)


def _changes_the_metrics(edited: Mapping[str, Any]) -> bool:
    """Whether an edit changes the metrics of a trajectory already on disk."""
    return any(
        bool(_METRIC_VIDEO_FIELDS & value.keys())
        if name == "video_processing"
        else name in ("trajectory_smoothing", "behavioral_analysis") or name.startswith("roi_")
        for name, value in edited.items()
        if value != {}
    )


class AnalysisWidgetsBuilder:
    """Builder for analysis and processing/report tabs."""

    def __init__(
        self,
        gui,
        common_builder,
        settings_obj: Settings | None,
        dialog_manager=None,
    ) -> None:
        self.gui = gui
        self.common = common_builder
        self._settings = settings_obj
        self._dialog_manager = dialog_manager

    @property
    def dialog_manager(self):
        return self._dialog_manager or self.gui.dialog_manager

    def handle_cancel_requested(self, _data: Any = None) -> Any:
        """Handle "Cancel Analysis" from the Analysis tab.

        In a LIVE session cancelling DISCARDS the recording:
        ``stop_live_session`` deletes the session folder from disk. The button
        label does not say so, hence the confirmation — and only here: the
        pre-recorded flow has nothing to lose (the source video stays put), so
        an extra dialog there would be pure friction.
        """
        if self._is_live_session_active():
            confirmed = self.gui.dialog_manager.ask_yes_no(
                _("Discard the recording?"),
                _(
                    "Cancelling DISCARDS this live session: the video, the "
                    "trajectory and the session folder are deleted, and no "
                    "report is generated.\n\n"
                    "To end the recording now and KEEP the data, use "
                    "'⏹ Finish and Save'.\n\n"
                    "Discard the recording?"
                ),
                icon="warning",
            )
            if not confirmed:
                log.info("analysis_widgets.cancel_live.declined")
                return None

        return self.gui.event_dispatcher.publish_event(
            UIEvents.VIDEO_CANCEL_ANALYSIS,
            payloads.VideoCancelAnalysisPayload(),
        )

    def handle_live_finish_requested(self, _data: Any = None) -> Any:
        """Handle "Finish and Save": stop now, keep the recording."""
        coordinator = getattr(self.gui.controller, "live_camera_session_coordinator", None)
        if coordinator is None:
            log.warning("analysis_widgets.finish_live.no_coordinator")
            return None
        return coordinator.stop_live_session(discard=False)

    def _is_live_session_active(self) -> bool:
        """Delegate to ``AnalysisViewController`` — never re-derive this rule.

        The predicate already combines the StateManager flag with the
        coordinator's own view of the session; a second implementation here
        would be one more place to drift out of sync.
        """
        controller = getattr(self.gui, "analysis_view_controller", None)
        checker = getattr(controller, "_is_live_session_active", None)
        if not callable(checker):
            return False
        try:
            return bool(checker())
        # except Exception justified: this only gates a confirmation dialog;
        # failing closed (no dialog) would silently discard a recording, so we
        # fail OPEN — treat an unreadable state as "live" and ask the user.
        except Exception:
            log.debug("analysis_widgets.live_session_probe.failed", exc_info=True)
            return True

    def create_analysis_tab_widget(self) -> None:
        """Create the analysis tab using the AnalysisDisplayWidget."""
        if not self.gui.notebook:
            return

        from zebtrack.ui.components import AnalysisDisplayWidget

        self.gui.analysis_display_widget = AnalysisDisplayWidget(
            self.gui.notebook,
            event_bus=self.gui.event_bus,
            available_track_options=list(self.gui._available_track_options),
        )

        self.gui.analysis_tab_frame = self.gui.analysis_display_widget

        self.gui.notebook.add(self.gui.analysis_display_widget, text=_("Video Analysis"))

        # Audit Erro 2 round 6 (2026-05-25): drain any payloads that fired
        # BEFORE this widget existed (e.g. live session metadata/stats
        # published at session start while the tab was still being built).
        # Without this drain, the labels stuck on "--" forever.
        event_dispatcher = getattr(self.gui, "event_dispatcher", None)
        if event_dispatcher is not None and hasattr(event_dispatcher, "drain_pending_to_widget"):
            try:
                event_dispatcher.drain_pending_to_widget()
            # except Exception justified: drain is best-effort.
            except Exception:
                import structlog

                structlog.get_logger().debug(
                    "analysis_widgets.drain_pending_failed",
                    exc_info=True,
                )

        if self.gui.event_bus_v2:
            # The tab is rebuilt with each project; its local handlers piled up.
            self._drop_handlers(
                self.gui.event_bus_v2,
                (
                    (UIEvents.ANALYSIS_TRACK_SELECTED, "analysis.track_selected"),
                    (UIEvents.ANALYSIS_CANCEL_REQUESTED, "analysis.cancel_requested"),
                    (UIEvents.LIVE_SESSION_FINISH_REQUESTED, "analysis.finish_requested"),
                    (UIEvents.PROJECT_VIDEO_SELECTED, "analysis.video_selected_metadata"),
                ),
            )

            def track_handler(data):
                return self.gui.canvas_manager._render_last_analysis_frame()

            cancel_handler = self.handle_cancel_requested
            finish_handler = self.handle_live_finish_requested

            def video_selected_handler(data) -> None:
                """Refresh analysis-tab metadata (group/day/subject/profile)
                when the user selects a different video in the project tree.

                Without this, switching videos in the tree leaves the analysis
                tab showing metadata from the last *processed* video instead
                of the currently selected one (audit Erro 7b — 2026-05-25).
                """
                video_path = getattr(data, "video_path", None)
                if not video_path:
                    return
                pm = self.gui.controller.project_manager
                entry = (
                    getattr(data, "video_entry", None) or pm.find_video_entry(path=video_path) or {}
                )
                metadata: dict[str, Any] = dict(entry.get("metadata") or {})
                # Promote top-level fields onto the metadata dict so
                # ValidationManager.resolve_* helpers find them.
                for key in ("group", "group_display_name", "day", "subject"):
                    value = entry.get(key)
                    if value not in (None, "") and key not in metadata:
                        metadata[key] = value
                # Only a project with trials shows one; a video it does not know has
                # none (the default trial 1 would be a trial nobody declared).
                trial_policy.set_trial(
                    {"metadata": metadata},
                    trial_policy.resolve_entry_trial(entry, pm.project_data) if entry else None,
                )

                controller = getattr(self.gui, "analysis_view_controller", None)
                if controller is None:
                    return
                # Update metadata strings (group/day/subject).
                controller.update_analysis_metadata(metadata=metadata)
                # Profile follows the project-level setting; reapply so a
                # previous video's profile label doesn't linger.
                project_data = pm.project_data or {}
                profile_name = (
                    metadata.get("profile")
                    or project_data.get("analysis_profile")
                    or project_data.get("active_profile")
                    or "default"
                )
                try:
                    controller.update_analysis_profile(str(profile_name))
                except (AttributeError, tk.TclError):
                    log.debug(
                        "analysis_widgets.video_selected.profile_update_suppressed",
                        exc_info=True,
                    )

            self.gui.event_bus_v2.subscribe(UIEvents.ANALYSIS_TRACK_SELECTED, track_handler)
            self.gui.event_bus_v2.subscribe(UIEvents.ANALYSIS_CANCEL_REQUESTED, cancel_handler)
            self.gui.event_bus_v2.subscribe(UIEvents.LIVE_SESSION_FINISH_REQUESTED, finish_handler)
            self.gui.event_bus_v2.subscribe(UIEvents.PROJECT_VIDEO_SELECTED, video_selected_handler)

            self.gui._event_bus_handlers["analysis.track_selected"] = track_handler
            self.gui._event_bus_handlers["analysis.cancel_requested"] = cancel_handler
            self.gui._event_bus_handlers["analysis.finish_requested"] = finish_handler
            self.gui._event_bus_handlers["analysis.video_selected_metadata"] = (
                video_selected_handler
            )

    def create_processing_reports_tab(self) -> None:
        """Create the unified Processing and Reports tab."""
        if not self.gui.notebook:
            return

        if (
            self.gui.processing_reports_tab_frame
            and self.gui.processing_reports_tab_frame.winfo_exists()
        ):
            try:
                self.gui.processing_reports_tab_frame.destroy()
            except tk.TclError:
                log.debug("widget_factory.reports_tab_destroy.suppressed", exc_info=True)

        self.gui.processing_reports_tab_frame = ttk.Frame(self.gui.notebook, padding="10")
        self.gui.notebook.add(
            self.gui.processing_reports_tab_frame, text=_("Processing and Reports")
        )

        from zebtrack.ui.components.processing_reports import ProcessingReportsWidget

        self.gui.processing_reports_widget = ProcessingReportsWidget(
            self.gui.processing_reports_tab_frame,
            event_bus=self.gui.event_bus,
            on_generate_trajectories=self.gui.video_selector_manager.trigger_batch_trajectory_processing,
            on_export_summaries=self.gui.video_selector_manager.trigger_parquet_summaries,
            on_generate_partial_report=self.gui.reports_tree_manager.on_processing_reports_generate_partial,
            on_generate_unified_report=self.gui.reports_tree_manager.generate_unified_report,
        )
        self.gui.processing_reports_widget.pack(fill="both", expand=True)

        if self.gui.processing_reports_widget.tree:
            # Abrir relatórios/pastas apenas com duplo-clique — clique simples
            # deve só selecionar o item (Erro 7a do audit de 2026-05-25).
            self.gui.processing_reports_widget.tree.bind(
                "<Double-Button-1>",
                self.gui.reports_tree_manager.on_processing_reports_item_double_click,
                add="+",
            )

        self.gui.reports_tree_manager.refresh_processing_reports_tab()

    # ------------------------------------------------------------------
    # Config editor helpers
    # ------------------------------------------------------------------

    def create_configuration_tab_widget(self) -> None:
        """Create the configuration tab using ConfigEditorWidget."""
        if not self.gui.notebook:
            return

        from zebtrack.ui.components import ConfigEditorWidget

        self.gui.config_editor_widget = ConfigEditorWidget(
            self.gui.notebook,
            event_bus=self.gui.event_bus,
        )

        self.gui.notebook.add(self.gui.config_editor_widget, text=_("Advanced Settings"))

        if self.gui.event_bus:

            def save_handler(data: payloads.ConfigSaveRequestedPayload) -> None:
                values = dict(data.values or {})
                return self.on_save_global_config_from_widget(values)

            def reset_handler(_: payloads.EmptyPayload) -> None:
                return self.on_reset_global_config_form_widget()

            def validation_error_handler(
                data: payloads.ConfigValidationErrorPayload,
            ) -> None:
                """Mostra a falha de conversão que o widget não consegue mostrar sozinho.

                ``ConfigEditorWidget._on_save_clicked`` publica este evento quando
                um campo não converte (vazio ou com texto). Sem assinante, o bus
                descartava em silêncio e o botão "Salvar Configurações" ficava
                literalmente inerte — o usuário concluía que tinha salvo.
                """
                self.dialog_manager.show_error(
                    _("Validation Error"),
                    _(
                        "A field could not be read as a number: {error}\n\n"
                        "Check that every field is filled in correctly."
                    ).format(error=data.error),
                )

            self._drop_previous_config_handlers()
            self.gui.event_bus.subscribe(UIEvents.CONFIG_SAVE_REQUESTED, save_handler)
            self.gui.event_bus.subscribe(UIEvents.CONFIG_RESET_REQUESTED, reset_handler)
            self.gui.event_bus.subscribe(UIEvents.CONFIG_VALIDATION_ERROR, validation_error_handler)
            # CONFIG_ROI_RULE_CHANGED had a subscriber here that toggled
            # ``gui.radius_frame`` / ``gui.overlap_frame`` — attributes never
            # assigned on ``gui`` (they lived on ZoneControlsWidget), so the
            # handler was a silent no-op. The ROI rule now has exactly one
            # editor (the Advanced Settings tab), which owns its own parameter
            # visibility via ``ConfigEditorWidget._on_roi_rule_changed``.

            def calibration_handler(_: payloads.EmptyPayload) -> None:
                self.gui._open_global_model_configuration_window()

            self.gui.event_bus.subscribe(
                UIEvents.CONFIG_OPEN_CALIBRATION_DIALOG, calibration_handler
            )

            self.gui._event_bus_handlers["config.save_requested"] = save_handler
            self.gui._event_bus_handlers["config.reset_requested"] = reset_handler
            self.gui._event_bus_handlers["config.open_calibration_dialog"] = calibration_handler
            self.gui._event_bus_handlers["config.validation_error"] = validation_error_handler

        self.reload_config_editor_values_widget()

    def _drop_previous_config_handlers(self) -> None:
        """Unsubscribe the handlers of the tab this one replaces.

        The notebook is rebuilt each time a project opens, and the bus keeps the old
        closures: after the second project, one click on Save saved (and showed every
        dialog, the trial-ceiling offer included) twice.
        """
        self._drop_handlers(
            self.gui.event_bus,
            (
                (UIEvents.CONFIG_SAVE_REQUESTED, "config.save_requested"),
                (UIEvents.CONFIG_RESET_REQUESTED, "config.reset_requested"),
                (UIEvents.CONFIG_OPEN_CALIBRATION_DIALOG, "config.open_calibration_dialog"),
                (UIEvents.CONFIG_VALIDATION_ERROR, "config.validation_error"),
            ),
        )

    def _drop_handlers(self, bus: Any, registered: tuple[tuple[UIEvents, str], ...]) -> None:
        """Unsubscribe from ``bus`` the handlers an earlier build of a tab registered."""
        for event, name in registered:
            handler = self.gui._event_bus_handlers.pop(name, None)
            if handler is not None:
                bus.unsubscribe(event, handler)

    def _form_settings(self, shared: Settings) -> Settings:
        """What the form shows and a save starts from: the open project's settings.

        Without a project it is the session's own object. With one, the values the
        project stores (or, where it stores none, the clean settings its runs start
        from: an ad-hoc run may have written its own into ``shared``).
        """
        project_manager = self.gui.controller.project_manager
        if not project_manager.project_path:
            return shared
        return project_form_settings(shared, project_manager.project_data, self._baseline())

    def _baseline(self) -> Settings | None:
        """The clean settings a project's runs and reports start from, if there are any."""
        coordinator = getattr(self.gui.controller, "processing_coordinator", None)
        baseline = getattr(coordinator, "settings_baseline", None)
        return baseline if isinstance(baseline, Settings) else None

    def _update_baseline(self, changes: Mapping[str, Any]) -> None:
        """Give the baseline what the researcher saved, and nothing of an ad-hoc run.

        In place: the coordinators and the live camera service hold this same object.
        """
        baseline = self._baseline()
        if baseline is not None:
            _adopt_settings(baseline, session_settings_with(baseline, changes))

    def reload_config_editor_values_widget(self) -> None:
        """Load current settings into ConfigEditorWidget."""
        if self._settings is None:
            self.dialog_manager.show_error(_("Error"), _("Settings unavailable. Could not load."))
            return

        current = self._form_settings(self._settings)

        project_data = self.gui.controller.project_manager.project_data
        processing_interval = self.gui._extract_setting(
            current, ("video_processing", "processing_interval"), 10
        )
        display_interval = self.gui._extract_setting(
            current, ("video_processing", "display_interval"), 10
        )

        values = {
            "video_processing": {
                "fps": self.gui._extract_setting(current, ("video_processing", "fps"), 30),
                "processing_interval": processing_interval,
                "display_interval": display_interval,
                "processing_offset": self.gui._extract_setting(
                    current, ("video_processing", "processing_offset"), 0
                ),
            },
            "trajectory_smoothing": {
                "window_length": self.gui._extract_setting(
                    current, ("trajectory_smoothing", "window_length"), 7
                ),
                "polyorder": self.gui._extract_setting(
                    current, ("trajectory_smoothing", "polyorder"), 3
                ),
            },
            "recorder": {
                "flush_interval_seconds": self.gui._extract_setting(
                    current, ("recorder", "flush_interval_seconds"), 5.0
                ),
                "flush_row_threshold": self.gui._extract_setting(
                    current, ("recorder", "flush_row_threshold"), 500
                ),
                # Left out, the box showed "off" and any save turned the masks off.
                "persist_masks": self.gui._extract_setting(
                    current, ("recorder", "persist_masks"), False
                ),
            },
            # Read-only summary of the model and the tracker.
            "yolo_model": {
                "confidence_threshold": current.yolo_model.confidence_threshold,
                "nms_threshold": current.yolo_model.nms_threshold,
            },
            "bytetrack": {
                "track_threshold": current.bytetrack.track_threshold,
                "match_threshold": current.bytetrack.match_threshold,
            },
            "tracking": {"use_bytetrack": current.tracking.use_bytetrack},
            # Fallbacks da fonte canônica: literais divergentes aqui faziam o
            # formulário exibir uma configuração que a análise nunca usaria.
            "roi_inclusion_rule": self.gui._extract_setting(
                current, ("roi_inclusion_rule",), DEFAULT_ROI_INCLUSION_RULE
            ),
            "roi_buffer_radius_value": self.gui._extract_setting(
                current, ("roi_buffer_radius_value",), DEFAULT_BUFFER_RADIUS_VALUE
            ),
            "roi_min_bbox_overlap_ratio": self.gui._extract_setting(
                current, ("roi_min_bbox_overlap_ratio",), DEFAULT_MIN_BBOX_OVERLAP_RATIO
            ),
            "roi_bbox_overlap_basis": self.gui._extract_setting(
                current, ("roi_bbox_overlap_basis",), DEFAULT_BBOX_OVERLAP_BASIS
            ),
        }

        behavioral_values = {}

        if self.gui.controller.project_manager.project_path:
            project_data = self.gui.controller.project_manager.project_data
            if project_data and "behavioral_config" in project_data:
                bc = project_data["behavioral_config"] or {}
                behavioral_values = {
                    settings_key: bc.get(project_key)
                    for settings_key, project_key in SETTINGS_TO_PROJECT_BEHAVIOURAL_KEYS
                }
                behavioral_values = {k: v for k, v in behavioral_values.items() if v is not None}

        if hasattr(current, "behavioral_analysis"):
            ba = current.behavioral_analysis
            defaults = {
                "default_thigmotaxis_distance_cm": ba.default_thigmotaxis_distance_cm,
                "default_geotaxis_distance_cm": ba.default_geotaxis_distance_cm,
                "default_geotaxis_num_zones": ba.default_geotaxis_num_zones,
                "default_geotaxis_bottom_zones": ba.default_geotaxis_bottom_zones,
                "aquarium_perspective": ba.aquarium_perspective,
                "geotaxis_mode": ba.geotaxis_mode,
                "max_plausible_speed_cm_s": ba.max_plausible_speed_cm_s,
            }
            for k, v in defaults.items():
                if k not in behavioral_values:
                    behavioral_values[k] = v

        values["behavioral_analysis"] = behavioral_values

        from zebtrack.ui.components.config_editor import (
            PROFILE_VALUES_KEY,
            TRIAL_CEILING_NOTICE_KEY,
        )

        open_project = project_data if self.gui.controller.project_manager.project_path else None
        values[PROFILE_VALUES_KEY] = profile_form_values(open_project)
        notice = trial_ceiling_notice(open_project)
        if notice:
            values[TRIAL_CEILING_NOTICE_KEY] = notice

        if self.gui.config_editor_widget:
            show_detection_summary = not bool(self.gui.controller.project_manager.project_path)
            self.gui.config_editor_widget.set_detection_summary_visible(show_detection_summary)
            self.gui.config_editor_widget.set_values(values)

    def on_reset_global_config_form_widget(self) -> None:
        """Reset ConfigEditorWidget form fields to reflect current settings object."""
        self.reload_config_editor_values_widget()
        self.dialog_manager.show_info(
            _("Form reloaded"),
            _("Values restored to reflect the current settings."),
        )

    def on_save_global_config_from_widget(self, values: dict) -> None:
        """Validate and save config from ConfigEditorWidget values."""
        from zebtrack.ui.components.config_editor import TRIAL_CEILING_VALUE_KEY

        # The Barnes trial ceiling belongs to the project: it is not a Settings field
        # and never reaches config.local.yaml.
        values = dict(values)
        trial_ceiling = values.pop(TRIAL_CEILING_VALUE_KEY, None)
        try:
            self._validate_config_values(values)
        except ValueError as exc:
            self.dialog_manager.show_error(_("Validation Error"), str(exc))
            return

        update_payload: dict[str, Any] = values

        if self._settings is None:
            self.dialog_manager.show_error(_("Error"), _("Settings unavailable. Could not save."))
            return

        from zebtrack.ui.components.validation_manager import ValidationManager

        merged = ValidationManager._deep_merge_dicts(
            self._form_settings(self._settings).model_dump(), update_payload
        )

        try:
            validated = Settings.model_validate(merged)
        except ValidationError as exc:
            self.dialog_manager.show_error(_("Validation Error"), str(exc))
            return

        if self.gui.controller.project_manager.project_path:
            self._update_current_project_settings(validated, trial_ceiling)
        else:
            self._update_global_settings_file(update_payload, validated)
        self._refresh_zone_tab_roi_rule()

    def _refresh_zone_tab_roi_rule(self) -> None:
        """Show the just-saved ROI rule in the Zones tab panel (A2-13).

        The panel is seeded only when the Zones tab is built (project open), so a
        rule saved here kept showing the old one there until the tab was rebuilt.
        Same resolver, same precedence (project > settings > default).
        """
        zone_controls = getattr(self.gui, "zone_controls", None)
        if zone_controls is None or not hasattr(zone_controls, "set_roi_rule_config"):
            return
        project_data = getattr(self.gui.controller.project_manager, "project_data", None)
        zone_controls.set_roi_rule_config(resolve_roi_rule(project_data, self._settings))

    def _validate_config_values(self, values: dict) -> None:
        """Validate configuration values."""
        fps = values["video_processing"]["fps"]
        processing_interval = values["video_processing"]["processing_interval"]
        processing_offset = values["video_processing"]["processing_offset"]
        flush_interval = values["recorder"]["flush_interval_seconds"]
        flush_rows = values["recorder"]["flush_row_threshold"]
        window_length = values["trajectory_smoothing"]["window_length"]
        polyorder = values["trajectory_smoothing"]["polyorder"]

        if fps <= 0:
            raise ValueError(_("FPS must be greater than 0."))
        if processing_interval <= 0:
            raise ValueError(_("The processing interval must be greater than 0."))
        if processing_offset < 0:
            raise ValueError(_("The offset must be greater than or equal to 0."))
        if flush_interval < 0:
            raise ValueError(_("The flush interval must be >= 0."))
        if flush_rows < 1:
            raise ValueError(_("The flush row threshold must be >= 1."))
        if window_length < 3 or window_length % 2 == 0:
            raise ValueError(_("Window length must be odd and at least 3."))
        if polyorder < 1:
            raise ValueError(_("Polyorder must be at least 1."))

    def _plan_trial_ceiling(
        self, project_data: Mapping[str, Any], ceiling: float | None
    ) -> TrialCeilingPlan | None:
        """What to do with the form's trial ceiling; asks before touching the window.

        ``None`` when there is nothing to store: no Barnes project, or the field still
        shows what the project already gives (an untouched field adds no key). A changed
        ceiling offers to rebuild the analysis window only while it is a Barnes preset
        exactly as applied with another ceiling; an edited window is the researcher's.
        """
        from zebtrack.ui.components.behavioral_config_widget import MAX_TRIAL_KEY

        profile = resolve_experiment_profile(project_data=project_data)
        if ceiling is None or profile.protocol is not ProtocolId.BARNES:
            return None
        stored = parse_barnes_params(profile.protocol_params)[0].max_trial_s
        if math.isclose(ceiling, stored, abs_tol=_CEILING_TOL_S):
            raw = profile.protocol_params.get(MAX_TRIAL_KEY, stored)
            return None if raw == stored else TrialCeilingPlan(ceiling, changed=False)

        # The spec pulls in the metrics: only this path pays for it.
        from zebtrack.analysis.protocols.barnes.spec import barnes_window_with_ceiling

        current = project_data.get(ANALYSIS_WINDOW_KEY)
        window_s = window_ceiling_s(current)
        if window_s is None or math.isclose(window_s, ceiling, abs_tol=_CEILING_TOL_S):
            return TrialCeilingPlan(ceiling, changed=True)
        rebuilt = barnes_window_with_ceiling(current, ceiling)
        if rebuilt is None:
            return TrialCeilingPlan(ceiling, changed=True)
        question = _(
            "The trial ceiling changes to {ceiling} s, but the Barnes analysis window of this "
            "project stops at most {window} s after the start.\n\n"
            "Rebuild the window with {ceiling} s? Its other conditions stay the same and no "
            "video is tracked again.\n\n"
            "If you answer No, the window is kept and the Barnes metrics use the shorter of "
            "the two, {used} s."
        ).format(ceiling=f"{ceiling:g}", window=f"{window_s:g}", used=f"{min(window_s, ceiling):g}")
        panel = getattr(self.gui, "analysis_window_panel", None)
        if panel is not None and panel.has_unsaved_edits():
            question += "\n\n" + _(
                "The Analysis Window panel has conditions you did not save: Yes discards them."
            )
        accepted = self.dialog_manager.ask_yes_no(_("Barnes Analysis Window"), question)
        log.info(
            "analysis_widgets.trial_ceiling.window_offer",
            window_s=window_s,
            ceiling_s=ceiling,
            accepted=bool(accepted),
        )
        return TrialCeilingPlan(ceiling, changed=True, window=rebuilt if accepted else None)

    @staticmethod
    def _trial_ceiling_result_text(
        project_data: Mapping[str, Any], plan: TrialCeilingPlan | None
    ) -> str:
        """What the saved trial ceiling means for the reports (empty: nothing changed)."""
        if plan is None or not plan.changed:
            return ""
        ceiling = f"{plan.ceiling_s:g}"
        if plan.window is not None:
            return _(
                "The Barnes analysis window now stops at most {ceiling} s after the start."
            ).format(ceiling=ceiling)
        return trial_ceiling_notice(project_data) or _(
            "The Barnes trial ceiling is now {ceiling} s."
        ).format(ceiling=ceiling)

    def _update_current_project_settings(
        self, validated: Settings, trial_ceiling: float | None = None
    ) -> None:
        """Update settings for the currently active project.

        ``trial_ceiling`` is the Barnes trial ceiling of the form (``None``: no Barnes
        project). A failed save puts ``project_data`` back as it was and says so.
        """
        shared = self._settings
        if shared is None:
            return
        project_data = self.gui.controller.project_manager.project_data
        # Compared before the project is written: what the researcher edited.
        edited = _changed_values(self._form_settings(shared).model_dump(), validated.model_dump())
        metrics_changed = _changes_the_metrics(edited)
        session_edits = _without_project_values(edited)
        ceiling_plan = self._plan_trial_ceiling(project_data, trial_ceiling)
        before = {k: deepcopy(project_data[k]) for k in _PROJECT_KEYS_WRITTEN if k in project_data}
        marks: list[tuple[MutableMapping[str, Any], dict[str, Any]]] = []
        saved = False
        try:
            project_behavioural = validated.behavioral_analysis
            project_data["analysis_interval_frames"] = (
                validated.video_processing.processing_interval
            )
            project_data["display_interval_frames"] = validated.video_processing.display_interval
            # The runs of a project read its offset here; the block below is not read.
            if "processing_offset" in edited.get("video_processing", {}):
                project_data["analysis_offset_frames"] = (
                    validated.video_processing.processing_offset
                )
            project_data["video_processing"] = validated.video_processing.model_dump()

            project_data["behavioral_config"] = project_behavioral_config(
                project_behavioural, project_data.get("behavioral_config")
            )

            # PER-PROJECT analysis thresholds.
            #
            # This is the only door that writes ``analysis_parameters``: the
            # other writer was unreachable by construction. Without it the five
            # numbers lived only in the session settings, which any ad-hoc
            # single-video run overwrites — and the project inherited them in
            # silence, changing reported freezing time and smoothing.
            #
            # The key names are the ones the readers already use
            # (``AnalysisService.collect_analysis_parameters`` and the project
            # settings snapshot), NOT the ``Settings`` field names.
            if not isinstance(project_data.get("analysis_parameters"), dict):
                project_data["analysis_parameters"] = {}
            video_processing = validated.video_processing
            project_data["analysis_parameters"].update(
                {
                    "freezing_vel_threshold": video_processing.freezing_velocity_threshold,
                    "freezing_min_duration": video_processing.freezing_min_duration_s,
                    "sharp_turn_threshold": video_processing.sharp_turn_threshold_deg_s,
                    "smoothing_window_length": validated.trajectory_smoothing.window_length,
                    "smoothing_polyorder": validated.trajectory_smoothing.polyorder,
                }
            )

            if "roi_settings" not in project_data:
                project_data["roi_settings"] = {}
            project_data["roi_settings"]["roi_inclusion_rule"] = validated.roi_inclusion_rule
            project_data["roi_settings"]["roi_buffer_radius_value"] = (
                validated.roi_buffer_radius_value
            )
            project_data["roi_settings"]["roi_min_bbox_overlap_ratio"] = (
                validated.roi_min_bbox_overlap_ratio
            )
            project_data["roi_settings"]["roi_bbox_overlap_basis"] = (
                validated.roi_bbox_overlap_basis
            )

            if ceiling_plan is not None:
                from zebtrack.ui.components.behavioral_config_widget import MAX_TRIAL_KEY

                set_protocol_param(
                    project_data, ProtocolId.BARNES, MAX_TRIAL_KEY, ceiling_plan.ceiling_s
                )
                if ceiling_plan.window is not None:
                    project_data[ANALYSIS_WINDOW_KEY] = ceiling_plan.window

            ceiling_changed = ceiling_plan is not None and ceiling_plan.changed
            if metrics_changed or ceiling_changed:
                # Aquariums have no Barnes metrics: a new ceiling changes nothing there.
                marks = mark_summaries_outdated(project_data, aquariums=metrics_changed)

            self.gui.controller.project_manager.save_project()
            saved = True
            _adopt_settings(shared, session_settings_with(shared, session_edits))
            self._update_baseline(session_edits)

            if ceiling_plan is not None and ceiling_plan.window is not None:
                panel = getattr(self.gui, "analysis_window_panel", None)
                if panel is not None:
                    panel.adopt_stored_window()

            message = _(
                "The changes were saved to the CURRENT PROJECT ONLY.\n"
                "The global file (config.local.yaml) was NOT modified."
            )
            parts = [message, self._trial_ceiling_result_text(project_data, ceiling_plan)]
            if metrics_changed or ceiling_changed:
                parts.append(
                    _(
                        "Reports already on disk keep the old values. The next unified report "
                        "recomputes the summaries by itself; export the summaries or generate "
                        "the individual reports again to update those files. No video is "
                        "tracked again."
                    )
                )
            self.dialog_manager.show_info(
                _("Project Settings Updated"), "\n\n".join(part for part in parts if part)
            )

            self.reload_config_editor_values_widget()

        # ``save_project`` wraps every disk or serialization failure in a ProjectError.
        except (OSError, ValueError, AttributeError, ProjectError) as e:
            if not saved:
                restore_summary_marks(marks)
                for key in _PROJECT_KEYS_WRITTEN:
                    project_data.pop(key, None)
                project_data.update(before)
            log.error(
                "analysis_widgets.project_settings.save_failed",
                error=str(e),
                rolled_back=not saved,
                exc_info=True,
            )
            self.dialog_manager.show_error(
                _("Error Saving to Project"),
                _("Failed to update the project settings: {error}").format(error=e),
            )

    def _update_global_settings_file(self, update_payload: dict, validated: Settings) -> None:
        """Update global settings file (config.local.yaml)."""
        from zebtrack.ui.components.validation_manager import ValidationManager

        override_path = Path("config.local.yaml")
        # Written beside it and swapped in: a write that stops half way must not leave
        # a cut file, which the next start would refuse or read as defaults.
        partial_path = Path("config.local.yaml.tmp")
        try:
            if override_path.exists():
                with open(override_path, encoding="utf-8") as handle:
                    override_content = yaml.safe_load(handle) or {}
            else:
                override_content = {}
            if not isinstance(override_content, dict):
                raise yaml.YAMLError(_("the file does not hold 'name: value' settings"))

            merged_override = ValidationManager._deep_merge_dicts(override_content, update_payload)
            with open(partial_path, "w", encoding="utf-8") as handle:
                yaml.safe_dump(
                    merged_override,
                    handle,
                    sort_keys=False,
                    allow_unicode=True,
                )
            os.replace(partial_path, override_path)
        except (OSError, yaml.YAMLError) as exc:
            partial_path.unlink(missing_ok=True)
            log.error("analysis_widgets.global_settings.save_failed", error=str(exc))
            self.dialog_manager.show_error(
                _("Error"),
                _("Could not save config.local.yaml: {error}").format(error=exc),
            )
            return

        if self._settings is not None:
            _adopt_settings(self._settings, validated)
        self._update_baseline(update_payload)

        # No "and it also updated the project" branch: this method ONLY runs
        # when NO project is open (it is the ``else`` of
        # ``on_save_global_config_from_widget``). The ``_sync_global_to_project``
        # that used to live here sat behind an ``if project_path`` INSIDE that
        # ``else`` — unreachable by construction, and it was the only writer of
        # ``analysis_parameters``. ``_update_current_project_settings`` is what
        # writes to the project now.
        self.reload_config_editor_values_widget()

        self.dialog_manager.show_info(
            _("Settings Saved"), _("Changes recorded in config.local.yaml.")
        )
