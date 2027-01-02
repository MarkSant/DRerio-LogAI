"""Tests for ProgressTrackingCoordinator - batch context, lifecycle, and cancellation."""

from __future__ import annotations

import time
from threading import Event, Thread
from typing import Any, cast
from unittest.mock import MagicMock, Mock

import pytest

from zebtrack.coordinators.progress_tracking_coordinator import ProgressTrackingCoordinator
from zebtrack.coordinators.report_generation_coordinator import ReportGenerationCoordinator
from zebtrack.coordinators.video_processing_coordinator import VideoProcessingCoordinator
from zebtrack.core.video.processing_worker import VideoProcessingError
from zebtrack.ui.event_bus_v2 import UIEvents


@pytest.fixture
def coordinator():
    state_manager = MagicMock()
    settings = MagicMock()
    ui_coordinator = MagicMock()
    cancel_event = Event()
    event_bus = MagicMock()
    root = MagicMock()
    view = MagicMock()

    coord = ProgressTrackingCoordinator(
        state_manager=state_manager,
        settings_obj=settings,
        ui_coordinator=ui_coordinator,
        cancel_event=cancel_event,
        event_bus=event_bus,
        view=view,
        root=root,
    )
    return coord


@pytest.fixture
def headless_coordinator():
    """Coordinator without view/root for pure-logic tests."""
    state_manager = MagicMock()
    settings = MagicMock()
    ui_coordinator = MagicMock()
    cancel_event = Event()
    event_bus = MagicMock()

    coord = ProgressTrackingCoordinator(
        state_manager=state_manager,
        settings_obj=settings,
        ui_coordinator=ui_coordinator,
        cancel_event=cancel_event,
        event_bus=event_bus,
        view=None,
        root=None,
    )
    return coord


# =====================================================================
# Batch Context Management
# =====================================================================


class TestBatchContext:
    def test_is_batch_processing_initially_false(self, coordinator):
        assert coordinator._is_batch_processing() is False

    def test_init_batch_context(self, coordinator):
        coordinator._init_batch_context(5)
        assert coordinator._is_batch_processing() is True
        assert coordinator._batch_context["total"] == 5
        assert coordinator._batch_context["completed"] == 0
        assert coordinator._batch_context["failed"] == 0
        assert coordinator._batch_context["skipped"] == 0

    def test_update_batch_context_completed(self, coordinator):
        coordinator._init_batch_context(3)
        coordinator._update_batch_context(completed=True)
        assert coordinator._batch_context["completed"] == 1

    def test_update_batch_context_failed(self, coordinator):
        coordinator._init_batch_context(3)
        coordinator._update_batch_context(failed=True, error_msg="test error")
        assert coordinator._batch_context["failed"] == 1
        assert "test error" in coordinator._batch_context["errors"]

    def test_update_batch_context_skipped(self, coordinator):
        coordinator._init_batch_context(3)
        coordinator._update_batch_context(skipped=True)
        assert coordinator._batch_context["skipped"] == 1

    def test_update_batch_context_no_context(self, coordinator):
        """Updating when there is no context should be a no-op."""
        coordinator._update_batch_context(completed=True)
        # No error raised

    def test_finalize_batch_context(self, coordinator):
        coordinator._init_batch_context(3)
        coordinator._update_batch_context(completed=True)
        coordinator._update_batch_context(completed=True)
        coordinator._update_batch_context(failed=True, error_msg="oops")
        ctx = coordinator._finalize_batch_context()
        assert ctx is not None
        assert ctx["completed"] == 2
        assert ctx["failed"] == 1
        assert "elapsed" in ctx
        assert coordinator._is_batch_processing() is False

    def test_finalize_batch_context_when_none(self, coordinator):
        ctx = coordinator._finalize_batch_context()
        assert ctx is None

    def test_a_cancelled_batch_does_not_swallow_the_next_run(self, coordinator):
        # A cancelled batch never reaches its last video; its context used to
        # stay open, and the next run was read as part of it (A2-13 review).
        coordinator._init_batch_context(3)

        coordinator.cancel_processing()

        assert coordinator._is_batch_processing() is False

    def test_a_fatal_error_closes_the_batch_it_stopped(self, coordinator):
        coordinator._init_batch_context(3)

        coordinator._on_processing_fatal_error({"error": "boom", "video_path": "a.mp4"})

        assert coordinator._is_batch_processing() is False


# =====================================================================
# Active Processing Count
# =====================================================================


class TestActiveProcessingCount:
    def test_aquarium_count_for_task_none(self):
        assert ProgressTrackingCoordinator._aquarium_count_for_task(None) == 1

    def test_aquarium_count_for_task_non_multi(self):
        task = {"is_multi_aquarium": False}
        assert ProgressTrackingCoordinator._aquarium_count_for_task(task) == 1

    def test_aquarium_count_for_task_multi_with_aquariums(self):
        task = {
            "is_multi_aquarium": True,
            "zone_data": {"aquariums": [1, 2, 3]},
        }
        assert ProgressTrackingCoordinator._aquarium_count_for_task(task) == 3

    def test_aquarium_count_for_task_multi_empty_aquariums(self):
        task = {"is_multi_aquarium": True, "zone_data": {"aquariums": []}}
        assert ProgressTrackingCoordinator._aquarium_count_for_task(task) == 1

    def test_current_task_empty_batch(self, coordinator):
        assert coordinator._current_task() is None

    def test_current_task_with_videos(self, coordinator):
        coordinator._batch_videos = [{"path": "a.mp4"}, {"path": "b.mp4"}]
        coordinator._current_video_idx = 1
        assert coordinator._current_task() == {"path": "b.mp4"}

    def test_emit_processing_count_event(self, coordinator):
        coordinator._emit_processing_count_event(5)
        coordinator.event_bus.publish.assert_called_once()

    def test_publish_active_processing_count(self, coordinator):
        coordinator._publish_active_processing_count(3)
        coordinator.state_manager.update_processing_state.assert_called_once()
        coordinator.event_bus.publish.assert_called_once()

    def test_refresh_active_processing_count(self, coordinator):
        coordinator._batch_videos = [
            {"is_multi_aquarium": True, "zone_data": {"aquariums": [1, 2]}}
        ]
        coordinator._current_video_idx = 0
        coordinator._refresh_active_processing_count()
        coordinator.state_manager.update_processing_state.assert_called_once()


# =====================================================================
# Processing Lifecycle
# =====================================================================


class TestProcessingLifecycle:
    def test_on_processing_started(self, coordinator):
        coordinator._on_processing_started("/path/to/video.mp4")
        coordinator.state_manager.update_processing_state.assert_called_once()
        coordinator.root.after.assert_called_once()

    def test_on_processing_started_headless(self, headless_coordinator):
        headless_coordinator._on_processing_started("/path/to/video.mp4")
        headless_coordinator.state_manager.update_processing_state.assert_called_once()

    def test_on_processing_error_batch(self, coordinator):
        coordinator._init_batch_context(3)
        coordinator._on_processing_error({"error": "some error", "video_path": "v.mp4"})
        assert coordinator._batch_context["failed"] == 1
        assert coordinator._batch_context["errors"] == ["v.mp4: some error"]

    def test_on_processing_error_single(self, coordinator):
        coordinator._on_processing_error({"error": "some error", "video_path": "v.mp4"})
        coordinator.event_bus.publish.assert_called_once()

    def test_on_processing_error_no_video(self, coordinator):
        coordinator._on_processing_error({"error": "err"})
        coordinator.event_bus.publish.assert_called()

    def test_on_processing_fatal_error(self, coordinator):
        coordinator._on_processing_fatal_error({"error": "fatal!", "video_path": "v.mp4"})
        coordinator.state_manager.update_processing_state.assert_called()
        coordinator.root.after.assert_called()
        coordinator.event_bus.publish.assert_called()

    def test_on_processing_progress_updates_state(self, coordinator):
        coordinator._on_processing_progress(
            {
                "total_frames": 100,
                "processed_frames": 50,
                "detected_frames": 10,
            }
        )
        coordinator.state_manager.update_processing_state.assert_called()

    def test_on_processing_progress_video_switch(self, coordinator):
        coordinator._batch_videos = [{"path": "a.mp4"}, {"path": "b.mp4"}]
        coordinator._current_video_idx = 0
        coordinator._on_processing_progress(
            {
                "total_frames": 100,
                "processed_frames": 50,
                "idx": 1,
            }
        )
        assert coordinator._current_video_idx == 1

    def test_on_processing_progress_zero_total(self, coordinator):
        """Zero total frames should not trigger UI update."""
        coordinator._on_processing_progress(
            {
                "total_frames": 0,
                "processed_frames": 0,
            }
        )
        # state is still updated
        coordinator.state_manager.update_processing_state.assert_called()

    def test_on_frame_processed_no_view(self, headless_coordinator):
        """No view = no-op."""
        headless_coordinator._on_frame_processed({"frame": "data", "detections": []})
        # No error raised

    def test_on_frame_processed_no_frame(self, coordinator):
        """frame=None should not schedule update."""
        coordinator._on_frame_processed({"frame": None, "detections": []})
        coordinator.root.after.assert_not_called()

    def test_on_frame_processed_with_frame(self, coordinator):
        coordinator._on_frame_processed(
            {
                "frame": MagicMock(),
                "detections": [{"class": 0}],
                "frame_number": 42,
            }
        )
        coordinator.root.after.assert_called_once()

    def test_update_frame_display_no_view(self, headless_coordinator):
        headless_coordinator._update_frame_display(None, [])

    def test_update_frame_display_with_canvas(self, coordinator):
        frame = MagicMock()
        coordinator._update_frame_display(frame, [{"class": 0}])
        coordinator.view.canvas_manager.update_video_frame.assert_called_once_with(
            frame, [{"class": 0}], class_roles=None
        )

    def test_worker_roles_reach_the_canvas(self, coordinator):
        """The map the worker's detector resolved is drawn with (#645)."""
        frame = MagicMock()
        coordinator._on_frame_processed(
            {"frame": frame, "detections": [], "class_roles": {2: "subject"}}
        )
        coordinator.root.after.call_args[0][1]()
        coordinator.view.canvas_manager.update_video_frame.assert_called_once_with(
            frame, [], class_roles={2: "subject"}
        )

    def test_without_worker_roles_the_canvas_gets_none(self, coordinator):
        frame = MagicMock()
        coordinator._on_frame_processed({"frame": frame, "detections": []})
        coordinator.root.after.call_args[0][1]()
        coordinator.view.canvas_manager.update_video_frame.assert_called_once_with(
            frame, [], class_roles=None
        )


# =====================================================================
# Processing Completion
# =====================================================================


class TestProcessingComplete:
    def test_single_video_success(self, coordinator):
        coordinator._on_processing_complete(
            {
                "videos_to_process": [{"path": "v.mp4"}],
                "success": True,
                "output_dir": "/out",
            }
        )
        coordinator.state_manager.update_processing_state.assert_called()
        # Should publish info + refresh
        assert coordinator.event_bus.publish.call_count >= 2

    def test_single_video_failure(self, coordinator):
        coordinator._on_processing_complete(
            {
                "videos_to_process": [{"path": "v.mp4"}],
                "success": False,
                "output_dir": "/out",
            }
        )
        coordinator.state_manager.update_processing_state.assert_called()

    def test_batch_completion_triggers_summary(self, coordinator):
        coordinator._init_batch_context(1)
        coordinator._on_processing_complete(
            {
                "videos_to_process": [{"path": "v.mp4"}],
                "success": True,
            }
        )
        # Batch context finalized
        assert coordinator._batch_context is None

    @staticmethod
    def _messages(coordinator, event_type):
        events = [call.args[0] for call in coordinator.event_bus.publish.call_args_list]
        return [event.data for event in events if event.type is event_type]

    def test_one_worker_run_closes_a_batch_of_several_videos(self, coordinator):
        """One worker runs the whole batch and completes ONCE, whatever its size.

        The summary used to wait for one completion per video: with two or more it
        never came, and the open context silenced the next single run.
        """
        coordinator._init_batch_context(3)
        coordinator._on_processing_error({"error": "broken file"})

        coordinator._on_processing_complete({"videos_to_process": [{}, {}, {}], "success": True})

        assert coordinator._is_batch_processing() is False
        (summary,) = self._messages(coordinator, UIEvents.UI_SHOW_WARNING)
        assert "Finished: 2" in summary.message
        assert "Failures: 1" in summary.message
        assert "broken file" in summary.message

    def test_a_cancelled_batch_closes_without_a_summary(self, coordinator):
        coordinator._init_batch_context(3)

        coordinator._on_processing_complete({"videos_to_process": [{}, {}, {}], "success": False})

        assert coordinator._is_batch_processing() is False
        assert self._messages(coordinator, UIEvents.UI_SHOW_WARNING) == []
        assert self._messages(coordinator, UIEvents.UI_SHOW_INFO) == []

    def test_the_delayed_stop_leaves_a_run_started_meanwhile_alone(self, coordinator):
        """The view closes 500 ms after the end; a new run may already be on screen."""
        coordinator._finalize_progress_and_stop()
        ((_delay, delayed_stop), _kwargs) = coordinator.root.after.call_args
        coordinator.state_manager.get_processing_state.return_value.is_processing = True

        delayed_stop()

        coordinator.ui_coordinator.update_view.assert_not_called()

    def test_the_delayed_stop_closes_the_view_of_a_finished_run(self, coordinator):
        coordinator._finalize_progress_and_stop()
        ((_delay, delayed_stop), _kwargs) = coordinator.root.after.call_args
        coordinator.state_manager.get_processing_state.return_value.is_processing = False

        delayed_stop()

        coordinator.ui_coordinator.update_view.assert_called_once_with(
            coordinator.view, "stop_analysis_view_mode"
        )

    def test_on_completed_callback(self, coordinator):
        cb = Mock()
        coordinator._on_processing_complete(
            {
                "success": True,
                "on_completed_callback": cb,
            }
        )
        cb.assert_called_once()

    def test_on_completed_callback_error(self, coordinator):
        cb = Mock(side_effect=RuntimeError("oops"))
        coordinator._on_processing_complete(
            {
                "success": True,
                "on_completed_callback": cb,
            }
        )
        # Should not raise, just log

    def test_finalize_progress_and_stop(self, coordinator):
        coordinator._finalize_progress_and_stop()
        coordinator.ui_coordinator.update_progress.assert_called_once()
        coordinator.root.after.assert_called_once()

    def test_update_ui_for_processing_stop(self, coordinator):
        coordinator._update_ui_for_processing_stop()
        coordinator.ui_coordinator.hide_progress_bar.assert_called_once()

    def test_update_ui_for_processing_stop_no_view(self, headless_coordinator):
        headless_coordinator._update_ui_for_processing_stop()
        # No error


# =====================================================================
# Batch Summary
# =====================================================================


class TestBatchSummary:
    def test_show_batch_summary_none(self, coordinator):
        coordinator._show_batch_summary(None)
        coordinator.event_bus.publish.assert_not_called()

    def test_show_batch_summary_success_only(self, coordinator):
        ctx = {
            "completed": 3,
            "failed": 0,
            "skipped": 0,
            "elapsed": 10.5,
            "errors": [],
        }
        coordinator._show_batch_summary(ctx)
        coordinator.event_bus.publish.assert_called_once()

    def test_show_batch_summary_with_failures(self, coordinator):
        ctx = {
            "completed": 2,
            "failed": 1,
            "skipped": 1,
            "elapsed": 20.0,
            "errors": ["error 1", "error 2"],
        }
        coordinator._show_batch_summary(ctx)
        coordinator.event_bus.publish.assert_called_once()

    def test_show_batch_summary_many_errors(self, coordinator):
        ctx = {
            "completed": 0,
            "failed": 10,
            "skipped": 0,
            "elapsed": 60.0,
            "errors": [f"error {i}" for i in range(10)],
        }
        coordinator._show_batch_summary(ctx)
        coordinator.event_bus.publish.assert_called_once()


# =====================================================================
# Cancellation
# =====================================================================


class TestCancellation:
    def test_cancel_processing(self, coordinator):
        coordinator.cancel_processing()
        assert coordinator.cancel_event.is_set()
        coordinator.state_manager.update_processing_state.assert_called()

    def test_cancel_processing_with_worker(self, coordinator):
        """The worker must be cancelled through the API it actually has.

        ``spec=ProcessingWorker`` is the whole point: this used to assert
        ``worker.stop()``, which a bare MagicMock happily accepts because it
        auto-creates every attribute. Production ``ProcessingWorker`` has no
        ``stop`` — only ``cancel`` — so the ``hasattr(worker, "stop")`` guard in
        ``cancel_processing`` skipped the call on every real run while the test
        stayed green. A spec'd double raises AttributeError instead.
        """
        from zebtrack.core.video.processing_worker import ProcessingWorker

        vpc = MagicMock()
        vpc.processing_worker = MagicMock(spec=ProcessingWorker)
        coordinator._video_processing_coordinator = vpc

        coordinator.cancel_processing()
        coordinator._cancel_thread.join(5)

        vpc.processing_worker.cancel.assert_called_once()
        _args, kwargs = vpc.processing_worker.cancel.call_args
        assert kwargs.get("timeout") == coordinator.WORKER_CANCEL_TIMEOUT_S, (
            "the wait for the worker must stay bounded"
        )

    def test_cancel_does_not_wait_for_the_worker_on_the_calling_thread(self, coordinator):
        """A6-11: the Cancel button must not freeze Tk while the worker winds down."""
        import threading

        from zebtrack.core.video.processing_worker import ProcessingWorker

        release = threading.Event()
        waited_on: list = []

        def slow_cancel(timeout=None):
            waited_on.append(threading.current_thread())
            release.wait(5)
            return True

        vpc = MagicMock()
        vpc.processing_worker = MagicMock(spec=ProcessingWorker)
        vpc.processing_worker.cancel.side_effect = slow_cancel
        coordinator._video_processing_coordinator = vpc

        coordinator.cancel_processing()  # returns while the worker is still "busy"

        assert coordinator.cancel_event.is_set()
        coordinator.state_manager.update_processing_state.assert_called_with(
            source="processing_coordinator.cancel_processing",
            cancel_requested=True,
        )
        assert coordinator._cancel_thread.daemon is True
        release.set()
        coordinator._cancel_thread.join(5)
        assert waited_on == [coordinator._cancel_thread]
        assert waited_on[0] is not threading.main_thread()

    def test_cancel_processing_survives_worker_without_cancel(self, coordinator):
        """A worker double lacking the API must degrade, not raise."""
        vpc = MagicMock()
        vpc.processing_worker = object()
        coordinator._video_processing_coordinator = vpc

        coordinator.cancel_processing()

        assert coordinator.cancel_event.is_set()

    def test_update_ui_for_cancel(self, coordinator):
        coordinator._update_ui_for_cancel()
        coordinator.ui_coordinator.set_status.assert_called_once()

    def test_update_ui_for_cancel_no_view(self, headless_coordinator):
        headless_coordinator._update_ui_for_cancel()
        # No error


# =====================================================================
# Progress Callback Factory
# =====================================================================


class TestMakeProgressCallback:
    def test_make_progress_callback_returns_callable(self, coordinator):
        cb = coordinator.make_progress_callback(100, video_name="test.mp4")
        assert callable(cb)

    def test_progress_callback_zero_total(self, coordinator):
        cb = coordinator.make_progress_callback(0, video_name="test.mp4")
        cb(0, 0)  # Should return early without error

    def test_progress_callback_updates(self, coordinator):
        cb = coordinator.make_progress_callback(
            100, video_name="test.mp4", start_time=time.time() - 10
        )
        cb(50, 10)
        coordinator.state_manager.update_processing_state.assert_called()


# =====================================================================
# UI Update Methods
# =====================================================================


class TestUIUpdates:
    def test_update_ui_progress(self, coordinator):
        coordinator._update_ui_progress(0.5, 50, 100, 10)
        coordinator.ui_coordinator.update_progress.assert_called_once()
        coordinator.ui_coordinator.set_status.assert_called_once()

    def test_update_ui_progress_no_view(self, headless_coordinator):
        headless_coordinator._update_ui_progress(0.5, 50, 100, 10)
        # No error

    def test_update_ui_for_processing_start(self, coordinator):
        coordinator._update_ui_for_processing_start("video.mp4")
        coordinator.ui_coordinator.set_status.assert_called()

    def test_update_ui_for_processing_start_already_active(self, coordinator):
        coordinator.view.analysis_active = True
        coordinator._update_ui_for_processing_start("video.mp4", "/path/video.mp4")
        coordinator.ui_coordinator.set_status.assert_called()

    def test_update_ui_for_processing_start_no_view(self, headless_coordinator):
        headless_coordinator._update_ui_for_processing_start("video.mp4")
        # No error


# =====================================================================
# Metadata Publishing
# =====================================================================


class TestPublishAnalysisMetadata:
    def test_no_video_path(self, coordinator):
        coordinator._publish_analysis_metadata_for_video(None)
        # Early return, no publish

    def test_no_project_manager(self, coordinator):
        coordinator._video_processing_coordinator = None
        coordinator._publish_analysis_metadata_for_video("/path/video.mp4")
        # Early return

    def test_with_entry_metadata(self, coordinator):
        vpc = MagicMock()
        vpc.project_manager.find_video_entry.return_value = {
            "metadata": {"group": "A", "day": "1"},
        }
        vpc.project_manager.project_data = {}
        coordinator._video_processing_coordinator = vpc
        coordinator._publish_analysis_metadata_for_video("/path/video.mp4")
        coordinator.event_bus.publish.assert_called()

    def test_fallback_to_project_data(self, coordinator):
        vpc = MagicMock()
        vpc.project_manager.find_video_entry.return_value = {"metadata": {}}
        vpc.project_manager.project_data = {
            "last_selected_group": "GroupB",
            "last_selected_day": "3",
            "subjects_per_group": "5",
        }
        coordinator._video_processing_coordinator = vpc
        coordinator._publish_analysis_metadata_for_video("/path/video.mp4")
        coordinator.event_bus.publish.assert_called()

    def test_fallback_to_groups_list(self, coordinator):
        vpc = MagicMock()
        vpc.project_manager.find_video_entry.return_value = {"metadata": {}}
        vpc.project_manager.project_data = {
            "groups": ["Control", "Treatment"],
        }
        coordinator._video_processing_coordinator = vpc
        coordinator._publish_analysis_metadata_for_video("/path/video.mp4")
        coordinator.event_bus.publish.assert_called()

    def test_no_metadata_at_all(self, coordinator):
        vpc = MagicMock()
        vpc.project_manager.find_video_entry.return_value = None
        vpc.project_manager.project_data = {}
        coordinator._video_processing_coordinator = vpc
        coordinator._publish_analysis_metadata_for_video("/path/video.mp4")
        # No publish since combined is empty

    def test_entry_top_level_keys(self, coordinator):
        vpc = MagicMock()
        vpc.project_manager.find_video_entry.return_value = {
            "metadata": {},
            "group": "TopGroup",
            "day": "2",
            "subject": "1",
        }
        vpc.project_manager.project_data = {}
        coordinator._video_processing_coordinator = vpc
        coordinator._publish_analysis_metadata_for_video("/path/video.mp4")
        coordinator.event_bus.publish.assert_called()

    @staticmethod
    def _published(coordinator, entry, project_data):
        vpc = MagicMock()
        vpc.project_manager.find_video_entry.return_value = entry
        vpc.project_manager.project_data = project_data
        coordinator._video_processing_coordinator = vpc
        coordinator._publish_analysis_metadata_for_video("/path/GC1-2.mp4")
        return coordinator.event_bus.publish.call_args.args[0].data.metadata

    def test_the_trial_comes_from_the_pattern_when_not_stored(self, coordinator):
        project = {
            "_wizard_metadata": {"custom_regex_patterns": {"trial_pattern": r"-(\d+)\.\w+$"}}
        }
        entry = {"path": "/path/GC1-2.mp4", "metadata": {"subject": "1"}}

        metadata = self._published(coordinator, entry, project)
        assert (metadata["subject"], metadata["trial"]) == ("1", 2)

    def test_an_unknown_video_has_no_trial(self, coordinator):
        project = {"trials_per_day": 3, "last_selected_group": "GC"}

        metadata = self._published(coordinator, None, project)
        assert metadata == {"group": "GC", "group_display_name": "GC"}

    def test_without_trials_a_stored_trial_is_not_published(self, coordinator):
        entry = {"path": "/path/v.mp4", "metadata": {"subject": "1", "trial": 2}, "trial": 2}

        assert self._published(coordinator, entry, {}) == {"subject": "1"}


# =====================================================================
# Analysis window of the video being shown
# =====================================================================


def test_window_state_is_published_on_the_tk_thread(coordinator):
    from zebtrack.ui import payloads
    from zebtrack.ui.event_bus_v2 import UIEvents

    coordinator._publish_event = MagicMock()
    coordinator._on_window_state(
        {
            "index": 2,
            "experiment_id": "E",
            "aquarium_id": 1,
            "state": "finished",
            "t_s": 9.5,
            "frame": 95,
            "reason": "persist",
            "start_t_s": 2.5,
            "start_frame": 25,
            "on_start_not_met": "empty",
            "on_stop": "mark",
        }
    )

    coordinator._publish_event.assert_not_called()
    delay, publish = coordinator.root.after.call_args.args
    assert delay == 0
    publish()
    coordinator._publish_event.assert_called_once_with(
        UIEvents.ANALYSIS_WINDOW_STATE_CHANGED,
        payloads.AnalysisWindowStatePayload(
            source="video",
            state="finished",
            t_s=9.5,
            frame=95,
            reason="persist",
            start_t_s=2.5,
            start_frame=25,
            on_start_not_met="empty",
            on_stop="mark",
            experiment_id="E",
            aquarium_id=1,
            video_index=2,
        ),
    )


def test_window_state_without_a_root_is_dropped(headless_coordinator):
    headless_coordinator._publish_event = MagicMock()
    headless_coordinator._on_window_state({"state": "waiting_start"})
    headless_coordinator._publish_event.assert_not_called()


@pytest.mark.parametrize(("window", "shown"), [({"window_detected_frames": 0}, 0), ({}, 40)])
def test_the_status_bar_counts_the_detections_of_the_window(headless_coordinator, window, shown):
    coordinator = headless_coordinator
    coordinator.root, coordinator.view = MagicMock(), MagicMock()
    coordinator._publish_event = MagicMock()
    coordinator._update_ui_progress = MagicMock()

    coordinator._on_processing_progress(
        {"total_frames": 100, "processed_frames": 50, "detected_frames": 40, "fraction": 0.5}
        | window
    )
    for call in coordinator.root.after.call_args_list:
        call.args[1]()

    coordinator._update_ui_progress.assert_called_once_with(0.5, 50, 100, shown)


def test_a_run_that_finds_the_view_active_still_drops_the_last_badge(headless_coordinator):
    """It starts within the pause of the previous run: no view start, no stop."""
    coordinator = headless_coordinator
    coordinator.view = MagicMock(analysis_active=True)

    coordinator._update_ui_for_processing_start("v.mp4")

    coordinator.view.analysis_view_controller.start_analysis_view_mode.assert_not_called()
    coordinator.view.analysis_display_widget.clear_window_state.assert_called_once_with()


# =====================================================================
# Batch failures: worker, report, summary and missing trajectory
# =====================================================================


class _Batch:
    """Two videos through the real callbacks, batch context and report coordinator.

    Only the worker process and the contents of a report are faked.
    """

    def __init__(self, progress, tmp_path):
        self.progress = progress
        self.bus = progress.event_bus
        self.tasks = []
        for day in (1, 2):
            # A longitudinal design: both videos have the SAME name.
            folder = tmp_path / f"Dia_{day}"
            folder.mkdir()
            (folder / "3_CoordMovimento_rat.parquet").write_text("rows")
            self.tasks.append(
                {
                    "path": str(folder / "rat.mp4"),
                    "results_dir": str(folder),
                    "experiment_id": "rat",
                }
            )
        project = MagicMock()
        project.project_path = str(tmp_path)
        project.find_video_entry.side_effect = lambda path: {"path": str(path)}

        self.reports = ReportGenerationCoordinator(
            state_manager=MagicMock(),
            project_manager=project,
            settings_obj=MagicMock(),
            event_bus=self.bus,
        )
        self.reports._progress_coordinator = progress
        self.broken_reports: set[str] = set()
        self.broken_summaries: set[str] = set()
        reports = cast(Any, self.reports)
        reports._ensure_analysis_service_ready = MagicMock()
        reports._find_project_roi_names = MagicMock(return_value=None)
        reports._generate_single_video_reports = self._write_report
        reports._process_summary_video = self._write_summary

        videos = VideoProcessingCoordinator(
            state_manager=MagicMock(),
            project_manager=project,
            detector_service=MagicMock(),
            weight_manager=MagicMock(),
            settings_obj=MagicMock(),
            ui_coordinator=MagicMock(),
            ui_state_controller=MagicMock(),
            cancel_event=Event(),
            video_selection_service=MagicMock(),
            video_validation_service=MagicMock(),
            video_classification_service=MagicMock(),
            event_bus=self.bus,
        )
        videos._progress_coordinator = progress
        videos._report_coordinator = self.reports
        self.start(self.tasks)
        self.callbacks = videos.create_processing_callbacks(self.tasks)

    def start(self, tasks):
        self.progress._init_batch_context(len(tasks), [task["path"] for task in tasks])

    def _write_report(self, path):
        if str(path) in self.broken_reports:
            raise PermissionError("the .docx is open in Word")

    def _write_summary(self, video, _expected):
        if video["path"] in self.broken_summaries:
            return "failed", "rat: summary not written", None, False
        return "completed", "rat", "summary.parquet", True

    def complete(self, *indexes):
        for index in indexes:
            self.callbacks.on_video_completed(index, 0, "rat", True)

    def finish(self):
        """End the run and return its summary event (type, message)."""
        self.bus.publish.reset_mock()
        self.callbacks.on_completed(False, "/out", None)
        (summary,) = [
            call.args[0]
            for call in self.bus.publish.call_args_list
            if call.args[0].type in (UIEvents.UI_SHOW_INFO, UIEvents.UI_SHOW_WARNING)
        ]
        return summary.type, summary.data.message

    def warnings(self):
        return [
            call.args[0].data
            for call in self.bus.publish.call_args_list
            if call.args[0].type is UIEvents.UI_SHOW_WARNING
        ]


class TestBatchFailures:
    @pytest.fixture
    def batch(self, coordinator, tmp_path):
        return _Batch(coordinator, tmp_path)

    def test_a_clean_batch_finishes_every_video(self, batch):
        batch.complete(0, 1)

        kind, message = batch.finish()

        assert kind is UIEvents.UI_SHOW_INFO
        assert "Finished: 2" in message
        assert "Failures" not in message

    def test_a_failed_report_is_a_failed_video(self, batch):
        batch.broken_reports = {batch.tasks[1]["path"]}
        batch.complete(0, 1)

        kind, message = batch.finish()

        assert kind is UIEvents.UI_SHOW_WARNING
        assert "Finished: 1" in message
        assert "Failures: 1" in message
        assert "rat.mp4: the .docx is open in Word" in message

    def test_videos_with_the_same_name_are_two_failures(self, batch):
        """``experiment_id`` is not an identity: both days recorded ``rat``."""
        batch.broken_reports = {batch.tasks[0]["path"]}
        batch.callbacks.on_error(VideoProcessingError("codec missing", 1), "rat")
        batch.complete(0)

        _kind, message = batch.finish()

        assert "Finished: 0" in message
        assert "Failures: 2" in message
        assert "rat: codec missing" in message

    def test_worker_and_report_of_one_video_count_once(self, batch):
        """Two aquariums in sequence are two tasks of one video: one may fail in
        the worker and the other in the report."""
        batch.broken_reports = {batch.tasks[1]["path"]}
        batch.complete(0, 1)
        batch.callbacks.on_error(VideoProcessingError("codec missing", 1), "rat_aq2")

        _kind, message = batch.finish()

        assert "Finished: 1" in message
        assert "Failures: 1" in message
        assert "rat.mp4: the .docx is open in Word" in message
        assert "rat_aq2: codec missing" in message

    def test_a_failed_summary_and_report_count_once(self, batch):
        batch.broken_summaries = {batch.tasks[1]["path"]}
        batch.broken_reports = {batch.tasks[1]["path"]}
        batch.complete(0, 1)

        _kind, message = batch.finish()

        assert "Finished: 1" in message
        assert "Failures: 1" in message

    def test_a_failed_summary_alone_is_a_failure(self, batch):
        batch.broken_summaries = {batch.tasks[0]["path"]}
        batch.complete(0, 1)

        _kind, message = batch.finish()

        assert "Finished: 1" in message
        assert "Failures: 1" in message
        assert "rat: summary not written" in message

    def test_a_missing_trajectory_is_a_failure(self, batch, tmp_path):
        (tmp_path / "Dia_2" / "3_CoordMovimento_rat.parquet").unlink()
        batch.complete(0, 1)

        _kind, message = batch.finish()

        assert "Finished: 1" in message
        assert "Failures: 1" in message
        assert "rat: trajectory missing." in message

    def test_a_report_step_that_dies_outside_the_video_loop_is_a_failure(self, batch):
        """No pop-up in the middle of the batch: the summary tells it."""
        cast(Any, batch.reports).generate_parquet_summaries = MagicMock(
            side_effect=RuntimeError("project not saved")
        )
        batch.complete(1)
        assert batch.warnings() == []

        _kind, message = batch.finish()

        assert "Failures: 1" in message
        assert "rat: project not saved" in message

    def test_a_video_with_two_aquarium_tasks_is_one_video(self, batch):
        batch.start([batch.tasks[0], dict(batch.tasks[0])])
        batch.broken_reports = {batch.tasks[0]["path"]}
        batch.complete(0, 0)

        _kind, message = batch.finish()

        assert "Finished: 0" in message
        assert "Failures: 1" in message
        assert message.count("the .docx is open in Word") == 1

    def test_a_report_asked_for_another_video_is_not_the_batchs_failure(self, batch):
        """Asked by hand while the batch runs: the user is told right away."""
        batch.broken_reports = {"elsewhere.mp4"}
        batch.reports.generate_project_reports(["elsewhere.mp4"])

        (warning,) = batch.warnings()
        assert "elsewhere.mp4: the .docx is open in Word" in warning["message"]

        batch.complete(0, 1)
        kind, message = batch.finish()
        assert kind is UIEvents.UI_SHOW_INFO
        assert "Finished: 2" in message

    def test_a_report_failing_after_the_cancel_still_warns(self, batch):
        batch.progress._finalize_batch_context()
        batch.broken_reports = {batch.tasks[0]["path"]}

        batch.complete(0)

        (warning,) = batch.warnings()
        assert "rat.mp4: the .docx is open in Word" in warning["message"]

    @pytest.mark.parametrize(
        "change",
        [
            lambda c: c.record_batch_failure("v.mp4", "report failed"),
            lambda c: c._update_batch_context(failed=True, error_msg="worker failed"),
            lambda c: c._finalize_batch_context(),
            lambda c: c._on_processing_complete({"videos_to_process": [], "success": True}),
        ],
        ids=["report", "worker", "finalize", "complete"],
    )
    def test_the_counters_change_only_under_the_lock(self, coordinator, change):
        """Reports end on one thread while the monitor thread counts worker errors."""
        coordinator._init_batch_context(2)
        before = dict(coordinator._batch_context)
        worker = Thread(target=change, args=(coordinator,), daemon=True)

        with coordinator._batch_lock:
            worker.start()
            worker.join(timeout=0.2)
            assert worker.is_alive()
            assert coordinator._batch_context == before

        worker.join(timeout=5)
        assert not worker.is_alive()
        assert coordinator._batch_context != before
