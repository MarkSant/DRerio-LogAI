from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, call

import pytest
from structlog.testing import capture_logs

from zebtrack.core.video.processing_mode import ProcessingMode
from zebtrack.ui.components.analysis_view_controller import (
    AnalysisViewController,
    merge_live_metadata,
)


def _make_gui(*, is_live_session_active: bool, coordinator_live_active: bool = False):
    analysis_display = Mock()
    analysis_display.track_selector_var = Mock()
    analysis_display.track_selector_widget = Mock()

    state_manager = Mock()
    state_manager.get_processing_state.return_value = SimpleNamespace(
        is_live_session_active=is_live_session_active
    )
    live_camera_session_coordinator = Mock()
    live_camera_session_coordinator.is_live_session_active.return_value = coordinator_live_active

    gui = SimpleNamespace(
        notebook=Mock(),
        analysis_tab_frame=object(),
        zone_tab_frame=object(),
        analysis_display_widget=analysis_display,
        canvas_manager=Mock(),
        state_synchronizer=Mock(),
        validation_manager=Mock(),
        widget_factory=Mock(),
        analysis_status_var=Mock(),
        analysis_task_var=Mock(),
        analysis_profile_var=Mock(),
        show_progress_bar=Mock(),
        hide_progress_bar=Mock(),
        project_initializer=Mock(),
        controller=SimpleNamespace(
            state_manager=state_manager,
            live_camera_session_coordinator=live_camera_session_coordinator,
        ),
        _active_processing_mode=ProcessingMode.MULTI_TRACK,
        _current_detections=[],
        _last_analysis_frame=None,
        _analysis_overlay_image=None,
        analysis_active=False,
        canvas_view_mode="zones",
    )
    return gui


@pytest.mark.gui
def test_start_analysis_view_mode_resets_defaults_for_non_live_processing():
    gui = _make_gui(is_live_session_active=False)
    controller = AnalysisViewController(gui)

    controller.start_analysis_view_mode()

    gui.analysis_status_var.set.assert_called_once_with("Preparing the analysis...")
    gui.analysis_task_var.set.assert_called_once_with("Preparing the analysis queue...")
    gui.state_synchronizer._set_analysis_metadata_defaults.assert_called_once()


@pytest.mark.gui
def test_start_analysis_view_mode_preserves_metadata_for_live_processing():
    gui = _make_gui(is_live_session_active=True)
    controller = AnalysisViewController(gui)

    controller.start_analysis_view_mode()

    gui.analysis_status_var.set.assert_not_called()
    gui.analysis_task_var.set.assert_not_called()
    gui.state_synchronizer._set_analysis_metadata_defaults.assert_not_called()
    gui.show_progress_bar.assert_called_once()
    gui.analysis_display_widget.enable_cancel_button.assert_called_once()


@pytest.mark.gui
def test_start_analysis_view_mode_preserves_metadata_when_coordinator_reports_live_session():
    gui = _make_gui(is_live_session_active=False, coordinator_live_active=True)
    controller = AnalysisViewController(gui)

    controller.start_analysis_view_mode()

    gui.analysis_status_var.set.assert_not_called()
    gui.analysis_task_var.set.assert_not_called()
    gui.state_synchronizer._set_analysis_metadata_defaults.assert_not_called()
    gui.controller.live_camera_session_coordinator.is_live_session_active.assert_called_once()


@pytest.mark.gui
def test_update_analysis_metadata_preserves_last_live_values_on_partial_payload():
    gui = _make_gui(is_live_session_active=True)
    gui.validation_manager.resolve_group_display.side_effect = (
        lambda metadata: metadata.get("group") or "Sem Grupo"
    )
    gui.validation_manager.resolve_day_display.side_effect = (
        lambda metadata: metadata.get("day") or "Sem Dia"
    )
    gui.validation_manager.resolve_subject_display.side_effect = (
        lambda metadata: metadata.get("subject") or metadata.get("subject_id") or "Não informado"
    )
    controller = AnalysisViewController(gui)

    controller.update_analysis_metadata(
        metadata={"group": "Controle", "day": "Dia 2", "subject": "02", "profile": "base"}
    )
    controller.update_analysis_metadata(metadata={"profile": "custom"})

    assert gui.state_synchronizer._apply_analysis_metadata_strings.call_args_list == [
        call("Controle", "Dia 2", "02", None),
        call("Controle", "Dia 2", "02", None),
    ]
    gui.analysis_profile_var.set.assert_called_with("Analysis configuration: custom")


@pytest.mark.gui
def test_update_analysis_metadata_keeps_non_live_empty_payload_as_defaults():
    gui = _make_gui(is_live_session_active=False)
    gui.validation_manager.resolve_group_display.side_effect = (
        lambda metadata: metadata.get("group") or "Sem Grupo"
    )
    gui.validation_manager.resolve_day_display.side_effect = (
        lambda metadata: metadata.get("day") or "Sem Dia"
    )
    gui.validation_manager.resolve_subject_display.side_effect = (
        lambda metadata: metadata.get("subject") or metadata.get("subject_id") or "Não informado"
    )
    controller = AnalysisViewController(gui)

    controller.update_analysis_metadata(
        metadata={"group": "Controle", "day": "Dia 2", "subject": "02", "profile": "base"}
    )
    controller.update_analysis_metadata(metadata={})

    assert gui.state_synchronizer._apply_analysis_metadata_strings.call_args_list == [
        call("Controle", "Dia 2", "02", None),
        call("Sem Grupo", "Sem Dia", "Não informado", None),
    ]


def test_detection_overlay_prefers_the_payload_roles():
    gui = _make_gui(is_live_session_active=False)
    gui.overlay_class_roles = {1: "arena"}
    gui.overlay_class_names = {0: "rat"}
    controller = AnalysisViewController(gui)

    controller.update_detection_overlay([(0, 0, 1, 1, 0.9, 1, 0)], class_roles={0: "subject"})

    gui.canvas_manager.renderer.update_overlay.assert_called_once_with(
        [(0, 0, 1, 1, 0.9, 1, 0)],
        False,
        class_roles={0: "subject"},
        class_names={0: "rat"},
    )


def test_detection_overlay_falls_back_to_the_project_roles():
    gui = _make_gui(is_live_session_active=False)
    gui.overlay_class_roles = {0: "arena"}
    controller = AnalysisViewController(gui)

    controller.update_detection_overlay([], report={"mode": ProcessingMode.SINGLE_SUBJECT})

    gui.canvas_manager.renderer.update_overlay.assert_called_once_with(
        [], True, class_roles={0: "arena"}, class_names=None
    )


def test_failing_state_probe_is_logged_and_falls_through_to_the_coordinator():
    gui = _make_gui(is_live_session_active=False, coordinator_live_active=True)
    gui.controller.state_manager.get_processing_state.side_effect = RuntimeError("state down")
    controller = AnalysisViewController(gui)

    with capture_logs() as logs:
        result = controller._is_live_session_active()

    assert result is True
    failed = [e for e in logs if e["event"] == "analysis_view.live_state_probe.failed"]
    assert [e["error"] for e in failed] == ["state down"]
    assert failed[0]["log_level"] == "debug"


def test_failing_coordinator_probe_is_logged_and_means_not_live():
    gui = _make_gui(is_live_session_active=False)
    coordinator = gui.controller.live_camera_session_coordinator
    coordinator.is_live_session_active.side_effect = RuntimeError("coord down")
    controller = AnalysisViewController(gui)

    with capture_logs() as logs:
        result = controller._is_live_session_active()

    assert result is False
    failed = [e for e in logs if e["event"] == "analysis_view.live_coordinator_probe.failed"]
    assert [e["error"] for e in failed] == ["coord down"]
    assert failed[0]["log_level"] == "debug"


@pytest.mark.parametrize("identity", ["subject", "subject_id", "experiment_id"])
def test_a_live_payload_that_names_its_session_also_decides_the_trial(identity):
    previous = {"group": "GC", "subject": "1", "trial": 3}

    # A partial payload says nothing about the trial: the last one stays.
    assert merge_live_metadata(previous, {"profile": "x", identity: ""})["trial"] == 3
    # A new session without a trial must not inherit it; one with a trial brings its own.
    assert "trial" not in merge_live_metadata(previous, {identity: "2"})
    assert merge_live_metadata(previous, {identity: "2", "trial": 1})["trial"] == 1
    assert merge_live_metadata(previous, {identity: "2"})["group"] == "GC"
    assert previous["trial"] == 3


def test_the_controller_hands_the_trial_to_the_line():
    gui = _make_gui(is_live_session_active=False)
    gui.validation_manager.resolve_group_display.return_value = "GC"
    gui.validation_manager.resolve_day_display.return_value = "1"
    gui.validation_manager.resolve_subject_display.return_value = "01"

    AnalysisViewController(gui).update_analysis_metadata(metadata={"subject": "1", "trial": 2})

    gui.state_synchronizer._apply_analysis_metadata_strings.assert_called_once_with(
        "GC", "1", "01", 2
    )


def test_stopping_hides_the_progress_and_returns_to_the_zones():
    gui = _make_gui(is_live_session_active=False)
    gui.analysis_active = True
    gui.canvas_view_mode = "analysis"
    gui._last_analysis_frame = object()

    AnalysisViewController(gui).stop_analysis_view_mode()

    assert gui.analysis_active is False
    assert gui.canvas_view_mode == "zones"
    assert gui._last_analysis_frame is None
    gui.notebook.select.assert_called_once_with(gui.zone_tab_frame)
    gui.hide_progress_bar.assert_called_once_with()
    gui.analysis_display_widget.disable_cancel_button.assert_called_once_with()
    gui.analysis_status_var.set.assert_called_once_with("No analysis in progress.")
    gui.state_synchronizer._set_analysis_metadata_defaults.assert_called_once_with()


def test_switching_to_the_analysis_builds_the_main_frame_when_missing():
    gui = _make_gui(is_live_session_active=False)
    notebook, gui.notebook = gui.notebook, None
    gui.project_initializer.create_main_control_frame.side_effect = lambda: setattr(
        gui, "notebook", notebook
    )

    AnalysisViewController(gui).switch_to_analysis_view()

    assert gui.canvas_view_mode == "analysis"
    notebook.select.assert_called_once_with(gui.analysis_tab_frame)


def test_switching_without_a_notebook_changes_nothing():
    gui = _make_gui(is_live_session_active=False)
    gui.notebook = None
    controller = AnalysisViewController(gui)

    controller.switch_to_analysis_view()
    gui.canvas_view_mode = "analysis"
    controller.switch_to_zones_view()

    assert gui.canvas_view_mode == "analysis"


@pytest.mark.parametrize(
    ("report", "controller_mode", "expected"),
    [
        ({"mode": ProcessingMode.SINGLE_SUBJECT}, ProcessingMode.MULTI_TRACK, True),
        (SimpleNamespace(mode=ProcessingMode.MULTI_TRACK), ProcessingMode.SINGLE_SUBJECT, False),
        (None, ProcessingMode.SINGLE_SUBJECT, True),
    ],
)
def test_the_overlay_uses_the_reports_mode_before_the_controllers(
    report, controller_mode, expected
):
    gui = _make_gui(is_live_session_active=False)
    gui.controller._active_processing_mode = controller_mode
    gui.overlay_class_roles = {0: "subject"}

    AnalysisViewController(gui).update_detection_overlay([(1, 2, 3, 4)], report)

    gui.canvas_manager.renderer.update_overlay.assert_called_once_with(
        [(1, 2, 3, 4)], expected, class_roles={0: "subject"}, class_names=None
    )


def test_the_overlay_keeps_the_detectors_empty_role_map():
    """``{}`` is the legacy map (7.2 colours); only ``None`` falls back to the UI's."""
    gui = _make_gui(is_live_session_active=False)
    gui.overlay_class_roles = {0: "subject"}

    AnalysisViewController(gui).update_detection_overlay([], None, class_roles={})

    assert gui.canvas_manager.renderer.update_overlay.call_args.kwargs["class_roles"] == {}


def test_single_subject_mode_locks_the_selector_and_multi_track_reopens_it():
    gui = _make_gui(is_live_session_active=False)
    gui.widget_factory.build_track_options.return_value = ["All", "4"]
    controller = AnalysisViewController(gui)
    selector = gui.analysis_display_widget.track_selector_widget
    single = cast(Any, SimpleNamespace(mode=ProcessingMode.SINGLE_SUBJECT))
    multi = cast(Any, SimpleNamespace(mode=ProcessingMode.MULTI_TRACK))

    controller.update_processing_mode(single)
    selector.configure.assert_called_once_with(state="disabled")
    gui.state_synchronizer._update_track_options.assert_called_once_with(["All"])

    controller.update_processing_mode(multi)
    selector.configure.assert_called_with(state="readonly")
    gui.state_synchronizer._update_track_options.assert_called_with(["All", "4"])


def test_track_options_ignore_detections_without_an_id():
    controller = AnalysisViewController(_make_gui(is_live_session_active=False))

    options = controller.build_track_options(
        [(0, 0, 1, 1, 0.9), (0, 0, 1, 1, 0.9, None), (0, 0, 1, 1, 0.9, 7), (0, 0, 1, 1, 0.8, 7)]
    )

    assert options == ["All", "7"]


def test_single_video_buttons_do_not_survive_into_a_project():
    gui = _make_gui(is_live_session_active=False)
    start, new = Mock(), Mock()
    new.winfo_exists.return_value = False  # already destroyed with its frame
    gui.start_single_analysis_btn, gui.new_single_video_btn = start, new
    gui.zone_controls = Mock()

    AnalysisViewController(gui).cleanup_single_analysis_button()

    start.destroy.assert_called_once_with()
    new.destroy.assert_not_called()
    assert gui.start_single_analysis_btn is None
    assert gui.new_single_video_btn is None
    gui.zone_controls.hide_single_analysis_options.assert_called_once_with()


def test_the_end_of_a_run_removes_the_window_badge():
    gui = _make_gui(is_live_session_active=False)

    AnalysisViewController(gui).stop_analysis_view_mode()

    gui.analysis_display_widget.clear_window_state.assert_called_once_with()
