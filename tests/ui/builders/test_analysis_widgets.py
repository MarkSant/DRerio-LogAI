"""Tests for the Analysis-tab event handlers in ``ui/builders/analysis_widgets.py``.

The cancel handler is shared by the pre-recorded and the live flows, but its
consequences are not: in a live session it DELETES the recording. These tests
pin that asymmetry.
"""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import MagicMock

import pytest
import yaml
from tests.helpers.prerecorded_pipeline import load_pristine_settings

from zebtrack.analysis.summary_window import summary_window_outdated
from zebtrack.core.conditions import WindowSpec
from zebtrack.core.conditions.presets import barnes_maze_preset_v2
from zebtrack.core.exceptions import ProjectInvalidError
from zebtrack.core.services.experiment_profile import ProtocolId, resolve_experiment_profile
from zebtrack.ui.builders.analysis_widgets import AnalysisWidgetsBuilder
from zebtrack.ui.components.config_editor import (
    PROFILE_VALUES_KEY,
    TRIAL_CEILING_NOTICE_KEY,
    TRIAL_CEILING_VALUE_KEY,
)
from zebtrack.ui.event_bus_v2 import UIEvents


def _stored(spec: WindowSpec) -> dict[str, Any]:
    return spec.model_dump(mode="json", by_alias=True)


@pytest.fixture
def gui() -> MagicMock:
    gui = MagicMock()
    gui.dialog_manager.ask_yes_no.return_value = True
    return gui


@pytest.fixture
def builder(gui: MagicMock) -> AnalysisWidgetsBuilder:
    return AnalysisWidgetsBuilder(gui, MagicMock(), settings_obj=None)


def _set_live(gui: MagicMock, active: bool) -> None:
    gui.analysis_view_controller._is_live_session_active.return_value = active


class TestCancelRequested:
    def test_prerecorded_cancel_asks_nothing(self, builder, gui):
        """Nada a perder no pré-gravado — um diálogo extra seria só atrito."""
        _set_live(gui, False)

        builder.handle_cancel_requested(None)

        gui.dialog_manager.ask_yes_no.assert_not_called()
        gui.event_dispatcher.publish_event.assert_called_once()
        assert gui.event_dispatcher.publish_event.call_args[0][0] == (
            UIEvents.VIDEO_CANCEL_ANALYSIS
        )

    def test_live_cancel_requires_confirmation(self, builder, gui):
        _set_live(gui, True)

        builder.handle_cancel_requested(None)

        gui.dialog_manager.ask_yes_no.assert_called_once()
        gui.event_dispatcher.publish_event.assert_called_once()

    def test_live_cancel_declined_does_not_discard(self, builder, gui):
        """Responder "não" precisa deixar a gravação correndo, intacta."""
        _set_live(gui, True)
        gui.dialog_manager.ask_yes_no.return_value = False

        assert builder.handle_cancel_requested(None) is None

        gui.event_dispatcher.publish_event.assert_not_called()

    def test_confirmation_mentions_the_save_alternative(self, builder, gui):
        """A confirmação tem de apontar a saída não destrutiva."""
        _set_live(gui, True)

        builder.handle_cancel_requested(None)

        message = gui.dialog_manager.ask_yes_no.call_args[0][1]
        assert "Finish and Save" in message
        assert "deleted" in message

    def test_unreadable_live_state_fails_open_and_asks(self, builder, gui):
        """Na dúvida, perguntar: descartar em silêncio é o erro irreversível."""
        gui.analysis_view_controller._is_live_session_active.side_effect = RuntimeError("boom")

        builder.handle_cancel_requested(None)

        gui.dialog_manager.ask_yes_no.assert_called_once()

    def test_missing_controller_is_treated_as_not_live(self, builder, gui):
        gui.analysis_view_controller = None

        builder.handle_cancel_requested(None)

        gui.dialog_manager.ask_yes_no.assert_not_called()
        gui.event_dispatcher.publish_event.assert_called_once()


class TestLiveFinishRequested:
    def test_finish_keeps_the_data(self, builder, gui):
        coordinator = gui.controller.live_camera_session_coordinator

        builder.handle_live_finish_requested(None)

        coordinator.stop_live_session.assert_called_once_with(discard=False)

    def test_finish_never_publishes_the_cancel_event(self, builder, gui):
        builder.handle_live_finish_requested(None)

        gui.event_dispatcher.publish_event.assert_not_called()

    def test_without_coordinator_is_a_noop(self, builder, gui):
        gui.controller.live_camera_session_coordinator = None

        assert builder.handle_live_finish_requested(None) is None


class TestSpeedCeilingInTheAdvancedTab:
    """#695: the project's speed ceiling is edited in the Advanced Settings tab.

    The project value lives in ``behavioral_config["max_plausible_speed_cm_s"]``;
    without one the form shows ``settings.behavioral_analysis``. Saving into a
    project never writes the project's ceiling into the SHARED ``Settings``,
    which every other run (single video, live ad hoc) falls back to.
    """

    @staticmethod
    def _settings(speed: float = 50.0):
        from zebtrack.settings import load_settings

        settings = load_settings()
        settings.behavioral_analysis.max_plausible_speed_cm_s = speed
        return settings

    @staticmethod
    def _project_gui(behavioral_config: dict | None) -> MagicMock:
        gui = MagicMock()
        gui._extract_setting.side_effect = lambda _obj, _path, default: default
        project_manager = gui.controller.project_manager
        project_manager.project_path = "C:/proj"
        project_manager.project_data = (
            {} if behavioral_config is None else {"behavioral_config": behavioral_config}
        )
        return gui

    @staticmethod
    def _form_behavioural(gui: MagicMock) -> dict:
        values = gui.config_editor_widget.set_values.call_args.args[0]
        return values["behavioral_analysis"]

    def test_the_form_shows_the_project_ceiling(self):
        gui = self._project_gui({"max_plausible_speed_cm_s": 120.0})
        builder = AnalysisWidgetsBuilder(gui, MagicMock(), settings_obj=self._settings(50.0))

        builder.reload_config_editor_values_widget()

        assert self._form_behavioural(gui)["max_plausible_speed_cm_s"] == 120.0

    def test_without_a_project_ceiling_the_form_shows_the_settings_one(self):
        gui = self._project_gui({"thigmotaxis_distance_cm": 3.0})
        builder = AnalysisWidgetsBuilder(gui, MagicMock(), settings_obj=self._settings(70.0))

        builder.reload_config_editor_values_widget()

        assert self._form_behavioural(gui)["max_plausible_speed_cm_s"] == 70.0

    def _save(self, behavioral_config: dict, form_speed: float, shared_speed: float = 50.0):
        shared = self._settings(shared_speed)
        gui = self._project_gui(behavioral_config)
        builder = AnalysisWidgetsBuilder(gui, MagicMock(), settings_obj=shared)
        validated = shared.model_copy(deep=True)
        validated.behavioral_analysis.max_plausible_speed_cm_s = form_speed
        validated.behavioral_analysis.default_thigmotaxis_distance_cm = 15.0

        builder._update_current_project_settings(validated)

        return shared, gui.controller.project_manager

    def test_saving_writes_the_ceiling_into_the_project(self):
        _shared, project_manager = self._save({}, form_speed=110.0)

        behavioural = project_manager.project_data["behavioral_config"]
        assert behavioural["max_plausible_speed_cm_s"] == 110.0
        project_manager.save_project.assert_called_once()

    def test_saving_never_writes_the_project_ceiling_into_shared_settings(self):
        shared, _pm = self._save({}, form_speed=110.0, shared_speed=50.0)

        assert shared.behavioral_analysis.max_plausible_speed_cm_s == 50.0

    def test_project_keys_use_the_project_names(self):
        """``behavioral_config`` is read by ``thigmotaxis_distance_cm``, not the settings name."""
        _shared, project_manager = self._save({}, form_speed=110.0)

        behavioural = project_manager.project_data["behavioral_config"]
        assert behavioural["thigmotaxis_distance_cm"] == 15.0
        assert "default_thigmotaxis_distance_cm" not in behavioural

    def test_keys_the_form_does_not_edit_are_kept(self):
        _shared, project_manager = self._save(
            {"geotaxis_enabled": True, "aquarium_perspective": "lateral"}, form_speed=60.0
        )

        assert project_manager.project_data["behavioral_config"]["geotaxis_enabled"] is True


class TestSavingRefreshesTheZoneTabRule:
    """A2-13: the Zones tab panel kept showing the old ROI rule after a save.

    It is seeded only when the tab is built, and nothing called its
    ``set_roi_rule_config``. After "Save Settings" it now shows the rule the
    resolver reads (project > settings > default), for both save paths.
    """

    @staticmethod
    def _builder(project_path: str | None):
        from zebtrack.settings import load_settings

        settings = load_settings()
        gui = MagicMock()
        gui._extract_setting.side_effect = lambda _obj, _path, default: default
        project_manager = gui.controller.project_manager
        project_manager.project_path = project_path
        project_manager.project_data = {}
        builder = AnalysisWidgetsBuilder(gui, MagicMock(), settings_obj=settings)
        return builder, gui, settings

    def test_a_project_save_shows_the_saved_rule(self, monkeypatch):
        builder, gui, settings = self._builder("C:/proj")
        # Only the form-shape check is skipped; the merge, the Settings
        # validation, the project write and the resolver are real.
        monkeypatch.setattr(builder, "_validate_config_values", lambda values: None)
        assert settings.roi_inclusion_rule != "centroid_in"

        builder.on_save_global_config_from_widget({"roi_inclusion_rule": "centroid_in"})

        shown = gui.zone_controls.set_roi_rule_config.call_args.args[0]
        assert shown.rule == "centroid_in"
        assert (
            gui.controller.project_manager.project_data["roi_settings"]["roi_inclusion_rule"]
            == "centroid_in"
        )


class TestVideoSelectedTrial:
    """Selecting a video in the tree rewrites the metadata line, trial included."""

    TRIALS: ClassVar = {"trials_per_day": 3}

    @pytest.mark.parametrize(
        ("entry", "project_data", "expected"),
        [
            ({"path": "a.mp4", "metadata": {"subject": "1", "trial": 2}}, TRIALS, 2),
            # A trial left on the entry is not shown in a project without trials.
            ({"path": "a.mp4", "metadata": {"subject": "1", "trial": 2}}, {}, None),
            # A video the project does not know has no trial, never "trial 1".
            (None, TRIALS, None),
        ],
    )
    def test_the_selected_video_decides_the_trial(
        self, builder, gui, monkeypatch, entry, project_data, expected
    ):
        monkeypatch.setattr("zebtrack.ui.components.AnalysisDisplayWidget", MagicMock())
        gui._event_bus_handlers = {}
        gui.controller.project_manager.find_video_entry.return_value = entry
        gui.controller.project_manager.project_data = project_data
        builder.create_analysis_tab_widget()

        handler = gui._event_bus_handlers["analysis.video_selected_metadata"]
        handler(SimpleNamespace(video_path="a.mp4", video_entry=None))

        kwargs = gui.analysis_view_controller.update_analysis_metadata.call_args.kwargs
        assert kwargs["metadata"].get("trial") == expected


class TestBarnesTrialCeilingOfAnOpenProject:
    """Option B: the trial ceiling of an open project, and the window that follows it."""

    def _project(self, *, window: Any = "preset", params: dict | None = None) -> dict[str, Any]:
        if window == "preset":
            window = _stored(barnes_maze_preset_v2(k_frames=7, max_s=240.0))
        return {
            "behavioral_config": {
                "animal_model": "rodent",
                "protocol": "barnes",
                "protocol_params": {"barnes": params or {"table_diameter_cm": 122.0}},
            },
            "analysis_window": window,
            "batches": [
                {"videos": [{"path": "a.mp4", "summary_window": "old-hash"}, {"path": "b.mp4"}]}
            ],
        }

    def _save(
        self,
        project_data: dict[str, Any],
        ceiling: float | None,
        *,
        answer: bool = True,
        save_error: Exception | None = None,
        unsaved_edits: bool = False,
        project_path: str | None = "C:/proj",
    ) -> tuple[MagicMock, Any]:
        """Drive the whole save, as the tab's button does."""
        settings = load_pristine_settings()
        gui = MagicMock()
        gui._extract_setting.side_effect = lambda _obj, _path, default: default
        gui.dialog_manager.ask_yes_no.return_value = answer
        gui.analysis_window_panel.has_unsaved_edits.return_value = unsaved_edits
        project_manager = gui.controller.project_manager
        project_manager.project_path = project_path
        project_manager.project_data = project_data
        project_manager.save_project.side_effect = save_error
        builder = AnalysisWidgetsBuilder(gui, MagicMock(), settings_obj=settings)
        values: dict[str, Any] = {
            "video_processing": {
                "fps": 30,
                "processing_interval": 3,
                "display_interval": 3,
                "processing_offset": 0,
            },
            "trajectory_smoothing": {"window_length": 7, "polyorder": 3},
            "recorder": {"flush_interval_seconds": 5.0, "flush_row_threshold": 500},
        }
        if ceiling is not None:
            values[TRIAL_CEILING_VALUE_KEY] = ceiling
        builder.on_save_global_config_from_widget(values)
        return gui, settings

    @staticmethod
    def _params(project_data: dict[str, Any]) -> dict[str, Any]:
        return dict(resolve_experiment_profile(project_data=project_data).protocol_params)

    @staticmethod
    def _marks(project_data: dict[str, Any]) -> list[Any]:
        return [v.get("summary_window") for v in project_data["batches"][0]["videos"]]

    @staticmethod
    def _info(gui: MagicMock) -> str:
        gui.dialog_manager.show_info.assert_called_once()
        return gui.dialog_manager.show_info.call_args.args[1]

    @staticmethod
    def _form(gui: MagicMock) -> dict[str, Any]:
        return gui.config_editor_widget.set_values.call_args.args[0]

    def test_yes_stores_the_ceiling_and_the_rebuilt_window(self):
        data = self._project()

        gui, settings = self._save(data, 180.0, answer=True)

        assert self._params(data) == {"table_diameter_cm": 122.0, "max_trial_s": 180.0}
        assert data["analysis_window"] == _stored(barnes_maze_preset_v2(k_frames=7, max_s=180.0))
        gui.controller.project_manager.save_project.assert_called_once_with()
        gui.analysis_window_panel.adopt_stored_window.assert_called_once_with()
        question = gui.dialog_manager.ask_yes_no.call_args.args[1]
        assert "180 s" in question and "240 s" in question
        assert "did not save" not in question
        assert "now stops at most 180 s" in self._info(gui)
        assert "180" not in settings.model_dump_json()
        assert TRIAL_CEILING_NOTICE_KEY not in self._form(gui)

    def test_the_form_is_reloaded_with_the_projects_profile(self):
        data = self._project()

        gui, _settings = self._save(data, 180.0)

        shown = resolve_experiment_profile(behavioral_config=self._form(gui)[PROFILE_VALUES_KEY])
        assert shown.protocol is ProtocolId.BARNES
        assert dict(shown.protocol_params) == self._params(data)

    def test_unsaved_conditions_are_named_in_the_offer(self):
        gui, _settings = self._save(self._project(), 180.0, unsaved_edits=True)

        assert "did not save" in gui.dialog_manager.ask_yes_no.call_args.args[1]

    def test_no_keeps_the_window_and_says_which_ceiling_counts(self):
        data = self._project()
        window = deepcopy(data["analysis_window"])

        gui, _settings = self._save(data, 180.0, answer=False)

        assert self._params(data)["max_trial_s"] == 180.0
        assert data["analysis_window"] == window
        gui.analysis_window_panel.adopt_stored_window.assert_not_called()
        assert "the shorter, 180 s" in self._info(gui)
        assert "the shorter, 180 s" in self._form(gui)[TRIAL_CEILING_NOTICE_KEY]

    @pytest.mark.parametrize("answer", [True, False])
    def test_a_changed_ceiling_outdates_every_summary(self, answer: bool):
        """The ceiling is not in the window's hash: with the window kept, the unified
        report would reuse the 240 s summaries in silence."""
        data = self._project()

        self._save(data, 180.0, answer=answer)

        for entry in data["batches"][0]["videos"]:
            for spec in (None, WindowSpec.model_validate(data["analysis_window"])):
                assert summary_window_outdated(entry, spec) is True

    def test_an_edited_window_is_never_offered(self):
        edited = _stored(barnes_maze_preset_v2(max_s=240.0))
        edited["on_stop"] = "end_session" if edited["on_stop"] == "mark" else "mark"
        data = self._project(window=deepcopy(edited))

        gui, _settings = self._save(data, 300.0)

        gui.dialog_manager.ask_yes_no.assert_not_called()
        assert data["analysis_window"] == edited
        assert self._params(data)["max_trial_s"] == 300.0
        assert "the shorter, 240 s" in self._info(gui)

    def test_a_window_already_at_the_ceiling_is_not_offered(self):
        data = self._project(window=_stored(barnes_maze_preset_v2(max_s=180.0)))

        gui, _settings = self._save(data, 180.0)

        gui.dialog_manager.ask_yes_no.assert_not_called()
        assert "trial ceiling is now 180 s" in self._info(gui)

    def test_without_a_window_only_the_ceiling_is_saved(self):
        data = self._project(window=None)

        gui, _settings = self._save(data, 180.0)

        gui.dialog_manager.ask_yes_no.assert_not_called()
        assert data["analysis_window"] is None
        assert self._params(data)["max_trial_s"] == 180.0

    def test_an_untouched_field_changes_nothing(self):
        data = self._project()

        gui, _settings = self._save(data, 240.0)

        gui.dialog_manager.ask_yes_no.assert_not_called()
        assert self._params(data) == {"table_diameter_cm": 122.0}
        assert self._marks(data) == ["old-hash", None]
        assert "ceiling" not in self._info(gui)

    def test_an_invalid_stored_ceiling_is_replaced_by_the_one_shown(self):
        """The metrics already used the default: no summary is outdated by it."""
        data = self._project(params={"max_trial_s": "long"})

        gui, _settings = self._save(data, 240.0)

        assert self._params(data) == {"max_trial_s": 240.0}
        assert self._marks(data) == ["old-hash", None]
        gui.dialog_manager.ask_yes_no.assert_not_called()

    def test_a_failed_save_restores_everything_and_says_so(self):
        """``save_project`` raises ProjectInvalidError, which nobody caught here."""
        data = self._project()
        before = deepcopy(data)

        gui, _settings = self._save(data, 180.0, save_error=ProjectInvalidError("disk full"))

        assert data == before
        assert "disk full" in gui.dialog_manager.show_error.call_args.args[1]
        gui.dialog_manager.show_info.assert_not_called()
        gui.analysis_window_panel.adopt_stored_window.assert_not_called()

    def test_a_failure_after_the_save_does_not_undo_it(self):
        data = self._project()
        gui = MagicMock()
        gui.dialog_manager.ask_yes_no.return_value = True
        gui.analysis_window_panel.has_unsaved_edits.return_value = False
        gui.analysis_window_panel.adopt_stored_window.side_effect = AttributeError("gone")
        gui.controller.project_manager.project_data = data
        settings = load_pristine_settings()
        builder = AnalysisWidgetsBuilder(gui, MagicMock(), settings_obj=settings)

        builder._update_current_project_settings(settings.model_copy(deep=True), 180.0)

        assert self._params(data)["max_trial_s"] == 180.0

    def test_a_generic_project_ignores_a_ceiling(self):
        data: dict[str, Any] = {"behavioral_config": {"protocol": "generic"}, "batches": []}

        gui, _settings = self._save(data, 180.0)

        assert "180" not in json.dumps(data)
        gui.dialog_manager.ask_yes_no.assert_not_called()
        assert self._form(gui)[PROFILE_VALUES_KEY] == {
            "animal_model": "zebrafish",
            "protocol": "generic",
        }

    def test_without_a_project_the_ceiling_never_reaches_the_global_file(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        data = self._project()

        gui, _settings = self._save(data, 180.0, project_path=None)

        written = (tmp_path / "config.local.yaml").read_text(encoding="utf-8")
        assert "processing_interval" in written
        assert "180" not in written and "ceiling" not in written
        assert self._params(data) == {"table_diameter_cm": 122.0}
        # Leftover data of a project that is not open shows no Barnes field either.
        assert self._form(gui)[PROFILE_VALUES_KEY]["protocol"] == "generic"


class _ConfigForm:
    """A builder over real settings, and the values it put in the form."""

    @staticmethod
    def _extract(root: Any, path: tuple[str, ...], default: Any) -> Any:
        for name in path:
            root = getattr(root, name, None)
        return default if root is None else root

    def _builder(
        self, project_data: dict[str, Any], *, project_path: str | None = "C:/proj"
    ) -> tuple[AnalysisWidgetsBuilder, MagicMock, Any]:
        settings = load_pristine_settings()
        gui = MagicMock()
        gui._extract_setting.side_effect = self._extract
        gui.controller.project_manager.project_path = project_path
        gui.controller.project_manager.project_data = project_data
        return AnalysisWidgetsBuilder(gui, MagicMock(), settings_obj=settings), gui, settings

    @staticmethod
    def _form(gui: MagicMock) -> dict[str, Any]:
        return deepcopy(gui.config_editor_widget.set_values.call_args.args[0])


class TestTheFormOfAnOpenProject(_ConfigForm):
    """The Advanced Settings form shows, and saves over, the PROJECT's own values.

    It was filled from the session's ``Settings``. With a project open, saving any
    field wrote the session's ROI rule, smoothing and freezing thresholds over the
    project's, and the next report changed without anyone asking for it.
    """

    PROJECT: ClassVar[dict[str, Any]] = {
        "analysis_interval_frames": 4,
        "display_interval_frames": 6,
        "analysis_offset_frames": 2,
        "analysis_parameters": {
            "freezing_vel_threshold": 0.7,
            "freezing_min_duration": 2.5,
            "sharp_turn_threshold": 123.0,
            "smoothing_window_length": 11,
            "smoothing_polyorder": 2,
        },
        "roi_settings": {
            "roi_inclusion_rule": "centroid_in_on_buffered_roi",
            "roi_buffer_radius_value": 2.5,
            "roi_min_bbox_overlap_ratio": 0.35,
            "roi_bbox_overlap_basis": "max",
        },
    }

    def _submit(self, builder: AnalysisWidgetsBuilder, gui: MagicMock, **sections: Any) -> None:
        """Save the form as shown, with only ``sections`` edited."""
        builder.reload_config_editor_values_widget()
        shown = self._form(gui)
        values = {
            key: shown[key]
            for key in (
                "video_processing",
                "trajectory_smoothing",
                "recorder",
                "roi_inclusion_rule",
                "roi_buffer_radius_value",
                "roi_min_bbox_overlap_ratio",
                "roi_bbox_overlap_basis",
                "behavioral_analysis",
            )
        }
        for key, edit in sections.items():
            values[key] = {**values[key], **edit} if isinstance(edit, dict) else edit
        builder.on_save_global_config_from_widget(values)
        gui.dialog_manager.show_error.assert_not_called()

    def test_the_form_shows_the_projects_values(self):
        builder, gui, _settings = self._builder(deepcopy(self.PROJECT))

        builder.reload_config_editor_values_widget()

        form = self._form(gui)
        assert form["trajectory_smoothing"] == {"window_length": 11, "polyorder": 2}
        assert form["roi_inclusion_rule"] == "centroid_in_on_buffered_roi"
        assert form["roi_buffer_radius_value"] == 2.5
        assert form["roi_min_bbox_overlap_ratio"] == 0.35
        assert form["roi_bbox_overlap_basis"] == "max"
        video = form["video_processing"]
        assert (video["processing_interval"], video["display_interval"]) == (4, 6)
        assert video["processing_offset"] == 2

    def test_saving_another_field_keeps_the_projects_analysis(self):
        data = deepcopy(self.PROJECT)
        builder, gui, _settings = self._builder(data)

        self._submit(builder, gui, video_processing={"fps": 25})

        assert data["analysis_parameters"] == self.PROJECT["analysis_parameters"]
        assert data["roi_settings"] == self.PROJECT["roi_settings"]
        assert data["analysis_offset_frames"] == 2

    def test_only_what_was_edited_reaches_the_session_settings(self):
        builder, gui, settings = self._builder(deepcopy(self.PROJECT))
        before = settings.model_dump()

        self._submit(
            builder, gui, video_processing={"fps": 25}, recorder={"flush_row_threshold": 77}
        )

        after = settings.model_dump()
        assert after["video_processing"].pop("fps") == 25
        assert after["recorder"].pop("flush_row_threshold") == 77
        before["video_processing"].pop("fps")
        before["recorder"].pop("flush_row_threshold")
        assert after == before

    @pytest.mark.parametrize(
        "edit",
        [
            {"trajectory_smoothing": {"window_length": 9}},
            {"roi_min_bbox_overlap_ratio": 0.5},
            {"behavioral_analysis": {"default_thigmotaxis_distance_cm": 4.25}},
            {"behavioral_analysis": {"max_plausible_speed_cm_s": 33.0}},
        ],
    )
    def test_a_setting_of_the_metrics_marks_every_summary(self, edit):
        """The unified report reused summaries computed with the old values in silence."""
        aquariums = {"0": {"summary_window": "old-hash"}, "1": {}}
        videos: list[dict[str, Any]] = [
            {"path": "a.mp4", "summary_window": "old-hash"},
            {"path": "b.mp4"},
            {"path": "c.mp4", "multi_aquarium_outputs": aquariums},
        ]
        builder, gui, _settings = self._builder(
            {**deepcopy(self.PROJECT), "batches": [{"videos": videos}]}
        )

        self._submit(builder, gui, **edit)

        for owner in (videos[0], videos[1], aquariums["0"], aquariums["1"]):
            assert summary_window_outdated(owner, None) is True
            assert owner["summary_window"] != "old-hash"
        # The report asks the aquariums: a mark here would never be cleared.
        assert "summary_window" not in videos[2]
        assert "individual reports again" in gui.dialog_manager.show_info.call_args.args[1]

    def test_a_setting_that_changes_no_metric_marks_nothing(self):
        videos = [{"path": "a.mp4", "summary_window": "old-hash"}, {"path": "b.mp4"}]
        builder, gui, _settings = self._builder(
            {**deepcopy(self.PROJECT), "batches": [{"videos": videos}]}
        )

        self._submit(
            builder,
            gui,
            video_processing={"fps": 25, "processing_interval": 5, "display_interval": 7},
            recorder={"flush_row_threshold": 77},
        )

        assert videos == [{"path": "a.mp4", "summary_window": "old-hash"}, {"path": "b.mp4"}]
        assert "individual reports" not in gui.dialog_manager.show_info.call_args.args[1]

    def test_a_failed_save_puts_the_marks_back(self):
        aquariums = {"0": {"summary_window": "old-hash"}, "1": {}}
        videos: list[dict[str, Any]] = [
            {"path": "a.mp4"},
            {"path": "c.mp4", "multi_aquarium_outputs": aquariums},
        ]
        before = deepcopy(videos)
        builder, gui, _settings = self._builder({"batches": [{"videos": videos}]})
        gui.controller.project_manager.save_project.side_effect = ProjectInvalidError("disk full")
        builder.reload_config_editor_values_widget()
        shown = self._form(gui)
        keys = ("video_processing", "trajectory_smoothing", "recorder", "behavioral_analysis")
        values = {key: shown[key] for key in keys}

        builder.on_save_global_config_from_widget({**values, "roi_min_bbox_overlap_ratio": 0.5})

        gui.dialog_manager.show_error.assert_called_once()
        assert videos == before

    def test_an_edited_offset_is_stored_where_the_project_runs_read_it(self):
        data = {"analysis_interval_frames": 4}
        builder, gui, _settings = self._builder(data)

        self._submit(builder, gui, video_processing={"processing_offset": 3})

        assert data["analysis_offset_frames"] == 3

    def test_an_untouched_offset_adds_no_key(self):
        data: dict[str, Any] = {"analysis_interval_frames": 4}
        builder, gui, _settings = self._builder(data)

        self._submit(builder, gui, video_processing={"fps": 25})

        assert "analysis_offset_frames" not in data

    def test_an_ad_hoc_run_does_not_reach_the_project_form(self):
        """Dialogs of single runs write into the shared Settings; the baseline is clean."""
        builder, gui, settings = self._builder({})
        gui.controller.processing_coordinator.settings_baseline = load_pristine_settings()
        expected = settings.trajectory_smoothing.window_length
        settings.trajectory_smoothing.window_length = expected + 8

        builder.reload_config_editor_values_widget()

        assert self._form(gui)["trajectory_smoothing"]["window_length"] == expected

    def test_a_global_save_is_what_the_next_project_starts_from(self, tmp_path, monkeypatch):
        """The startup copy kept the old value, and any project save stored it for good."""
        monkeypatch.chdir(tmp_path)
        data: dict[str, Any] = {}
        builder, gui, settings = self._builder(data, project_path=None)
        baseline = load_pristine_settings()
        gui.controller.processing_coordinator.settings_baseline = baseline
        freezing = baseline.video_processing.freezing_velocity_threshold
        # An ad-hoc run left its own threshold in the session: no form field shows it.
        settings.video_processing.freezing_velocity_threshold = freezing + 3

        self._submit(builder, gui, trajectory_smoothing={"window_length": 11})
        gui.controller.project_manager.project_path = "C:/proj"
        self._submit(builder, gui, video_processing={"processing_interval": 5})

        assert self._form(gui)["trajectory_smoothing"]["window_length"] == 11
        assert data["analysis_parameters"]["smoothing_window_length"] == 11
        assert data["analysis_parameters"]["freezing_vel_threshold"] == freezing
        # The coordinators hold this object: a new one would reach none of them.
        assert gui.controller.processing_coordinator.settings_baseline is baseline
        assert baseline.trajectory_smoothing.window_length == 11

    def test_a_failed_global_save_leaves_the_baseline_alone(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.local.yaml").write_text("- a list\n", encoding="utf-8")
        builder, gui, _settings = self._builder({}, project_path=None)
        baseline = load_pristine_settings()
        gui.controller.processing_coordinator.settings_baseline = baseline
        before = baseline.model_dump()
        builder.reload_config_editor_values_widget()
        values = self._form(gui)
        values.pop(PROFILE_VALUES_KEY)
        values["trajectory_smoothing"]["window_length"] = 11

        builder.on_save_global_config_from_widget(values)

        gui.dialog_manager.show_error.assert_called_once()
        assert baseline.model_dump() == before

    @pytest.mark.parametrize(
        "edit",
        [
            {"roi_inclusion_rule": "centroid_in"},
            {"roi_min_bbox_overlap_ratio": 0.5},
            {"trajectory_smoothing": {"window_length": 11}},
            {"behavioral_analysis": {"default_thigmotaxis_distance_cm": 4.25}},
            {"behavioral_analysis": {"aquarium_perspective": "top_down"}},
            {"video_processing": {"processing_interval": 7, "display_interval": 7}},
            {"video_processing": {"processing_offset": 3}},
        ],
    )
    def test_what_project_a_saves_never_reaches_project_b(self, edit):
        """Both opened in one run: B, which stores nothing, used A's values until a restart."""
        builder, gui, settings = self._builder({})
        baseline = load_pristine_settings()
        gui.controller.processing_coordinator.settings_baseline = baseline
        session, clean = settings.model_dump(), baseline.model_dump()
        builder.reload_config_editor_values_widget()
        fresh = self._form(gui)

        self._submit(builder, gui, **edit)
        saved = self._form(gui)
        gui.controller.project_manager.project_data = {}
        builder.reload_config_editor_values_widget()

        assert saved != fresh, "project A lost its own edit"
        assert self._form(gui) == fresh
        assert settings.model_dump() == session
        assert baseline.model_dump() == clean

    def test_a_setting_without_a_place_in_the_project_reaches_its_runs(self):
        """Project runs start from the baseline: "Save Masks" stayed off in them."""
        builder, gui, settings = self._builder({})
        baseline = load_pristine_settings()
        gui.controller.processing_coordinator.settings_baseline = baseline

        self._submit(
            builder, gui, recorder={"persist_masks": True}, trajectory_smoothing={"polyorder": 2}
        )

        assert settings.recorder.persist_masks is True
        assert baseline.recorder.persist_masks is True
        assert baseline.trajectory_smoothing.polyorder != 2

    def test_an_edit_the_session_cannot_take_is_saved_in_the_project_only(self):
        """Interval 2 fits the project's offset 0, never the session's offset 5."""
        data: dict[str, Any] = {"analysis_interval_frames": 4, "analysis_offset_frames": 0}
        builder, gui, settings = self._builder(data)
        settings.video_processing.processing_interval = 10
        settings.video_processing.processing_offset = 5

        self._submit(
            builder,
            gui,
            video_processing={"processing_interval": 2},
            recorder={"flush_row_threshold": 77},
        )

        assert data["analysis_interval_frames"] == 2
        assert settings.video_processing.processing_interval == 10
        assert settings.recorder.flush_row_threshold == 77

    def test_a_session_offset_above_the_projects_interval_is_shown_as_the_run_uses_it(self):
        """Interval 2 against the session's offset 5: runs use 1, so the form shows 1."""
        builder, gui, settings = self._builder({"analysis_interval_frames": 2})
        settings.video_processing.processing_interval = 10
        settings.video_processing.processing_offset = 5

        builder.reload_config_editor_values_widget()

        form = self._form(gui)
        assert form["video_processing"]["processing_interval"] == 2
        assert form["video_processing"]["processing_offset"] == 1
        assert settings.video_processing.processing_offset == 5

    def test_a_failed_save_leaves_the_session_settings_alone(self):
        builder, gui, settings = self._builder(deepcopy(self.PROJECT))
        gui.controller.project_manager.save_project.side_effect = ProjectInvalidError("disk full")
        before = settings.model_dump()
        builder.reload_config_editor_values_widget()
        values = self._form(gui)
        values.pop(PROFILE_VALUES_KEY)
        values["video_processing"]["fps"] = 25

        builder.on_save_global_config_from_widget(values)

        gui.dialog_manager.show_error.assert_called_once()
        assert settings.model_dump() == before

    @pytest.mark.parametrize("project_path", ["C:/proj", None])
    def test_saving_never_turns_the_mask_recording_off(self, project_path, tmp_path, monkeypatch):
        """The reload left "Save Masks" out: the box showed off, and a save stored it."""
        monkeypatch.chdir(tmp_path)
        builder, gui, settings = self._builder({}, project_path=project_path)
        settings.recorder.persist_masks = True

        self._submit(builder, gui, video_processing={"fps": 25})

        assert self._form(gui)["recorder"]["persist_masks"] is True
        assert settings.recorder.persist_masks is True

    def test_the_detection_summary_gets_its_values(self):
        builder, gui, settings = self._builder({}, project_path=None)
        settings.tracking.use_bytetrack = False

        builder.reload_config_editor_values_widget()

        form = self._form(gui)
        yolo, track = settings.yolo_model, settings.bytetrack
        assert form["yolo_model"] == {
            "confidence_threshold": yolo.confidence_threshold,
            "nms_threshold": yolo.nms_threshold,
        }
        assert form["bytetrack"] == {
            "track_threshold": track.track_threshold,
            "match_threshold": track.match_threshold,
        }
        assert form["tracking"] == {"use_bytetrack": False}


class TestTheGlobalSettingsFile(_ConfigForm):
    """With no project open, Save writes ``config.local.yaml`` and the session."""

    @pytest.fixture(autouse=True)
    def _in_a_scratch_folder(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

    def _values(self, builder: AnalysisWidgetsBuilder, gui: MagicMock) -> dict[str, Any]:
        builder.reload_config_editor_values_widget()
        shown = self._form(gui)
        keys = ("video_processing", "trajectory_smoothing", "recorder", "behavioral_analysis")
        return {key: shown[key] for key in keys}

    def test_other_keys_of_the_file_are_kept(self, tmp_path):
        path = tmp_path / "config.local.yaml"
        path.write_text("camera:\n  index: 3\nvideo_processing:\n  fps: 12\n", encoding="utf-8")
        builder, gui, settings = self._builder({}, project_path=None)
        values = self._values(builder, gui)
        values["video_processing"]["fps"] = 25

        builder.on_save_global_config_from_widget(values)

        stored = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert stored["camera"] == {"index": 3}
        assert stored["video_processing"]["fps"] == 25
        assert settings.video_processing.fps == 25
        gui.dialog_manager.show_info.assert_called_once()

    def test_a_write_that_fails_half_way_keeps_the_old_file(self, tmp_path, monkeypatch):
        path = tmp_path / "config.local.yaml"
        path.write_text("camera:\n  index: 3\n", encoding="utf-8")
        builder, gui, settings = self._builder({}, project_path=None)
        values = self._values(builder, gui)
        fps = settings.video_processing.fps
        values["video_processing"]["fps"] = fps + 5

        def broken(_data: Any, handle: Any, **_options: Any) -> None:
            handle.write("camera:")
            raise OSError("disk full")

        monkeypatch.setattr("zebtrack.ui.builders.analysis_widgets.yaml.safe_dump", broken)
        builder.on_save_global_config_from_widget(values)

        assert path.read_text(encoding="utf-8") == "camera:\n  index: 3\n"
        assert list(tmp_path.iterdir()) == [path]
        assert settings.video_processing.fps == fps
        gui.dialog_manager.show_error.assert_called_once()

    def test_a_file_that_is_not_a_mapping_is_reported_and_kept(self, tmp_path):
        path = tmp_path / "config.local.yaml"
        path.write_text("- a\n- b\n", encoding="utf-8")
        builder, gui, _settings = self._builder({}, project_path=None)

        builder.on_save_global_config_from_widget(self._values(builder, gui))

        assert path.read_text(encoding="utf-8") == "- a\n- b\n"
        gui.dialog_manager.show_error.assert_called_once()

    def test_the_buffered_rule_is_adopted_with_its_radius(self):
        """Field by field, the rule was refused against the old radius (0)."""
        builder, gui, settings = self._builder({}, project_path=None)
        settings.roi_inclusion_rule = "bbox_intersects"
        settings.roi_buffer_radius_value = 0.0
        values = self._values(builder, gui)
        values["roi_inclusion_rule"] = "centroid_in_on_buffered_roi"
        values["roi_buffer_radius_value"] = 1.5

        builder.on_save_global_config_from_widget(values)

        assert settings.roi_inclusion_rule == "centroid_in_on_buffered_roi"
        assert settings.roi_buffer_radius_value == 1.5
        gui.dialog_manager.show_info.assert_called_once()

    @pytest.mark.parametrize(
        ("section", "field", "value", "named"),
        [
            ("video_processing", "fps", 0, "FPS"),
            ("video_processing", "processing_interval", 0, "processing interval"),
            ("video_processing", "processing_offset", -1, "offset"),
            ("video_processing", "processing_offset", 99999, "processing_offset"),
            ("recorder", "flush_interval_seconds", -0.5, "flush interval"),
            ("recorder", "flush_row_threshold", 0, "flush row"),
            ("trajectory_smoothing", "window_length", 4, "odd"),
            ("trajectory_smoothing", "window_length", 1, "at least 3"),
            ("trajectory_smoothing", "polyorder", 0, "Polyorder"),
        ],
    )
    def test_a_value_out_of_range_is_refused(self, tmp_path, section, field, value, named):
        builder, gui, settings = self._builder({}, project_path=None)
        values = self._values(builder, gui)
        values[section][field] = value
        before = settings.model_dump()

        builder.on_save_global_config_from_widget(values)

        title, message = gui.dialog_manager.show_error.call_args.args
        assert title == "Validation Error"
        assert named in message
        assert settings.model_dump() == before
        assert not (tmp_path / "config.local.yaml").exists()
