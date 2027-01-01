"""Tests for StateSynchronizer helpers."""

from types import SimpleNamespace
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
