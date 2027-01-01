"""Analysis, reporting, and configuration widget builders."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any

import structlog
import yaml
from pydantic import ValidationError

from zebtrack.core.services import trial_policy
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

    def reload_config_editor_values_widget(self) -> None:
        """Load current settings into ConfigEditorWidget."""
        if self._settings is None:
            self.dialog_manager.show_error(_("Error"), _("Settings unavailable. Could not load."))
            return

        current = self._settings

        project_data = self.gui.controller.project_manager.project_data
        processing_interval = self.gui._extract_setting(
            current, ("video_processing", "processing_interval"), 10
        )
        display_interval = self.gui._extract_setting(
            current, ("video_processing", "display_interval"), 10
        )

        if self.gui.controller.project_manager.project_path and project_data:
            processing_interval = project_data.get("analysis_interval_frames", processing_interval)
            display_interval = project_data.get("display_interval_frames", display_interval)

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
            },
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

        merged = ValidationManager._deep_merge_dicts(self._settings.model_dump(), update_payload)

        try:
            validated = Settings.model_validate(merged)
        except ValidationError as exc:
            self.dialog_manager.show_error(_("Validation Error"), str(exc))
            return

        if self.gui.controller.project_manager.project_path:
            self._update_current_project_settings(validated)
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

    def _update_current_project_settings(self, validated: Settings) -> None:
        """Update settings for the currently active project."""
        shared = self._settings
        if shared is None:
            return
        try:
            project_behavioural = validated.behavioral_analysis
            for field_name in validated.model_fields:
                value = getattr(validated, field_name)
                if field_name == "behavioral_analysis":
                    # The speed ceiling is the PROJECT's (#695): it is stored in
                    # behavioral_config below and must not leak into the shared
                    # Settings, which ad-hoc runs fall back to.
                    value = value.model_copy(
                        update={
                            "max_plausible_speed_cm_s": (
                                shared.behavioral_analysis.max_plausible_speed_cm_s
                            )
                        }
                    )
                setattr(shared, field_name, value)

            project_data = self.gui.controller.project_manager.project_data

            project_data["analysis_interval_frames"] = (
                validated.video_processing.processing_interval
            )
            project_data["display_interval_frames"] = validated.video_processing.display_interval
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

            self.gui.controller.project_manager.save_project()

            self.dialog_manager.show_info(
                _("Project Settings Updated"),
                _(
                    "The changes were saved to the CURRENT PROJECT ONLY.\n"
                    "The global file (config.local.yaml) was NOT modified."
                ),
            )

            self.reload_config_editor_values_widget()

        except (OSError, ValueError, AttributeError) as e:
            self.dialog_manager.show_error(
                _("Error Saving to Project"),
                _("Failed to update the project settings: {error}").format(error=e),
            )

    def _update_global_settings_file(self, update_payload: dict, validated: Settings) -> None:
        from zebtrack.ui.components.validation_manager import ValidationManager

        """Update global settings file (config.local.yaml)."""
        override_path = Path("config.local.yaml")
        try:
            if override_path.exists():
                with open(override_path, encoding="utf-8") as handle:
                    override_content = yaml.safe_load(handle) or {}
            else:
                override_content = {}

            merged_override = ValidationManager._deep_merge_dicts(override_content, update_payload)
            with open(override_path, "w", encoding="utf-8") as handle:
                yaml.safe_dump(
                    merged_override,
                    handle,
                    sort_keys=False,
                    allow_unicode=True,
                )
        except (OSError, yaml.YAMLError) as exc:
            self.dialog_manager.show_error(
                _("Error"),
                _("Could not save config.local.yaml: {error}").format(error=exc),
            )
            return

        for field_name in validated.model_fields:
            setattr(
                self._settings,
                field_name,
                getattr(validated, field_name),
            )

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
