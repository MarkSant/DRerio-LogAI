"""Tests for StateSynchronizer helpers."""

import tkinter as tk
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

from zebtrack.core.video.processing_mode import ProcessingMode
from zebtrack.ui.components.state_synchronizer import StateSynchronizer


def _make_gui():
    analysis_display_widget = Mock()
    analysis_display_widget.track_selector_var = Mock()
    analysis_display_widget.track_selector_widget = Mock()
    analysis_display_widget.update_track_options = Mock()
    analysis_display_widget.set_social_summary = Mock()
    analysis_display_widget.update_progress_stats = Mock()

    gui = SimpleNamespace(
        analysis_display_widget=analysis_display_widget,
        _available_track_options=(),
        _active_processing_mode=ProcessingMode.MULTI_TRACK,
        _current_detections=[],
        _last_analysis_frame=None,
        _analysis_overlay_image=None,
    )
    return gui


def test_format_time():
    assert StateSynchronizer._format_time(-1) == "-"
    assert StateSynchronizer._format_time(0) == "0s"
    assert StateSynchronizer._format_time(59) == "59s"
    assert StateSynchronizer._format_time(61) == "1m 01s"
    assert StateSynchronizer._format_time(3661) == "1h 01m 01s"


def test_update_track_options_deduplicates():
    gui = _make_gui()
    synchronizer = StateSynchronizer(gui)

    synchronizer._update_track_options(["All", "1", "", "1", "2"])

    assert gui._available_track_options == ("All", "1", "2")
    gui.analysis_display_widget.update_track_options.assert_called_once_with(["All", "1", "2"])


def test_update_processing_stats_updates_percent():
    gui = _make_gui()
    synchronizer = StateSynchronizer(gui)

    synchronizer.update_processing_stats(total_frames=100, current_frame=50)

    gui.analysis_display_widget.update_progress_stats.assert_called_once()
    _, kwargs = gui.analysis_display_widget.update_progress_stats.call_args
    assert kwargs["percent"] == "50.0%"
    assert kwargs["total_frames"] == 100


def test_update_analysis_task_status_formats_batch_progress():
    analysis_display_widget = Mock()
    analysis_display_widget.task_var = Mock()
    gui = SimpleNamespace(analysis_display_widget=analysis_display_widget)
    synchronizer = StateSynchronizer(gui)

    synchronizer.update_analysis_task_status(index=1, total=5, experiment_id="EXP-02", step="")

    analysis_display_widget.task_var.set.assert_called_once_with("Video 2 of 5 — EXP-02")


def test_update_analysis_task_status_allows_live_task_only_message():
    analysis_display_widget = Mock()
    analysis_display_widget.task_var = Mock()
    gui = SimpleNamespace(analysis_display_widget=analysis_display_widget)
    synchronizer = StateSynchronizer(gui)

    synchronizer.update_analysis_task_status(
        experiment_id="LIVE-EXP-01",
        step="Contagem regressiva em andamento",
    )

    analysis_display_widget.task_var.set.assert_called_once_with(
        "LIVE-EXP-01 • Contagem regressiva em andamento"
    )


def test_update_social_summary_formats_and_updates_tracks():
    gui = _make_gui()
    synchronizer = StateSynchronizer(gui)

    stats = {"social_time_percentage": {2: 12.34, 1: 50}}
    synchronizer.update_social_summary(profile="default", stats=stats, tracks=["1", "2"])

    gui.analysis_display_widget.set_social_summary.assert_called_once_with(
        "Social interactions: ID 1: 50.0%, ID 2: 12.3%"
    )
    gui.analysis_display_widget.update_track_options.assert_called_once_with(["All", "1", "2"])


def test_update_social_summary_no_stats():
    gui = _make_gui()
    synchronizer = StateSynchronizer(gui)

    synchronizer.update_social_summary(profile="default", stats=None, tracks=None)

    gui.analysis_display_widget.set_social_summary.assert_called_once_with(
        "Social interactions: the current profile produces no social metrics."
    )


def test_update_social_summary_no_stats_social_profile_waiting_data():
    gui = _make_gui()
    synchronizer = StateSynchronizer(gui)

    synchronizer.update_social_summary(profile="social_interaction", stats=None, tracks=None)

    gui.analysis_display_widget.set_social_summary.assert_called_once_with(
        "Social interactions: waiting for data."
    )


def test_update_processing_mode_single_sets_social_summary_not_applicable():
    gui = _make_gui()
    synchronizer = StateSynchronizer(gui)

    synchronizer.update_processing_mode({"mode": ProcessingMode.SINGLE_SUBJECT})

    gui.analysis_display_widget.set_social_summary.assert_called_once_with(
        "Social interactions: not applicable in single-subject mode."
    )


def test_update_processing_mode_accepts_string_mode_name():
    gui = _make_gui()
    synchronizer = StateSynchronizer(gui)

    synchronizer.update_processing_mode({"mode": "SINGLE_SUBJECT"})

    gui.analysis_display_widget.set_tracking_mode.assert_called_once_with(
        ProcessingMode.SINGLE_SUBJECT.display_name
    )


def test_analysis_metadata_defaults():
    assert StateSynchronizer._analysis_metadata_defaults() == (
        "No Group",
        "No Day",
        "Not reported",
    )


def test_apply_analysis_metadata_strings_updates_widget_vars():
    analysis_display_widget = SimpleNamespace(
        group_var=Mock(),
        day_var=Mock(),
        subject_var=Mock(),
    )
    gui = SimpleNamespace(
        analysis_display_widget=analysis_display_widget,
        analysis_metadata_var=Mock(),
    )
    synchronizer = StateSynchronizer(gui)

    synchronizer._apply_analysis_metadata_strings("G1", "D2", "S3")

    gui.analysis_metadata_var.set.assert_called_once_with("Group: G1 | Day: D2 | Individual: S3")
    analysis_display_widget.group_var.set.assert_called_once_with("Group: G1")
    analysis_display_widget.day_var.set.assert_called_once_with("Day: D2")
    analysis_display_widget.subject_var.set.assert_called_once_with("Individual: S3")


def test_apply_analysis_metadata_strings_falls_back_to_gui_vars():
    gui = SimpleNamespace(
        analysis_display_widget=None,
        analysis_metadata_var=None,
        analysis_group_var=Mock(),
        analysis_day_var=Mock(),
        analysis_subject_var=Mock(),
    )
    synchronizer = StateSynchronizer(gui)

    synchronizer._apply_analysis_metadata_strings("G1", "D2", "S3")

    gui.analysis_group_var.set.assert_called_once_with("Group: G1")
    gui.analysis_day_var.set.assert_called_once_with("Day: D2")
    gui.analysis_subject_var.set.assert_called_once_with("Individual: S3")


def test_update_recording_ui_updates_buttons():
    gui = SimpleNamespace(
        start_rec_btn=Mock(),
        stop_rec_btn=Mock(),
    )
    synchronizer = StateSynchronizer(gui)

    synchronizer._update_recording_ui(True)

    gui.start_rec_btn.config.assert_called_with(state="disabled")
    gui.stop_rec_btn.config.assert_called_with(state="normal")

    gui.start_rec_btn.config.reset_mock()
    gui.stop_rec_btn.config.reset_mock()

    synchronizer._update_recording_ui(False)

    gui.start_rec_btn.config.assert_called_with(state="normal")
    gui.stop_rec_btn.config.assert_called_with(state="disabled")


def test_update_processing_ui_toggles_buttons_and_view_mode():
    analysis_view_controller = Mock()
    gui = SimpleNamespace(
        process_video_btn=Mock(),
        analysis_view_controller=analysis_view_controller,
    )
    synchronizer = StateSynchronizer(gui)

    synchronizer._update_processing_ui(True)

    gui.process_video_btn.config.assert_called_with(state="disabled")
    # start_analysis_view_mode is NOT called here to avoid a race condition:
    # ProgressTrackingCoordinator._update_ui_for_processing_start already calls
    # it synchronously before publishing metadata.  If _update_processing_ui
    # also called it (deferred via root.after), the metadata defaults would
    # overwrite the correct values.
    analysis_view_controller.start_analysis_view_mode.assert_not_called()

    gui.process_video_btn.config.reset_mock()

    synchronizer._update_processing_ui(False)

    gui.process_video_btn.config.assert_called_with(state="normal")
    analysis_view_controller.stop_analysis_view_mode.assert_called_once()


def test_update_processing_ui_preserves_analysis_view_for_live_session_stop():
    analysis_view_controller = Mock()
    state_manager = Mock()
    state_manager.get_processing_state.return_value = SimpleNamespace(is_live_session_active=True)
    gui = SimpleNamespace(
        process_video_btn=Mock(),
        analysis_view_controller=analysis_view_controller,
    )
    synchronizer = StateSynchronizer(gui, state_manager=state_manager)

    synchronizer._update_processing_ui(False)

    gui.process_video_btn.config.assert_called_once_with(state="normal")
    analysis_view_controller.stop_analysis_view_mode.assert_not_called()


def test_update_arduino_ui_delegates_to_dashboard():
    dashboard = Mock()
    gui = SimpleNamespace(arduino_dashboard_widget=dashboard)
    synchronizer = StateSynchronizer(gui)

    synchronizer._update_arduino_ui(True)

    dashboard.update_status.assert_called_once_with(True, None)


def test_the_trial_joins_the_line_only_when_there_is_one():
    widget = SimpleNamespace(group_var=Mock(), day_var=Mock(), subject_var=Mock(), set_trial=Mock())
    gui = SimpleNamespace(analysis_display_widget=widget, analysis_metadata_var=Mock())
    synchronizer = StateSynchronizer(gui)

    synchronizer._apply_analysis_metadata_strings("G1", "D2", "S3", 2)
    gui.analysis_metadata_var.set.assert_called_with(
        "Group: G1 | Day: D2 | Individual: S3 | Trial: 2"
    )
    widget.set_trial.assert_called_with(2)

    synchronizer._apply_analysis_metadata_strings("G1", "D2", "S3")
    gui.analysis_metadata_var.set.assert_called_with("Group: G1 | Day: D2 | Individual: S3")
    widget.set_trial.assert_called_with(None)


def _mode_gui(project_data, *, live):
    gui = _make_gui()
    gui.analysis_metadata_var = Mock()
    entry = {"path": "GC1-1.mp4", "metadata": {"group": "GC", "day": 1, "subject": 1}, "trial": 1}
    gui.controller = SimpleNamespace(
        project_manager=SimpleNamespace(
            get_active_zone_video=lambda: "GC1-1.mp4",
            find_video_entry=lambda path: entry,
            project_data=project_data,
        ),
        state_manager=SimpleNamespace(
            get_processing_state=lambda: SimpleNamespace(is_live_session_active=live)
        ),
    )
    return gui


def test_the_mode_update_keeps_the_trial_of_the_active_video():
    gui = _mode_gui({"trials_per_day": 3}, live=False)

    StateSynchronizer(gui).update_processing_mode({"mode": "SINGLE_SUBJECT"})

    gui.analysis_metadata_var.set.assert_called_once_with(
        "Group: GC | Day: 1 | Individual: 1 | Trial: 1"
    )


def test_the_mode_update_shows_no_trial_in_a_project_without_trials():
    gui = _mode_gui({}, live=False)

    StateSynchronizer(gui).update_processing_mode({"mode": "SINGLE_SUBJECT"})

    gui.analysis_metadata_var.set.assert_called_once_with("Group: GC | Day: 1 | Individual: 1")


def test_the_mode_update_of_a_live_session_keeps_the_published_trial():
    """The active video is trial 1; the session being recorded published trial 2."""
    gui = _mode_gui({"trials_per_day": 3}, live=True)
    synchronizer = StateSynchronizer(gui)
    synchronizer._apply_analysis_metadata_strings("GC", "1", "1", 2)

    synchronizer.update_processing_mode({"mode": "SINGLE_SUBJECT"})

    gui.analysis_metadata_var.set.assert_called_with(
        "Group: GC | Day: 1 | Individual: 1 | Trial: 2"
    )


class _StateManager:
    """Keeps the observers the synchronizer registers."""

    def __init__(self, *, live: bool = False):
        self.observers: dict[str, Any] = {}
        self._live = live

    def subscribe(self, category, callback):
        self.observers[category.name] = callback

    def get_processing_state(self):
        return SimpleNamespace(is_live_session_active=self._live)


def _observed_gui(**extra):
    """A GUI whose ``root.after`` queue runs only when the test drains it."""
    queue = []
    gui = SimpleNamespace(
        root=SimpleNamespace(after=lambda _delay, fn, *args: queue.append((fn, args))),
        start_rec_btn=Mock(),
        stop_rec_btn=Mock(),
        process_video_btn=Mock(),
        arduino_dashboard_widget=Mock(),
        status_frame=None,
        analysis_view_controller=Mock(),
        **extra,
    )

    def drain():
        while queue:
            fn, args = queue.pop(0)
            fn(*args)

    return gui, queue, drain


def _observed(*, live: bool = False):
    gui, queue, drain = _observed_gui()
    state_manager = _StateManager(live=live)
    StateSynchronizer(gui, state_manager=state_manager).subscribe_to_state_changes()
    return gui, state_manager.observers, queue, drain


def test_recording_state_swaps_the_buttons_on_the_tk_thread():
    gui, observers, queue, drain = _observed()

    observers["RECORDING"](None, "is_recording", False, True)
    gui.start_rec_btn.config.assert_not_called()  # observers run on a thread pool
    assert len(queue) == 1
    drain()
    gui.start_rec_btn.config.assert_called_once_with(state="disabled")
    gui.stop_rec_btn.config.assert_called_once_with(state="normal")

    observers["RECORDING"](None, "is_recording", True, False)
    drain()
    gui.start_rec_btn.config.assert_called_with(state="normal")
    gui.stop_rec_btn.config.assert_called_with(state="disabled")


def test_arduino_state_reaches_the_dashboard():
    gui, observers, _queue, drain = _observed()

    observers["RECORDING"](None, "arduino_connected", False, True)
    drain()

    gui.arduino_dashboard_widget.update_status.assert_called_once_with(True, None)


def test_the_end_of_processing_reenables_the_button_and_closes_the_view():
    gui, observers, _queue, drain = _observed()

    observers["PROCESSING"](None, "is_processing", False, True)
    drain()
    gui.process_video_btn.config.assert_called_once_with(state="disabled")
    gui.analysis_view_controller.stop_analysis_view_mode.assert_not_called()

    observers["PROCESSING"](None, "is_processing", True, False)
    drain()
    gui.process_video_btn.config.assert_called_with(state="normal")
    gui.analysis_view_controller.stop_analysis_view_mode.assert_called_once_with()


def test_the_end_of_processing_keeps_the_view_of_a_live_session():
    gui, observers, _queue, drain = _observed(live=True)

    observers["PROCESSING"](None, "is_processing", True, False)
    drain()

    gui.process_video_btn.config.assert_called_once_with(state="normal")
    gui.analysis_view_controller.stop_analysis_view_mode.assert_not_called()


def test_other_state_keys_schedule_nothing():
    _gui, observers, queue, _drain = _observed()

    for category in ("RECORDING", "PROCESSING", "DETECTOR", "PROJECT"):
        observers[category](None, "some_other_key", 0, 1)

    assert queue == []


def test_closing_the_project_destroys_the_status_frame():
    gui, observers, _queue, drain = _observed()
    frame = gui.status_frame = Mock()

    observers["PROJECT"](None, "project_path", None, "C:/p")
    drain()
    frame.destroy.assert_not_called()

    observers["PROJECT"](None, "project_path", "C:/p", None)
    drain()
    frame.destroy.assert_called_once_with()
    assert gui.status_frame is None


def test_destroying_the_notebook_drops_the_dead_overview_widget():
    """The overview lives inside the notebook: a refresh after the close would
    write on a destroyed widget, and its readers all guard with ``None``."""
    notebook, controls = Mock(), Mock()
    gui = SimpleNamespace(
        root=Mock(),
        notebook=notebook,
        main_controls_frame=controls,
        external_trigger_notice_var=Mock(),
        _overview_refresh_job="job",
        status_frame=None,
        project_overview_widget=Mock(),
        _project_status_containers={"total": Mock()},
        _last_overview_counts={"total": 3},
    )

    StateSynchronizer(gui)._destroy_notebook_and_main_controls()

    notebook.destroy.assert_called_once_with()
    controls.destroy.assert_called_once_with()
    gui.root.after_cancel.assert_called_once_with("job")
    assert gui.project_overview_widget is None
    assert gui._project_status_containers == {}
    assert gui._last_overview_counts == {}


def test_a_status_message_leaves_the_overview_alone():
    overview = object()
    gui = SimpleNamespace(analysis_status_var=Mock(), project_overview_widget=overview)

    StateSynchronizer(gui).update_status("Camera reconnected")

    gui.analysis_status_var.set.assert_called_once_with("Camera reconnected")
    assert gui.project_overview_widget is overview


def test_task_status_clamps_the_progress_and_shows_the_given_design():
    widget = Mock()
    gui = SimpleNamespace(analysis_display_widget=widget, analysis_metadata_var=Mock())

    StateSynchronizer(gui).update_analysis_task_status(
        step="step: Saving", progress_fraction=1.7, group="CBD", day="2", subject=""
    )

    widget.task_var.set.assert_called_once_with("• Saving")
    widget.update_progress.assert_called_once_with(1.0)
    widget.group_var.set.assert_called_once_with("Group: CBD")
    widget.subject_var.set.assert_called_once_with("Individual: Not reported")


class _Var:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def test_single_video_state_shares_the_zone_controls_variables():
    controls = SimpleNamespace(
        show_single_analysis_options=Mock(),
        analysis_interval_var=_Var(),
        display_interval_var=_Var(),
        stabilization_frames_var=_Var(),
    )
    gui = SimpleNamespace(
        zone_controls=controls,
        analysis_interval_var=_Var("7"),
        display_interval_var=_Var("8"),
        stabilization_frames_var=_Var("9"),
    )

    StateSynchronizer(gui).prepare_single_video_ui_state({"analysis_interval_frames": 3})

    controls.show_single_analysis_options.assert_called_once_with()
    assert gui.analysis_interval_var is controls.analysis_interval_var
    assert controls.analysis_interval_var.get() == "3"  # the configuration wins
    assert controls.display_interval_var.get() == "8"  # absent: what was on screen
    assert controls.stabilization_frames_var.get() == "9"


def test_the_worker_rate_gives_the_remaining_time():
    """200 of 1000 frames seen, 20 analysed at 2/s: 10 s spent, 80 analyses to go."""
    gui = _make_gui()

    StateSynchronizer(gui).update_processing_stats(
        total_frames=1000, frame=200, processed_frames=20, fps=2.0
    )

    kwargs = gui.analysis_display_widget.update_progress_stats.call_args.kwargs
    assert (kwargs["elapsed"], kwargs["eta"], kwargs["percent"]) == ("10s", "40s", "20.0%")
    gui.analysis_display_widget.update_progress.assert_called_once_with(0.2)


def test_the_start_time_gives_the_remaining_time(monkeypatch):
    monkeypatch.setattr("time.time", lambda: 130.0)
    gui = _make_gui()

    StateSynchronizer(gui).update_processing_stats(
        total_frames=400, current_frame=100, start_time=100.0
    )

    kwargs = gui.analysis_display_widget.update_progress_stats.call_args.kwargs
    assert (kwargs["elapsed"], kwargs["eta"]) == ("30s", "1m 30s")


def test_live_counters_without_a_total_leave_the_progress_alone():
    gui = _make_gui()

    StateSynchronizer(gui).update_processing_stats(processed_frames=12, detected_frames=9)

    kwargs = gui.analysis_display_widget.update_progress_stats.call_args.kwargs
    assert (kwargs["processed_frames"], kwargs["detected_frames"]) == (12, 9)
    assert kwargs["percent"] is None
    gui.analysis_display_widget.update_progress.assert_not_called()


def test_resetting_the_tab_survives_widgets_tk_already_destroyed():
    dead = Mock()
    dead.winfo_exists.side_effect = tk.TclError("gone")
    display = Mock()
    gui = SimpleNamespace(
        root=Mock(),
        analysis_display_widget=display,
        _analysis_overlay_image=object(),
        hide_progress_bar=Mock(side_effect=tk.TclError("gone")),
        analysis_status_var=Mock(),
        analysis_task_var=Mock(),
        video_display=None,
        viz_frame=dead,
        zone_tab_frame=dead,
        notebook=None,
        main_controls_frame=None,
        status_frame=dead,
        analysis_tab_frame=display,
        _project_status_containers={},
        _last_overview_counts={},
    )

    StateSynchronizer(gui).reset_analysis_widgets()

    display.clear_video_display.assert_called_once_with()
    display.reset_to_defaults.assert_called_once_with()
    gui.analysis_status_var.set.assert_called_once_with("No analysis in progress.")
    assert gui._analysis_overlay_image is None
    assert gui.viz_frame is None
    assert gui.status_frame is None
    assert gui.analysis_tab_frame is None


def test_the_counters_shown_are_the_analysis_windows():
    """0 before START is a count, not a missing value; the ETA keeps the real one."""
    gui = _make_gui()

    StateSynchronizer(gui).update_processing_stats(
        total_frames=1000,
        frame=200,
        processed_frames=20,
        detected_frames=15,
        window_processed_frames=0,
        window_detected_frames=0,
        fps=2.0,
    )

    kwargs = gui.analysis_display_widget.update_progress_stats.call_args.kwargs
    assert (kwargs["processed_frames"], kwargs["detected_frames"]) == (0, 0)
    assert (kwargs["percent"], kwargs["eta"]) == ("20.0%", "40s")
