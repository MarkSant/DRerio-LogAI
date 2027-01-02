"""Tests for LiveCameraSessionCoordinator.

Focuses on the live camera session lifecycle and configuration.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest

from tests.helpers.fake_backends import stop_session_that_completes
from zebtrack.coordinators.live_camera_session_coordinator import (
    LiveCameraSessionCoordinator,
    LiveCameraSessionCoordinatorError,
)
from zebtrack.core.project.project_manager import ProjectManager
from zebtrack.core.recording.live_camera_service import LiveCameraService
from zebtrack.core.services import live_trial
from zebtrack.core.services.detector_service import DetectorService
from zebtrack.core.services.live_start_outcome import LiveStartOutcome
from zebtrack.core.state_manager import StateManager
from zebtrack.settings import Settings
from zebtrack.ui.event_bus_v2 import EventBusV2, UIEvents


@pytest.fixture
def mock_state_manager():
    return Mock(spec=StateManager)


@pytest.fixture
def mock_live_camera_service():
    service = Mock(spec=LiveCameraService)
    return service


@pytest.fixture
def mock_project_manager():
    manager = Mock(spec=ProjectManager)
    manager.project_path = "/mock/project"
    manager.get_active_zone_video.return_value = None
    manager.find_video_entry.return_value = None
    return manager


@pytest.fixture
def mock_detector_service():
    return Mock(spec=DetectorService)


@pytest.fixture
def mock_settings():
    return Mock(spec=Settings)


@pytest.fixture
def mock_live_calibration_coordinator():
    return Mock()


@pytest.fixture
def mock_event_bus():
    return Mock(spec=EventBusV2)


@pytest.fixture
def coordinator(
    mock_state_manager,
    mock_live_camera_service,
    mock_project_manager,
    mock_detector_service,
    mock_settings,
    mock_live_calibration_coordinator,
    mock_event_bus,
):
    return LiveCameraSessionCoordinator(
        state_manager=mock_state_manager,
        live_camera_service=mock_live_camera_service,
        project_manager=mock_project_manager,
        detector_service=mock_detector_service,
        settings_obj=mock_settings,
        live_calibration_coordinator=mock_live_calibration_coordinator,
        event_bus=mock_event_bus,
    )


class TestLiveCameraSessionCoordinatorInitialization:
    def test_initialization(self, coordinator, mock_event_bus, mock_live_camera_service):
        """Should initialize and subscribe to events."""
        assert coordinator.event_bus is mock_event_bus
        assert coordinator.live_camera_service is mock_live_camera_service

        # Check event subscriptions
        subscribe_calls = mock_event_bus.subscribe.call_args_list
        event_types = [call[0][0] for call in subscribe_calls]
        assert UIEvents.LIVE_RECORDING_RESUME_REQUESTED in event_types
        assert UIEvents.LIVE_RECORDING_CANCELLED in event_types


class TestLiveCameraSessionCoordinatorHelpers:
    def test_format_day_label_for_metadata(self):
        """Test day label formatting logic."""
        format_fn = LiveCameraSessionCoordinator._format_day_label_for_metadata

        assert format_fn(None) is None
        assert format_fn("") is None
        assert format_fn("   ") is None

        # It should prepend the localized prefix. We mock it or assume "Day" from `day_prefix`
        # Because we don't mock `day_prefix` here, we'll just check it contains the input text.
        res = format_fn("12")
        assert res is not None
        assert "12" in res

        res = format_fn("Dia_12")
        assert res is not None
        assert "12" in res
        assert "Dia_12" not in res  # Prefix should be stripped

    def test_resolve_session_paths_with_override(self, coordinator):
        """Should return override directly."""
        path, name = coordinator._resolve_session_paths(override=Path("/custom/path"))
        assert path == Path("/custom/path")
        assert name is None

    def test_resolve_session_paths_hierarchical(self, coordinator, mock_project_manager):
        """Should use hierarchical layout if all metadata is present."""
        mock_project_manager.resolve_results_directory.return_value = "/mock/project/G/D/S"

        path, name = coordinator._resolve_session_paths(
            experiment_id="exp1", group="G", day="D", subject="S"
        )

        assert path == Path("/mock/project/G/D/S")
        assert name and name.startswith("live_")

    def test_resolve_session_paths_fallback(self, coordinator, mock_project_manager):
        """Should fallback to live_analysis_sessions if metadata is incomplete."""
        path, name = coordinator._resolve_session_paths(
            experiment_id="exp1",
            group="G",  # missing day/subject
        )

        assert path == Path("/mock/project/live_analysis_sessions")
        assert name is None

    def test_resolve_session_paths_no_project(self, coordinator, mock_project_manager):
        """Should return None if no project path."""
        mock_project_manager.project_path = None
        path, name = coordinator._resolve_session_paths(experiment_id="exp1")
        assert path is None
        assert name is None


class TestLiveCameraSessionCoordinatorResumeCancelled:
    def test_on_resume_cancelled(self, coordinator, mock_live_calibration_coordinator):
        """Should clear pending contexts when cancelled."""
        coordinator._pending_live_context = {"experiment_id": "test"}
        coordinator._pending_live_kind = "project"

        coordinator._on_resume_cancelled()

        assert coordinator._pending_live_context is None
        assert coordinator._pending_live_kind is None
        assert mock_live_calibration_coordinator.pending_zone_confirmation is False
        mock_live_calibration_coordinator.clear_last_polygon_source.assert_called_once()


class TestLiveCameraSessionCoordinatorUIState:
    def test_apply_live_analysis_metadata_to_ui(self, coordinator):
        """Should apply metadata via view controller and widget."""
        mock_controller = Mock()
        mock_widget = Mock()

        # Setup view
        coordinator.view = Mock()
        coordinator.view.analysis_view_controller = mock_controller
        coordinator.view.analysis_display_widget = mock_widget

        metadata = {
            "group": "A",
            "day_label": "Day 1",
            "subject": "Fish 1",
            "profile": "custom",
        }

        # Call directly (no root, so it executes synchronously)
        coordinator._apply_live_analysis_metadata_to_ui(metadata)

        mock_controller.update_analysis_metadata.assert_called_once_with(metadata=metadata)
        mock_widget.set_metadata.assert_called_once_with(
            group="A", day="Day 1", subject="Fish 1", profile="custom", trial=None
        )

    def test_finalize_live_session_ui_success(
        self, coordinator, mock_state_manager, mock_event_bus
    ):
        """Test finalization logic on success."""
        coordinator._active_live_session_id = "test_sess"
        coordinator._last_live_experiment_id = "exp_1"

        res = coordinator._finalize_live_session_ui(
            cancelled=False, publish_refresh=True, service_success=True
        )

        assert res is True
        assert coordinator._active_live_session_id is None

        # Event published
        event_types = [call[0][0].type for call in mock_event_bus.publish.call_args_list]
        assert UIEvents.LIVE_SESSION_STOPPED in event_types
        assert UIEvents.PROJECT_VIEWS_REFRESH_REQUESTED in event_types
        assert UIEvents.VIDEO_TREE_REFRESH_REQUESTED in event_types


class TestLiveCameraSessionCoordinatorLifecycle:
    def test_publish_live_analysis_metadata(
        self, coordinator, mock_project_manager, mock_event_bus
    ):
        """Should merge active video metadata with args and publish."""
        mock_project_manager.get_active_zone_video.return_value = "video.mp4"
        mock_project_manager.find_video_entry.return_value = {
            "metadata": {"profile": "from_entry"},
            "group": "G_entry",
            "day": "D_entry",
        }
        mock_project_manager.resolve_analysis_profile.return_value = {"name": "resolved_profile"}

        coordinator._publish_live_analysis_metadata(
            experiment_id="exp_123",
            camera_index=0,
            group="G_arg",
            subject="S_arg",
        )

        assert coordinator._last_live_experiment_id == "exp_123"
        assert coordinator._last_live_analysis_metadata["experiment_id"] == "exp_123"
        assert coordinator._last_live_analysis_metadata["camera_index"] == 0
        assert coordinator._last_live_analysis_metadata["group"] == "G_entry"  # from entry
        assert coordinator._last_live_analysis_metadata["day"] == "D_entry"  # from entry
        assert coordinator._last_live_analysis_metadata["subject"] == "S_arg"  # from arg
        assert coordinator._last_live_analysis_metadata["profile"] == "from_entry"

        mock_event_bus.publish.assert_called()

    def test_start_live_session_success(
        self, coordinator, mock_live_camera_service, mock_event_bus, mock_state_manager
    ):
        """Should start session via service and publish events."""
        mock_live_camera_service.start_session.return_value = True

        res = coordinator.start_live_session(
            camera_index=1,
            duration_s=10.0,
            experiment_id="test_exp",
            wizard_data={"experimental_group": "G1", "animals_per_aquarium": 2},
        )

        assert res is True
        assert coordinator.is_live_session_active()
        assert coordinator._active_live_session_id == "test_exp"
        # State updated
        # State updated
        calls = mock_state_manager.update_processing_state.call_args_list
        assert len(calls) > 0, "update_processing_state was not called"
        start_kwargs = next(
            (c.kwargs for c in calls if c.kwargs.get("experiment_id") == "test_exp"), None
        )
        assert start_kwargs is not None, (
            "update_processing_state with experiment_id='test_exp' not found"
        )
        assert start_kwargs.get("is_live_session_active") is True
        assert start_kwargs.get("source") == "LiveCameraSessionCoordinator.start_live_session"

        # Service called
        mock_live_camera_service.start_session.assert_called_once()
        kwargs = mock_live_camera_service.start_session.call_args[1]
        assert kwargs["camera_index"] == 1
        assert kwargs["animals_per_aquarium"] == 2

    def test_start_live_session_active(self, coordinator):
        """Should raise error if already active."""
        coordinator._active_live_session_id = "already"

        with pytest.raises(LiveCameraSessionCoordinatorError, match="already active"):
            coordinator.start_live_session()

    def test_stop_live_session(self, coordinator, mock_live_camera_service):
        """Should stop session via service."""
        coordinator._active_live_session_id = "test_exp"
        mock_live_camera_service.stop_session.side_effect = stop_session_that_completes()

        res = coordinator.stop_live_session()

        assert res is True
        assert not coordinator.is_live_session_active()
        mock_live_camera_service.stop_session.assert_called_once()
        assert mock_live_camera_service.stop_session.call_args.kwargs["cancelled"] is True

    def test_cancel_finalizes_once_when_the_stop_finishes_later(
        self, coordinator, mock_live_camera_service
    ):
        """A6-07: with a Tk root the service finishes the stop AFTER returning.

        Its ``on_session_stopped`` then fires from the Tk thread, just before the
        coordinator's own ``on_stopped``. The suppression must still be on at that
        moment, or the session would be finalized twice.
        """
        coordinator._active_live_session_id = "test_exp"
        pending: list = []

        def _stop_later(**kw):
            pending.append(kw["on_stopped"])
            return True

        mock_live_camera_service.stop_session.side_effect = _stop_later
        finalized: list[dict] = []
        real_finalize = coordinator._finalize_live_session_ui

        def _spy(**kw):
            finalized.append(kw)
            return real_finalize(**kw)

        coordinator._finalize_live_session_ui = _spy

        assert coordinator.stop_live_session() is True
        assert finalized == []  # nothing final until the teardown is done
        assert coordinator._suppress_service_stop_callback is True

        # Service side, on Tk: on_session_stopped first, then on_stopped.
        coordinator._on_live_service_session_stopped(True)
        pending[0](True)

        assert finalized == [{"cancelled": True, "publish_refresh": True, "service_success": True}]
        assert coordinator._suppress_service_stop_callback is False
        assert not coordinator.is_live_session_active()

    def test_cancel_with_a_failed_teardown_finalizes_without_refresh(
        self, coordinator, mock_live_camera_service
    ):
        coordinator._active_live_session_id = "test_exp"
        mock_live_camera_service.stop_session.side_effect = stop_session_that_completes(
            stopped=False
        )

        assert coordinator.stop_live_session() is True

        assert not coordinator.is_live_session_active()
        assert coordinator._suppress_service_stop_callback is False

    def test_cancel_clears_the_suppression_when_the_service_raises(
        self, coordinator, mock_live_camera_service
    ):
        coordinator._active_live_session_id = "test_exp"
        mock_live_camera_service.stop_session.side_effect = OSError("camera gone")

        assert coordinator.stop_live_session() is False
        assert coordinator._suppress_service_stop_callback is False

    def test_stop_live_session_keeping_data_finishes_instead_of_discarding(
        self, coordinator, mock_live_camera_service
    ):
        """ "Encerrar e Salvar" nao pode passar pelo caminho que apaga a pasta."""
        coordinator._active_live_session_id = "test_exp"
        mock_live_camera_service.finish_session_early.return_value = True

        res = coordinator.stop_live_session(discard=False)

        assert res is True
        mock_live_camera_service.finish_session_early.assert_called_once_with()
        mock_live_camera_service.stop_session.assert_not_called()

    def test_stop_live_session_keeping_data_reports_failure(
        self, coordinator, mock_live_camera_service
    ):
        coordinator._active_live_session_id = "test_exp"
        mock_live_camera_service.finish_session_early.side_effect = RuntimeError("camera gone")

        assert coordinator.stop_live_session(discard=False) is False

    def test_stop_live_session_without_active_session_is_a_noop(
        self, coordinator, mock_live_camera_service
    ):
        coordinator._active_live_session_id = None

        assert coordinator.stop_live_session(discard=False) is False
        mock_live_camera_service.finish_session_early.assert_not_called()


class TestAdhocUnderExternalTrigger:
    """Sessao avulsa dentro de um projeto de gatilho externo: avisar, nao gravar calado."""

    def test_without_external_trigger_proceeds_silently(self, coordinator, mock_project_manager):
        mock_project_manager.project_data = {}
        coordinator.view = Mock()

        assert coordinator._confirm_adhoc_under_external_trigger() is True
        coordinator.view.dialog_manager.ask_yes_no.assert_not_called()

    def test_external_trigger_asks_before_starting(self, coordinator, mock_project_manager):
        mock_project_manager.project_data = {"external_trigger_mode": True, "use_arduino": True}
        coordinator.view = Mock()
        coordinator.view.dialog_manager.ask_yes_no.return_value = True

        assert coordinator._confirm_adhoc_under_external_trigger() is True
        coordinator.view.dialog_manager.ask_yes_no.assert_called_once()

    def test_declining_blocks_the_session(self, coordinator, mock_project_manager):
        mock_project_manager.project_data = {"external_trigger_mode": True, "use_arduino": True}
        coordinator.view = Mock()
        coordinator.view.dialog_manager.ask_yes_no.return_value = False

        assert coordinator._confirm_adhoc_under_external_trigger() is False

    def test_without_a_dialog_manager_keeps_historic_behaviour(
        self, coordinator, mock_project_manager
    ):
        """Headless: seguir e o comportamento historico; o log guarda o rastro."""
        mock_project_manager.project_data = {"external_trigger_mode": True}
        coordinator.view = None

        assert coordinator._confirm_adhoc_under_external_trigger() is True


class TestLiveAnalysisUiState:
    """O par de botoes da aba Analise segue o ciclo de vida da sessao."""

    def _with_view(self, coordinator):
        coordinator.view = Mock()
        coordinator.root = None
        return coordinator.view.analysis_display_widget

    def test_live_controls_are_enabled_when_the_session_starts(self, coordinator):
        widget = self._with_view(coordinator)

        coordinator._set_live_analysis_ui_state(
            status_text="rodando", show_progress=True, live_controls=True
        )

        widget.set_live_session_controls.assert_called_once_with(True)

    def test_live_controls_are_removed_when_the_session_finishes(self, coordinator):
        widget = self._with_view(coordinator)

        coordinator._set_live_analysis_ui_state(
            status_text="fim", disable_cancel=True, live_controls=False
        )

        widget.set_live_session_controls.assert_called_once_with(False)
        widget.disable_cancel_button.assert_called_once()

    def test_prestart_states_leave_the_controls_untouched(self, coordinator):
        """A sessao ainda pode falhar ao arrancar; nao mostrar parada antes disso."""
        widget = self._with_view(coordinator)

        coordinator._set_live_analysis_ui_state(status_text="iniciando", show_progress=True)

        widget.set_live_session_controls.assert_not_called()

    def test_widget_without_the_method_is_tolerated(self, coordinator):
        """Widget legado/parcial nao pode derrubar o start da sessao."""
        coordinator.view = Mock()
        coordinator.root = None
        widget = Mock(spec=["show_progress", "disable_cancel_button"])
        coordinator.view.analysis_display_widget = widget

        coordinator._set_live_analysis_ui_state(status_text="rodando", live_controls=True)


class TestValidateDependencies:
    def test_missing_live_camera_service(self, coordinator):
        from zebtrack.coordinators.base_coordinator import CoordinatorValidationError

        coordinator.live_camera_service = None
        with pytest.raises(CoordinatorValidationError, match="LiveCameraService is required"):
            coordinator.validate_dependencies()

    def test_missing_project_manager(self, coordinator):
        from zebtrack.coordinators.base_coordinator import CoordinatorValidationError

        coordinator.project_manager = None
        with pytest.raises(CoordinatorValidationError, match="ProjectManager is required"):
            coordinator.validate_dependencies()

    def test_all_present(self, coordinator):
        assert coordinator.validate_dependencies() is True


class TestResolveLiveProcessingMode:
    def test_flag_single_animal(self, coordinator, mock_project_manager):
        from zebtrack.core.video.processing_mode import ProcessingMode

        mock_project_manager.project_data = {"single_animal_per_aquarium": True}
        assert coordinator._resolve_live_processing_mode() == ProcessingMode.SINGLE_SUBJECT

        mock_project_manager.project_data = {"single_animal_per_aquarium": False}
        assert coordinator._resolve_live_processing_mode() == ProcessingMode.MULTI_TRACK

    def test_top_animals_per_aquarium(self, coordinator, mock_project_manager):
        from zebtrack.core.video.processing_mode import ProcessingMode

        mock_project_manager.project_data = {"animals_per_aquarium": 1}
        assert coordinator._resolve_live_processing_mode() == ProcessingMode.SINGLE_SUBJECT

        mock_project_manager.project_data = {"animals_per_aquarium": 3}
        assert coordinator._resolve_live_processing_mode() == ProcessingMode.MULTI_TRACK

    def test_tracking_use_single_subject_tracker(self, coordinator, mock_project_manager):
        from zebtrack.core.video.processing_mode import ProcessingMode

        mock_project_manager.project_data = {"tracking": {"use_single_subject_tracker": True}}
        assert coordinator._resolve_live_processing_mode() == ProcessingMode.SINGLE_SUBJECT

    def test_calibration_animals_per_aquarium(self, coordinator, mock_project_manager):
        from zebtrack.core.video.processing_mode import ProcessingMode

        mock_project_manager.project_data = {"calibration": {"animals_per_aquarium": 1}}
        assert coordinator._resolve_live_processing_mode() == ProcessingMode.SINGLE_SUBJECT

    def test_animals_per_aquarium_list(self, coordinator, mock_project_manager):
        from zebtrack.core.video.processing_mode import ProcessingMode

        mock_project_manager.project_data = {
            "calibration": {"animals_per_aquarium_list": [1, 1, 1]}
        }
        assert coordinator._resolve_live_processing_mode() == ProcessingMode.SINGLE_SUBJECT

        mock_project_manager.project_data = {
            "calibration": {"animals_per_aquarium_list": [1, 2, 1]}
        }
        assert coordinator._resolve_live_processing_mode() == ProcessingMode.MULTI_TRACK

    def test_no_keys_match(self, coordinator, mock_project_manager):
        mock_project_manager.project_data = {}
        assert coordinator._resolve_live_processing_mode() is None


class TestPublishLiveTaskStatus:
    def test_publish_with_event_bus(self, coordinator, mock_event_bus):
        coordinator._publish_live_task_status(
            experiment_id="exp1", step="Recording", progress_fraction=0.5
        )
        mock_event_bus.publish.assert_called_once()
        call_event = mock_event_bus.publish.call_args[0][0]
        assert call_event.type == UIEvents.UI_UPDATE_ANALYSIS_TASK_STATUS
        assert call_event.data.step == "Recording"
        assert call_event.data.progress_fraction == 0.5

    def test_publish_none_event_bus(self, coordinator):
        coordinator.event_bus = None
        coordinator._publish_live_task_status(step="Recording")  # Should not raise


class TestSetLiveAnalysisUIState:
    def test_set_live_analysis_ui_state_all_flags(self, coordinator):
        mock_controller = Mock()
        mock_widget = Mock()
        coordinator.view = Mock(
            analysis_view_controller=mock_controller,
            analysis_display_widget=mock_widget,
        )
        coordinator._last_live_analysis_metadata = {"group": "G1"}

        coordinator._set_live_analysis_ui_state(
            status_text="Running",
            experiment_id="exp1",
            task_step="Step 1",
            switch_to_analysis=True,
            show_progress=True,
            disable_cancel=True,
            restore_metadata=True,
        )

        mock_controller.switch_to_analysis_view.assert_called_once()
        mock_controller.set_analysis_status.assert_called_once_with("Running")
        mock_controller.update_analysis_task_status.assert_called_once_with(
            index=None, total=None, experiment_id="exp1", step="Step 1"
        )
        mock_controller.update_analysis_metadata.assert_called_once_with(metadata={"group": "G1"})
        mock_widget.show_progress.assert_called_once()
        mock_widget.disable_cancel_button.assert_called_once()

    def test_set_live_analysis_ui_state_no_view(self, coordinator):
        coordinator.view = None
        coordinator._set_live_analysis_ui_state(status_text="Running")  # Should not raise


class TestOnLiveServiceSessionStopped:
    def test_suppressed(self, coordinator):
        coordinator._suppress_service_stop_callback = True
        coordinator._finalize_live_session_ui = Mock()
        coordinator._on_live_service_session_stopped(cancelled=False)
        coordinator._finalize_live_session_ui.assert_not_called()

    def test_not_active(self, coordinator):
        coordinator._suppress_service_stop_callback = False
        coordinator._active_live_session_id = None
        coordinator._finalize_live_session_ui = Mock()
        coordinator._on_live_service_session_stopped(cancelled=False)
        coordinator._finalize_live_session_ui.assert_not_called()

    def test_active_finalizes(self, coordinator):
        coordinator._suppress_service_stop_callback = False
        coordinator._active_live_session_id = "sess1"
        coordinator._finalize_live_session_ui = Mock()
        coordinator._on_live_service_session_stopped(cancelled=False)
        coordinator._finalize_live_session_ui.assert_called_once_with(
            cancelled=False, publish_refresh=True, service_success=True
        )


class TestPendingAndResumeFlows:
    def test_publish_pending_with_calibration_source(
        self, coordinator, mock_live_calibration_coordinator, mock_event_bus
    ):
        mock_live_calibration_coordinator.last_polygon_source = "auto"
        ctx = {"experiment_id": "exp_1", "group": "G1", "day": "D1", "subject": "S1"}

        coordinator._publish_pending(ctx)

        mock_event_bus.publish.assert_called_once()
        event_obj = mock_event_bus.publish.call_args[0][0]
        assert event_obj.type == UIEvents.LIVE_RECORDING_PENDING
        assert event_obj.data.polygon_source == "auto"

    def test_publish_pending_no_event_bus(self, coordinator):
        coordinator.event_bus = None
        coordinator._publish_pending({})  # Should not raise

    def test_on_resume_requested_no_pending_context(self, coordinator):
        coordinator._pending_live_context = None
        coordinator._pending_live_kind = None
        coordinator._on_resume_requested()  # Should return safely

    def test_on_resume_requested_project_kind(self, coordinator):
        coordinator._pending_live_context = {
            "day_int": 1,
            "group": "G1",
            "subject": "S1",
            "duration_s": 60.0,
            "camera_index_override": 0,
            "camera_friendly_name_override": "Cam1",
        }
        coordinator._pending_live_kind = "project"
        coordinator.start_live_project_session = Mock()

        coordinator._on_resume_requested()

        coordinator.start_live_project_session.assert_called_once_with(
            day=1,
            group="G1",
            subject="S1",
            duration_s=60.0,
            camera_index_override=0,
            camera_friendly_name_override="Cam1",
            zones_validated=True,
        )

    def test_on_resume_requested_config_kind(self, coordinator):
        coordinator._pending_live_context = {"config": {"key": "val"}}
        coordinator._pending_live_kind = "config"
        coordinator.start_session_from_config = Mock()

        coordinator._on_resume_requested()

        coordinator.start_session_from_config.assert_called_once_with(
            config={"key": "val"},
            zones_validated=True,
        )

    def test_on_resume_requested_exception_shows_error(self, coordinator, mock_event_bus):
        coordinator._pending_live_context = {"day_int": 1, "group": "G", "subject": "S"}
        coordinator._pending_live_kind = "project"
        coordinator.start_live_project_session = Mock(side_effect=RuntimeError("Hardware issue"))

        coordinator._on_resume_requested()

        mock_event_bus.publish.assert_called_once()
        event_obj = mock_event_bus.publish.call_args[0][0]
        assert event_obj.type == UIEvents.UI_SHOW_ERROR


class TestBatchSessionRegistration:
    def test_register_batch_session_no_wizard_data(self, coordinator):
        coordinator._active_wizard_data = None
        coordinator._register_batch_session()  # Should not raise

    def test_register_batch_session_incomplete_fields(self, coordinator):
        coordinator._active_wizard_data = {"experimental_group": "G1"}  # missing day and subject
        coordinator._register_batch_session()
        assert coordinator._active_wizard_data is None

    def test_register_batch_session_with_batch_coordinator(self, coordinator):
        coordinator._active_wizard_data = {
            "experimental_group": "G1",
            "experiment_day": "D1",
            "subject_id": "S1",
            "recording_duration_s": 60.0,
            "camera_index": 0,
            "is_batch_last_session": True,
        }
        coordinator._active_live_session_id = "exp_batch"
        coordinator._find_video_in_live_session = Mock(return_value=Path("/tmp/live.mp4"))

        mock_batch_coord = Mock()
        mock_batch_coord.register_session.return_value = "batch_001"
        coordinator.live_batch_coordinator = mock_batch_coord

        coordinator._register_batch_session()

        mock_batch_coord.register_session.assert_called_once()
        mock_batch_coord.mark_batch_complete.assert_called_once_with("batch_001")
        assert coordinator._active_wizard_data is None


class TestArduinoExternalTriggerFlows:
    def test_on_arduino_event_start_with_pending_context(self, coordinator, mock_event_bus):
        coordinator._pending_trigger_context = {
            "experiment_id": "exp_arduino_1",
            "day_int": 1,
            "group": "Control",
            "subject": "Fish1",
            "duration_s": 120.0,
            "camera_index_override": 0,
            "camera_friendly_name_override": "Cam 0",
        }
        coordinator.start_live_project_session = Mock()

        coordinator.on_arduino_event(1)

        assert coordinator._pending_trigger_context is None
        coordinator.start_live_project_session.assert_called_once_with(
            day=1,
            group="Control",
            subject="Fish1",
            duration_s=120.0,
            camera_index_override=0,
            camera_friendly_name_override="Cam 0",
            zones_validated=True,
            external_trigger_armed=True,
        )

    def test_on_arduino_event_start_without_context(self, coordinator):
        coordinator._pending_trigger_context = None
        coordinator.start_live_project_session = Mock()

        coordinator.on_arduino_event(1)

        coordinator.start_live_project_session.assert_not_called()

    def test_on_arduino_event_stop_with_pending_context(self, coordinator):
        coordinator._pending_trigger_context = {"dummy": True}
        coordinator.clear_pending_external_trigger = Mock()

        coordinator.on_arduino_event(0)

        coordinator.clear_pending_external_trigger.assert_called_once()

    def test_on_arduino_event_stop_active_session(self, coordinator):
        coordinator._pending_trigger_context = None
        coordinator.is_live_session_active = Mock(return_value=True)
        coordinator.stop_live_session = Mock()

        coordinator.on_arduino_event(0)

        # O codigo 0 e FIM DE PROTOCOLO: precisa preservar a gravacao.
        # Com o default (discard=True) a pasta da sessao seria apagada.
        coordinator.stop_live_session.assert_called_once_with(discard=False)

    def test_on_arduino_event_other_code_ignored(self, coordinator):
        coordinator.start_live_project_session = Mock()
        coordinator.stop_live_session = Mock()

        coordinator.on_arduino_event(42)

        coordinator.start_live_project_session.assert_not_called()
        coordinator.stop_live_session.assert_not_called()

    def test_clear_pending_external_trigger(self, coordinator, mock_event_bus):
        coordinator._pending_trigger_context = {"dummy": True}
        coordinator.clear_pending_external_trigger()

        assert coordinator._pending_trigger_context is None
        mock_event_bus.publish.assert_called()


class TestFindVideoInLiveSession:
    def test_find_video_when_present(self, coordinator, tmp_path):
        session_dir = tmp_path / "live_session"
        session_dir.mkdir()
        video_file = session_dir / "recorded.mp4"
        video_file.write_text("dummy")

        coordinator.live_camera_service.current_output_dir = str(session_dir)
        found = coordinator._find_video_in_live_session()

        assert found is not None
        assert found.name == "recorded.mp4"

    def test_find_video_when_dir_missing(self, coordinator):
        coordinator.live_camera_service.current_output_dir = None
        assert coordinator._find_video_in_live_session() is None


class TestStartLiveAnalysisAndSessionFromConfig:
    def test_start_live_analysis_with_camera_index(self, coordinator):
        coordinator.start_session_from_config = Mock(return_value=True)
        coordinator.settings.live_analysis = Mock(default_duration_s=180.0)

        coordinator.start_live_camera_analysis(camera_index=1)

        coordinator.start_session_from_config.assert_called_once()
        cfg = coordinator.start_session_from_config.call_args[0][0]
        assert cfg["camera_index"] == 1
        assert cfg["duration_s"] == 180.0
        assert cfg["experiment_id"] == "camera_1"

    def test_dialog_gets_the_session_rois_and_the_trigger_context(self, coordinator):
        """#634: the dialog's window editor reads the AD-HOC session's ROIs and
        the open project's trigger flags, and its window reaches the start call."""
        coordinator.root = Mock()
        coordinator.start_session_from_config = Mock(return_value=True)
        coordinator.project_manager.get_zone_data.return_value = Mock(roi_names=["toca", "  "])
        coordinator.project_manager.project_data = {
            "external_trigger_mode": True,
            "use_arduino": True,
            "arduino_port": "COM3",
            "unrelated": "kept out",
        }
        arduino = Mock()
        coordinator.arduino_manager = arduino
        window = {"start": None, "stop": {"kind": "end_of_stream"}}

        with patch("zebtrack.ui.dialogs.LiveAnalysisDialog") as dialog_cls:
            dialog_cls.return_value.result = {"camera_index": 0, "analysis_window": window}
            coordinator.start_live_camera_analysis(camera_index=None)

        kwargs = dialog_cls.call_args.kwargs
        assert kwargs["trigger_context"] == {
            "external_trigger_mode": True,
            "use_arduino": True,
            "arduino_port": "COM3",
        }
        assert kwargs["arduino_manager"] is arduino
        assert kwargs["roi_names_provider"]() == ["toca"]
        cfg = coordinator.start_session_from_config.call_args[0][0]
        assert cfg["analysis_window"] == window

    def test_session_roi_provider_degrades_to_empty(self, coordinator):
        coordinator.root = Mock()
        coordinator.start_session_from_config = Mock()
        coordinator.project_manager.get_zone_data.side_effect = RuntimeError("no zones yet")
        coordinator.project_manager.project_data = None

        with patch("zebtrack.ui.dialogs.LiveAnalysisDialog") as dialog_cls:
            dialog_cls.return_value.result = None
            coordinator.start_live_camera_analysis(camera_index=None)

        kwargs = dialog_cls.call_args.kwargs
        assert kwargs["trigger_context"] == {}
        assert kwargs["roi_names_provider"]() == []
        coordinator.start_session_from_config.assert_not_called()

    def test_start_live_analysis_no_root_returns_early(self, coordinator):
        coordinator.root = None
        coordinator.start_session_from_config = Mock()

        coordinator.start_live_camera_analysis(camera_index=None)

        coordinator.start_session_from_config.assert_not_called()

    def test_start_session_from_config_updates_settings_and_starts(self, coordinator):
        coordinator.settings.model_selection = Mock()
        coordinator.detector_service.detector = Mock()
        coordinator.live_calibration_coordinator.ensure_zones_before_recording.return_value = True
        coordinator.live_camera_service.start_session.return_value = True

        config = {
            "camera_index": 0,
            "duration_s": 120.0,
            "experiment_id": "test_exp",
            "animal_method": "det",
            "aquarium_method": "seg",
            "use_openvino": True,
            "use_single_subject_tracker": True,
        }

        success = coordinator.start_session_from_config(config, zones_validated=True)

        assert success is True
        assert coordinator.settings.model_selection.animal_method == "det"
        assert coordinator.settings.model_selection.aquarium_method == "seg"
        assert coordinator.settings.model_selection.use_openvino is True
        coordinator.detector_service.detector.set_single_subject_mode.assert_called_once_with(True)
        coordinator.live_camera_service.start_session.assert_called_once()

    def test_start_session_from_config_hands_the_offset_to_the_camera(self, coordinator):
        """#638: the live loop samples with the project's offset, not offset 0."""
        coordinator.settings.model_selection = Mock()
        coordinator.detector_service.detector = Mock()
        coordinator.live_calibration_coordinator.ensure_zones_before_recording.return_value = True
        coordinator.live_camera_service.start_session.return_value = True
        coordinator.project_manager.project_data = {
            "analysis_interval_frames": 10,
            "analysis_offset_frames": 3,
        }

        coordinator.start_session_from_config(
            {"camera_index": 0, "duration_s": 60.0, "experiment_id": "exp"},
            zones_validated=True,
        )

        kwargs = coordinator.live_camera_service.start_session.call_args.kwargs
        assert kwargs["analysis_interval_frames"] == 10
        assert kwargs["analysis_offset_frames"] == 3

    def test_start_session_from_config_zones_deferred(self, coordinator):
        coordinator.live_calibration_coordinator.ensure_zones_before_recording.return_value = False
        coordinator.live_calibration_coordinator.pending_zone_confirmation = True

        config = {
            "camera_index": 0,
            "experiment_id": "deferred_exp",
        }

        success = coordinator.start_session_from_config(config, zones_validated=False)

        assert success is False
        assert coordinator._pending_live_kind == "config"
        assert coordinator._pending_live_context["experiment_id"] == "deferred_exp"

    def test_start_session_from_config_service_fails(self, coordinator):
        coordinator.live_calibration_coordinator.ensure_zones_before_recording.return_value = True
        coordinator.live_camera_service.start_session.return_value = False

        config = {"camera_index": 0, "experiment_id": "fail_exp"}

        success = coordinator.start_session_from_config(config, zones_validated=True)

        assert success is False
        assert coordinator._active_live_session_id is None


class TestStartLiveProjectSessionExtended:
    def test_start_live_project_session_wrong_type(self, coordinator):
        coordinator.project_manager.get_project_type.return_value = "standard"
        success = coordinator.start_live_project_session(day=1, group="Ctrl", subject="F1")
        assert success is False

    def test_start_live_project_session_camera_missing_shows_error(
        self, coordinator, mock_event_bus
    ):
        coordinator.project_manager.get_project_type.return_value = "live"
        coordinator.project_manager.project_data = {
            "camera_index": 99,
            "camera_friendly_name": "GhostCam",
        }

        from unittest.mock import patch

        with patch(
            "zebtrack.core.services.wizard_service.WizardService.resolve_camera_index",
            return_value=(-1, "MISSING"),
        ):
            success = coordinator.start_live_project_session(day=1, group="Ctrl", subject="F1")

        assert success is False
        mock_event_bus.publish.assert_called()
        # The call showed its own error: callers add nothing (round 1, item 4).
        assert coordinator.last_start_outcome is LiveStartOutcome.FAILED_SHOWN

    def test_camera_missing_without_a_bus_is_silent(self, coordinator):
        coordinator.event_bus = None
        coordinator.project_manager.get_project_type.return_value = "live"
        coordinator.project_manager.project_data = {"camera_index": 99}

        from unittest.mock import patch

        with patch(
            "zebtrack.core.services.wizard_service.WizardService.resolve_camera_index",
            return_value=(-1, "MISSING"),
        ):
            assert coordinator.start_live_project_session(day=1, group="C", subject="1") is False
        assert coordinator.last_start_outcome is LiveStartOutcome.FAILED_SILENT

    def test_start_live_project_session_zones_deferred(self, coordinator):
        coordinator.project_manager.get_project_type.return_value = "live"
        coordinator.project_manager.project_data = {"camera_index": 0}
        coordinator.live_calibration_coordinator.ensure_zones_before_recording.return_value = False
        coordinator.live_calibration_coordinator.pending_zone_confirmation = True

        success = coordinator.start_live_project_session(
            day=1, group="Ctrl", subject="F1", camera_index_override=0, zones_validated=False
        )

        assert success is False
        assert coordinator._pending_live_kind == "project"
        assert coordinator._pending_live_context["experiment_id"] == "day1_Ctrl_F1"
        assert coordinator.last_start_outcome is LiveStartOutcome.DEFERRED_ZONES

    def test_zones_not_ready_and_not_pending_is_a_silent_failure(self, coordinator):
        coordinator.project_manager.get_project_type.return_value = "live"
        coordinator.project_manager.project_data = {"camera_index": 0}
        calibration = coordinator.live_calibration_coordinator
        calibration.ensure_zones_before_recording.return_value = False
        calibration.pending_zone_confirmation = False
        calibration.calibration_in_progress = False

        assert (
            coordinator.start_live_project_session(
                day=1, group="Ctrl", subject="F1", camera_index_override=0
            )
            is False
        )
        assert coordinator.last_start_outcome is LiveStartOutcome.FAILED_SILENT

    def test_a_calibration_on_screen_is_a_zone_deferral(self, coordinator):
        coordinator.project_manager.get_project_type.return_value = "live"
        coordinator.project_manager.project_data = {"camera_index": 0}
        calibration = coordinator.live_calibration_coordinator
        calibration.ensure_zones_before_recording.return_value = False
        calibration.calibration_in_progress = True

        assert (
            coordinator.start_live_project_session(
                day=1, group="Ctrl", subject="F1", camera_index_override=0
            )
            is False
        )
        assert coordinator.last_start_outcome is LiveStartOutcome.DEFERRED_ZONES

    def test_start_session_from_config_defers_only_when_the_calibration_ends(self, coordinator):
        """A6-03: no "Start Recording" banner before a polygon exists."""
        calibration = coordinator.live_calibration_coordinator
        captured: dict = {}

        def _ensure(**kwargs):
            captured.update(kwargs)
            calibration.calibration_in_progress = True
            calibration.pending_zone_confirmation = True
            return False

        calibration.ensure_zones_before_recording.side_effect = _ensure

        success = coordinator.start_session_from_config(
            {"camera_index": 0, "experiment_id": "slow_cam"}, zones_validated=False
        )

        assert success is False
        assert coordinator._pending_live_kind is None, "deferred before the polygon exists"
        captured["on_pending"]()
        assert coordinator._pending_live_kind == "config"
        assert coordinator._pending_live_context["experiment_id"] == "slow_cam"

    def test_start_live_project_session_defers_only_when_the_calibration_ends(self, coordinator):
        coordinator.project_manager.get_project_type.return_value = "live"
        coordinator.project_manager.project_data = {"camera_index": 0}
        calibration = coordinator.live_calibration_coordinator
        captured: dict = {}

        def _ensure(**kwargs):
            captured.update(kwargs)
            calibration.calibration_in_progress = True
            calibration.pending_zone_confirmation = True
            return False

        calibration.ensure_zones_before_recording.side_effect = _ensure

        success = coordinator.start_live_project_session(
            day=1, group="Ctrl", subject="F1", camera_index_override=0, zones_validated=False
        )

        assert success is False
        assert coordinator._pending_live_kind is None
        captured["on_pending"]()
        assert coordinator._pending_live_kind == "project"
        assert coordinator._pending_live_context["experiment_id"] == "day1_Ctrl_F1"


class TestSessionPersistenceAndTriggers:
    def test_persist_live_session_skipped_cancelled(self, coordinator, tmp_path):
        coordinator_any: Any = coordinator
        results_dir = tmp_path / "results"
        results_dir.mkdir()
        (results_dir / ".cancelled").touch()
        video_path = results_dir / "vid.mp4"

        coordinator.project_manager.project_data = {"batches": []}
        coordinator_any._persist_session_to_project_data_fallback(
            video_path=video_path,
            experiment_id="exp1",
            metadata={"group": "G1", "day": "1", "subject_id": "S1"},
        )

        assert len(coordinator.project_manager.project_data["batches"]) == 0

    def test_persist_live_session_new_entry(self, coordinator, tmp_path):
        coordinator_any: Any = coordinator
        results_dir = tmp_path / "results"
        results_dir.mkdir()
        video_path = results_dir / "vid.mp4"

        coordinator.project_manager.project_data = {"batches": []}
        coordinator_any._persist_session_to_project_data_fallback(
            video_path=video_path,
            experiment_id="exp1",
            metadata={"group": "G1", "day": "1", "subject_id": "S1"},
        )

        batches = coordinator.project_manager.project_data["batches"]
        assert len(batches) == 1
        assert batches[0]["videos"][0]["filename"] == "vid.mp4"
        coordinator.project_manager.save_project.assert_called_once()

    def test_find_video_in_live_session(self, coordinator, tmp_path):
        coordinator_any: Any = coordinator
        coordinator.live_camera_service.current_output_dir = str(tmp_path)
        vid_file = tmp_path / "test_run.mp4"
        vid_file.touch()

        found = coordinator_any._find_video_in_live_session()
        assert found == vid_file

    def test_external_trigger_allows_start_rejected(self, coordinator, mock_event_bus):
        coordinator_any: Any = coordinator
        from zebtrack.core.services.external_trigger_gate import ExternalTriggerDecision

        with patch(
            "zebtrack.core.services.external_trigger_gate.decide_external_trigger",
            return_value=ExternalTriggerDecision.REJECT_ARDUINO_OFFLINE,
        ):
            allowed = coordinator_any._external_trigger_allows_start(
                context={"experiment_id": "exp1"},
                project_data={"arduino_port": "COM3"},
            )

        assert allowed is False
        mock_event_bus.publish.assert_called_once()

    def test_conflicting_triggers_refuse_with_their_own_message(self, coordinator, mock_event_bus):
        """Legacy trigger re-ticked over an Arduino analysis window (ADR-011)."""
        from zebtrack.core.conditions.presets import external_trigger_preset
        from zebtrack.core.services.external_trigger_gate import conflicting_triggers_message

        coordinator_any: Any = coordinator
        coordinator_any.arduino_manager = SimpleNamespace(is_connected=lambda: True)
        project_data = {
            "external_trigger_mode": True,
            "use_arduino": True,
            "analysis_window": external_trigger_preset().model_dump(mode="json", by_alias=True),
        }

        allowed = coordinator_any._external_trigger_allows_start(
            context={"experiment_id": "exp1"}, project_data=project_data
        )

        assert allowed is False
        assert coordinator._pending_trigger_context is None
        # The rejection is this call's own message (round 1, item 4).
        assert coordinator.last_start_outcome is LiveStartOutcome.FAILED_SHOWN
        (event,) = [c.args[0] for c in mock_event_bus.publish.call_args_list]
        assert event.data.message == conflicting_triggers_message()

    def test_arduino_window_records_immediately(self, coordinator, mock_event_bus):
        """PROCEED: the code becomes an engine event, the session is not armed."""
        from zebtrack.core.conditions.presets import external_trigger_preset

        coordinator_any: Any = coordinator
        coordinator_any.arduino_manager = SimpleNamespace(is_connected=lambda: True)
        project_data = {
            "use_arduino": True,
            "analysis_window": external_trigger_preset().model_dump(mode="json", by_alias=True),
        }

        allowed = coordinator_any._external_trigger_allows_start(
            context={"experiment_id": "exp1"}, project_data=project_data
        )

        assert allowed is True
        assert coordinator._pending_trigger_context is None
        mock_event_bus.publish.assert_not_called()

    def test_external_trigger_allows_start_armed(self, coordinator, mock_event_bus):
        coordinator_any: Any = coordinator
        from zebtrack.core.services.external_trigger_gate import ExternalTriggerDecision

        with patch(
            "zebtrack.core.services.external_trigger_gate.decide_external_trigger",
            return_value=ExternalTriggerDecision.ARM_AND_WAIT,
        ):
            allowed = coordinator_any._external_trigger_allows_start(
                context={
                    "experiment_id": "exp1",
                    "folder_name": "fold",
                    "day_int": 1,
                    "group": "G1",
                },
                project_data={"arduino_port": "COM3"},
            )

        assert allowed is False
        assert coordinator_any._pending_trigger_context["experiment_id"] == "exp1"
        assert mock_event_bus.publish.call_count == 2

    def test_start_live_project_session_success_ui_updates(self, coordinator):
        coordinator_any: Any = coordinator
        coordinator.project_manager.get_project_type.return_value = "live"
        coordinator.project_manager.project_data = {"camera_index": 0}
        coordinator_any._build_live_experiment_context = MagicMock(
            return_value={
                "experiment_id": "day1_G1_S1",
                "folder_name": "day1_G1_S1",
                "output_dir": "out",
                "day_int": 1,
                "group": "G1",
                "subject": "S1",
                "camera_index": 0,
            }
        )
        coordinator_any._external_trigger_allows_start = MagicMock(return_value=True)
        coordinator.live_camera_service.start_session.return_value = True

        res = coordinator.start_live_project_session(
            day=1, group="G1", subject="S1", zones_validated=True
        )

        assert res is True
        coordinator.live_calibration_coordinator.clear_last_polygon_source.assert_called_once()

    def test_start_live_project_session_hands_the_project_interval_to_the_camera(self, coordinator):
        """#667: the session's detection cadence (and with it the Kalman dt) is the project's."""
        coordinator_any: Any = coordinator
        coordinator.project_manager.get_project_type.return_value = "live"
        coordinator.project_manager.project_data = {
            "camera_index": 0,
            "analysis_interval_frames": 7,
        }
        coordinator_any._external_trigger_allows_start = MagicMock(return_value=True)
        coordinator.live_camera_service.start_session.return_value = True

        coordinator.start_live_project_session(
            day=1, group="G1", subject="S1", camera_index_override=0, zones_validated=True
        )

        kwargs = coordinator.live_camera_service.start_session.call_args.kwargs
        assert kwargs["analysis_interval_frames"] == 7


class TestManualWindowMark:
    """v8 F5: the "Mark start/stop" button reaches the live service."""

    def test_mark_is_forwarded_to_the_running_window(self, coordinator):
        coordinator.live_camera_service.push_manual_condition_event = Mock(return_value=True)
        assert coordinator.mark_manual_window_event() is True
        coordinator.live_camera_service.push_manual_condition_event.assert_called_once_with()

    def test_no_window_running_reports_false(self, coordinator):
        coordinator.live_camera_service.push_manual_condition_event = Mock(return_value=False)
        assert coordinator.mark_manual_window_event() is False


class TestLiveProjectSessionTrials:
    """TASK-089 S5: the Progress grid's start path takes the trial (CONTRACTS §4.1)."""

    TRIAL_DIR = "/mock/project/Grupo_G1/Dia_01/Sujeito_01/Tentativa_2"

    @pytest.fixture
    def trials_coordinator(self, coordinator):
        pm = coordinator.project_manager
        pm.get_project_type.return_value = "live"
        pm.project_data = {"camera_index": 0, "trials_per_day": 3}
        pm.get_completed_trials.return_value = {(1, "G1", "1", 1)}
        pm.resolve_results_directory.return_value = self.TRIAL_DIR
        coordinator.live_camera_service.start_session.return_value = True
        return coordinator

    @staticmethod
    def _start(coordinator, **kwargs):
        return coordinator.start_live_project_session(
            day=1, group="G1", subject="1", camera_index_override=0, **kwargs
        )

    def test_the_next_missing_trial_names_folder_metadata_and_id(self, trials_coordinator):
        assert self._start(trials_coordinator, zones_validated=True) is True

        kwargs = trials_coordinator.live_camera_service.start_session.call_args.kwargs
        assert kwargs["experiment_id"] == "day1_G1_1_t2"
        assert kwargs["analysis_config"]["trial"] == 2
        assert Path(kwargs["output_base_dir"]) == Path(self.TRIAL_DIR)
        assert kwargs["session_folder_name"].startswith("live_")
        resolve = trials_coordinator.project_manager.resolve_results_directory
        assert resolve.call_args.kwargs["metadata"] == {
            "group": "G1",
            "day": "Dia_1",
            "subject_id": "1",
            "trial": 2,
        }
        assert trials_coordinator._active_wizard_data["trial"] == 2

    def test_the_analysis_line_shows_the_recorded_trial_not_the_active_videos(
        self, trials_coordinator, mock_event_bus
    ):
        """The active video is an earlier trial; both publishes say the one being recorded."""
        pm = trials_coordinator.project_manager
        pm.get_active_zone_video.return_value = "old.mp4"
        pm.find_video_entry.return_value = {"metadata": {"group": "G1", "trial": 1}, "trial": 1}

        assert self._start(trials_coordinator, zones_validated=True) is True

        published = [
            live_trial.session_trial(c.args[0].data.metadata)
            for c in mock_event_bus.publish.call_args_list
            if c.args[0].type == UIEvents.UI_UPDATE_ANALYSIS_METADATA
        ]
        assert published == [2, 2]

    def test_a_session_without_a_trial_never_shows_the_active_videos(
        self, coordinator, mock_project_manager
    ):
        mock_project_manager.get_active_zone_video.return_value = "old.mp4"
        mock_project_manager.find_video_entry.return_value = {"metadata": {"trial": 1}}

        coordinator._publish_live_analysis_metadata(
            experiment_id="live_1", camera_index=0, subject="7"
        )

        assert "trial" not in coordinator._last_live_analysis_metadata

    def test_the_widget_fallback_receives_the_trial(self, coordinator):
        coordinator.root = None
        coordinator.view = MagicMock(analysis_view_controller=None)

        coordinator._apply_live_analysis_metadata_to_ui({"subject": "7", "trial": 3})

        kwargs = coordinator.view.analysis_display_widget.set_metadata.call_args.kwargs
        assert (kwargs["subject"], kwargs["trial"]) == ("7", 3)

    def test_an_explicit_trial_is_recorded_even_when_already_done(self, trials_coordinator):
        self._start(trials_coordinator, trial=1, zones_validated=True)

        kwargs = trials_coordinator.live_camera_service.start_session.call_args.kwargs
        assert kwargs["experiment_id"] == "day1_G1_1_t1"
        assert kwargs["analysis_config"]["trial"] == 1

    def test_a_complete_cell_without_a_trial_is_refused_with_a_reason(
        self, trials_coordinator, mock_event_bus
    ):
        trials_coordinator.project_manager.get_completed_trials.return_value = {
            (1, "G1", "01", trial) for trial in (1, 2, 3)
        }

        assert self._start(trials_coordinator, zones_validated=True) is False

        trials_coordinator.live_camera_service.start_session.assert_not_called()
        assert trials_coordinator._active_live_session_id is None
        event = mock_event_bus.publish.call_args[0][0]
        assert event.type == UIEvents.UI_SHOW_ERROR
        assert event.data.title == live_trial.refusal_title(live_trial.TrialRefusal.CELL_COMPLETE)
        assert trials_coordinator.last_start_outcome is LiveStartOutcome.REFUSED_SHOWN

    def test_the_outcome_is_reset_by_the_next_start(self, trials_coordinator):
        """Only THIS call counts: a later genuine failure must still be reported."""
        from zebtrack.core.services.live_start_outcome import live_start_was_explained

        pm = trials_coordinator.project_manager
        pm.get_completed_trials.return_value = {(1, "G1", "1", t) for t in (1, 2, 3)}
        assert self._start(trials_coordinator, zones_validated=True) is False
        assert live_start_was_explained(trials_coordinator) is True

        # A deferral left over from an earlier start (zones still pending) does not
        # explain this call's failure (round 1, item 4).
        trials_coordinator.live_calibration_coordinator.pending_zone_confirmation = True
        pm.get_project_type.return_value = "pre-recorded"  # a genuine failure
        assert self._start(trials_coordinator, zones_validated=True) is False
        assert trials_coordinator.last_start_outcome is LiveStartOutcome.FAILED_SILENT
        assert live_start_was_explained(trials_coordinator) is False

    def test_a_started_trial_is_started(self, trials_coordinator):
        assert self._start(trials_coordinator, zones_validated=True) is True
        assert trials_coordinator.last_start_outcome is LiveStartOutcome.STARTED

    def test_a_refusal_without_a_bus_is_silent(self, trials_coordinator):
        trials_coordinator.event_bus = None
        pm = trials_coordinator.project_manager
        pm.get_completed_trials.return_value = {(1, "G1", "1", t) for t in (1, 2, 3)}
        assert self._start(trials_coordinator, zones_validated=True) is False
        assert trials_coordinator.last_start_outcome is LiveStartOutcome.FAILED_SILENT

    def test_an_unreadable_folder_refuses_an_automatic_start(
        self, trials_coordinator, mock_event_bus
    ):
        """Round 1, item 1: never "nothing recorded" -> trial 1 over a hidden trial 1."""
        pm = trials_coordinator.project_manager
        pm.scan_completed_trials.return_value = live_trial.TrialScan(frozenset(), readable=False)

        assert self._start(trials_coordinator, zones_validated=True) is False

        trials_coordinator.live_camera_service.start_session.assert_not_called()
        event = mock_event_bus.publish.call_args[0][0]
        assert event.type == UIEvents.UI_SHOW_ERROR
        assert event.data.title == live_trial.refusal_title(live_trial.TrialRefusal.UNREADABLE)
        assert trials_coordinator.last_start_outcome is LiveStartOutcome.REFUSED_SHOWN

    def test_an_explicit_trial_never_scans_the_folder(self, trials_coordinator):
        """Round 1, item 8: the explicit trial starts even with an unreadable folder."""
        pm = trials_coordinator.project_manager
        pm.scan_completed_trials.return_value = live_trial.TrialScan(frozenset(), readable=False)

        assert self._start(trials_coordinator, trial=2, zones_validated=True) is True
        pm.scan_completed_trials.assert_not_called()
        pm.get_completed_trials.assert_not_called()

    @pytest.mark.parametrize("explicit", [4, 0, "x"])
    def test_an_invalid_explicit_trial_is_refused(
        self, trials_coordinator, mock_event_bus, explicit
    ):
        """Round 1, item 5: never Tentativa_4 in a 3-trial project, never the suggestion."""
        assert self._start(trials_coordinator, trial=explicit, zones_validated=True) is False

        trials_coordinator.live_camera_service.start_session.assert_not_called()
        event = mock_event_bus.publish.call_args[0][0]
        assert event.data.title == live_trial.refusal_title(live_trial.TrialRefusal.INVALID_TRIAL)
        assert trials_coordinator.last_start_outcome is LiveStartOutcome.REFUSED_SHOWN

    def test_a_trial_folder_failure_never_falls_back(self, trials_coordinator, mock_event_bus):
        """Round 1, item 3: no ``live_analysis_sessions`` for a trial session."""
        pm = trials_coordinator.project_manager
        pm.resolve_results_directory.side_effect = RuntimeError("bad metadata")

        assert self._start(trials_coordinator, zones_validated=True) is False

        trials_coordinator.live_camera_service.start_session.assert_not_called()
        assert trials_coordinator._active_live_session_id is None
        event = mock_event_bus.publish.call_args[0][0]
        assert event.type == UIEvents.UI_SHOW_ERROR
        assert "bad metadata" in event.data.message
        assert trials_coordinator.last_start_outcome is LiveStartOutcome.FAILED_SHOWN

    def test_without_a_trial_the_folder_failure_still_falls_back(self, coordinator):
        pm = coordinator.project_manager
        pm.get_project_type.return_value = "live"
        pm.project_data = {"camera_index": 0}
        pm.resolve_results_directory.side_effect = RuntimeError("bad metadata")
        coordinator.live_camera_service.start_session.return_value = True

        assert self._start(coordinator, zones_validated=True) is True
        kwargs = coordinator.live_camera_service.start_session.call_args.kwargs
        assert Path(kwargs["output_base_dir"]) == Path("/mock/project/live_analysis_sessions")

    def test_a_second_automatic_start_gets_the_next_trial(self, trials_coordinator, tmp_path):
        """Round 1, item 10: before the first flush the folder scan sees nothing."""
        pm = trials_coordinator.project_manager
        pm.project_path = str(tmp_path)
        pm.get_completed_trials.return_value = set()
        pm.resolve_results_directory.return_value = str(tmp_path / "Tentativa")

        assert self._start(trials_coordinator, zones_validated=True) is True
        first = trials_coordinator.live_camera_service.start_session.call_args.kwargs
        assert first["analysis_config"]["trial"] == 1
        Path(first["output_base_dir"], first["session_folder_name"]).mkdir(parents=True)

        trials_coordinator._active_live_session_id = None
        assert self._start(trials_coordinator, zones_validated=True) is True
        second = trials_coordinator.live_camera_service.start_session.call_args.kwargs
        assert second["analysis_config"]["trial"] == 2

    def test_a_suggested_trial_is_named_in_the_status(self, trials_coordinator):
        """Round 1, item 9: the user sees which trial is being recorded."""
        assert self._start(trials_coordinator, zones_validated=True) is True
        steps = [
            c.args[0].data.step
            for c in trials_coordinator.event_bus.publish.call_args_list
            if c.args[0].type == UIEvents.UI_UPDATE_ANALYSIS_TASK_STATUS
        ]
        assert live_trial.recording_trial_status(2) in steps

    def test_a_corrupt_trials_per_day_with_trial_folders_warns(
        self, trials_coordinator, mock_event_bus
    ):
        """Round 1, item 11: the session goes outside the trial folders, so say so."""
        pm = trials_coordinator.project_manager
        pm.project_data["trials_per_day"] = "abc"
        pm.scan_completed_trials.return_value = live_trial.TrialScan(frozenset({(1, "G1", "1", 1)}))
        pm.resolve_results_directory.return_value = "/mock/project/Grupo_G1/Dia_01/Sujeito_01"

        assert self._start(trials_coordinator) is True
        warnings = [
            c.args[0]
            for c in mock_event_bus.publish.call_args_list
            if c.args[0].type == UIEvents.SHOW_WARNING
        ]
        assert [w.data.message for w in warnings] == [
            live_trial.trials_declaration_corrupt_message()
        ]

    @pytest.mark.parametrize(
        "replay", [{"zones_validated": True}, {"external_trigger_armed": True}]
    )
    def test_a_replay_neither_warns_again_nor_scans(
        self, trials_coordinator, mock_event_bus, replay
    ):
        """S5 review round 2, item 4: one warning per start, no scan at the trigger."""
        pm = trials_coordinator.project_manager
        pm.project_data["trials_per_day"] = "abc"
        pm.scan_completed_trials.return_value = live_trial.TrialScan(frozenset({(1, "G1", "1", 1)}))
        pm.resolve_results_directory.return_value = "/mock/project/Grupo_G1/Dia_01/Sujeito_01"

        assert self._start(trials_coordinator, **replay) is True

        pm.scan_completed_trials.assert_not_called()
        assert not [
            c
            for c in mock_event_bus.publish.call_args_list
            if c.args[0].type == UIEvents.SHOW_WARNING
        ]

    def test_another_groups_lock_keeps_the_automatic_start(self, trials_coordinator):
        """Round 2, item 1: only the cell's own folders can make it unknown."""
        pm = trials_coordinator.project_manager
        pm.scan_completed_trials.return_value = live_trial.TrialScan(
            frozenset({(1, "G1", "1", 1)}),
            readable=False,
            unknown_cells=frozenset({("B", 1)}),
        )

        assert self._start(trials_coordinator, zones_validated=True) is True
        kwargs = trials_coordinator.live_camera_service.start_session.call_args.kwargs
        assert kwargs["analysis_config"]["trial"] == 2

    def test_a_stopped_session_frees_its_in_progress_trial(self, trials_coordinator, tmp_path):
        """Round 2, item 6: a session that wrote nothing no longer holds its trial."""
        pm = trials_coordinator.project_manager
        pm.project_path = str(tmp_path)
        pm.get_completed_trials.return_value = set()
        pm.resolve_results_directory.return_value = str(tmp_path / "Tentativa")

        assert self._start(trials_coordinator, zones_validated=True) is True
        first = trials_coordinator.live_camera_service.start_session.call_args.kwargs
        Path(first["output_base_dir"], first["session_folder_name"]).mkdir(parents=True)
        trials_coordinator._active_live_session_id = None
        trials_coordinator._on_live_service_session_stopped(False)

        assert self._start(trials_coordinator, zones_validated=True) is True
        second = trials_coordinator.live_camera_service.start_session.call_args.kwargs
        assert second["analysis_config"]["trial"] == 1

    def test_the_manual_stop_funnel_forgets_the_trial(self, trials_coordinator, tmp_path):
        pm = trials_coordinator.project_manager
        pm.project_path = str(tmp_path)
        pm.get_completed_trials.return_value = set()
        pm.resolve_results_directory.return_value = str(tmp_path / "Tentativa")

        assert self._start(trials_coordinator, zones_validated=True) is True
        first = trials_coordinator.live_camera_service.start_session.call_args.kwargs
        Path(first["output_base_dir"], first["session_folder_name"]).mkdir(parents=True)
        trials_coordinator._finalize_live_session_ui(cancelled=False, publish_refresh=False)

        assert live_trial.completed_trials_for(pm, pm.project_data).done == frozenset()

    def test_a_corrupt_trials_per_day_without_trial_folders_is_quiet(
        self, trials_coordinator, mock_event_bus
    ):
        pm = trials_coordinator.project_manager
        pm.project_data["trials_per_day"] = "abc"
        pm.scan_completed_trials.return_value = live_trial.TrialScan(frozenset())
        pm.resolve_results_directory.return_value = "/mock/project/Grupo_G1/Dia_01/Sujeito_01"

        assert self._start(trials_coordinator) is True
        assert not [
            c
            for c in mock_event_bus.publish.call_args_list
            if c.args[0].type == UIEvents.SHOW_WARNING
        ]

    def test_a_project_without_trials_starts_exactly_as_before(self, coordinator):
        pm = coordinator.project_manager
        pm.get_project_type.return_value = "live"
        pm.project_data = {"camera_index": 0}
        pm.resolve_results_directory.return_value = "/mock/project/Grupo_G1/Dia_01/Sujeito_01"
        coordinator.live_camera_service.start_session.return_value = True

        self._start(coordinator, trial=2, zones_validated=True)

        pm.get_completed_trials.assert_not_called()
        kwargs = coordinator.live_camera_service.start_session.call_args.kwargs
        assert kwargs["experiment_id"] == "day1_G1_1"
        assert "trial" not in kwargs["analysis_config"]
        assert pm.resolve_results_directory.call_args.kwargs["metadata"] == {
            "group": "G1",
            "day": "Dia_1",
            "subject_id": "1",
        }
        assert "trial" not in coordinator._active_wizard_data

    def test_the_zone_deferral_keeps_the_trial_and_replays_it(self, trials_coordinator):
        calibration = trials_coordinator.live_calibration_coordinator
        calibration.ensure_zones_before_recording.return_value = False
        calibration.calibration_in_progress = False
        calibration.pending_zone_confirmation = True

        assert self._start(trials_coordinator, zones_validated=False) is False
        assert trials_coordinator._pending_live_context["trial"] == 2
        assert trials_coordinator._pending_live_context["experiment_id"] == "day1_G1_1_t2"

        # Meanwhile trial 2 got recorded elsewhere: the replay must not re-suggest.
        trials_coordinator.project_manager.get_completed_trials.return_value = {
            (1, "G1", "1", 1),
            (1, "G1", "1", 2),
        }
        trials_coordinator.root = None
        replay = Mock(return_value=True)
        trials_coordinator.start_live_project_session = replay
        trials_coordinator._on_resume_requested()

        assert replay.call_args.kwargs["trial"] == 2
        assert replay.call_args.kwargs["zones_validated"] is True

    def test_the_armed_trigger_keeps_the_trial_and_fires_it(self, trials_coordinator):
        def _arm(_project_data, context):
            trials_coordinator._pending_trigger_context = dict(context)
            return False

        trials_coordinator._external_trigger_allows_start = Mock(side_effect=_arm)

        assert self._start(trials_coordinator, zones_validated=True) is False
        assert trials_coordinator._pending_trigger_context["trial"] == 2
        assert trials_coordinator._pending_trigger_context["folder_name"] == "day1_G1_1_t2"

        fire = Mock(return_value=True)
        trials_coordinator.start_live_project_session = fire
        trials_coordinator.on_arduino_event(1)

        assert fire.call_args.kwargs["trial"] == 2
        assert fire.call_args.kwargs["external_trigger_armed"] is True

    def test_the_batch_registration_carries_the_trial(self, coordinator):
        coordinator._active_wizard_data = {
            "experimental_group": "G1",
            "experiment_day": "Dia_1",
            "subject_id": "1",
            "trial": 3,
        }
        coordinator._active_live_session_id = "day1_G1_1_t3"
        coordinator._find_video_in_live_session = Mock(return_value=Path("/tmp/live.mp4"))
        batch = Mock()
        coordinator.live_batch_coordinator = batch

        coordinator._register_batch_session()

        assert batch.register_session.call_args.kwargs["metadata"]["trial"] == 3

    def test_the_fallback_persist_stores_the_trial_on_the_entry(self, coordinator, tmp_path):
        coordinator_any: Any = coordinator
        video = tmp_path / "live_1" / "live_1.mp4"
        video.parent.mkdir()
        coordinator.project_manager.project_data = {"batches": []}

        coordinator_any._persist_session_to_project_data_fallback(
            video_path=video,
            experiment_id="day1_G1_1_t2",
            metadata={"group": "G1", "day": "Dia_1", "subject_id": "1", "trial": 2},
        )
        entry = coordinator.project_manager.project_data["batches"][0]["videos"][0]
        assert entry["trial"] == 2
        assert entry["metadata"]["trial"] == 2

        # A second registration of the same video (a retake of the entry) keeps it.
        coordinator_any._persist_session_to_project_data_fallback(
            video_path=video,
            experiment_id="day1_G1_1_t2",
            metadata={"group": "G1", "day": "Dia_1", "subject_id": "1", "trial": 3},
        )
        assert entry["metadata"]["trial"] == 3

    def test_the_fallback_persist_without_a_trial_writes_no_key(self, coordinator, tmp_path):
        coordinator_any: Any = coordinator
        video = tmp_path / "live_1" / "live_1.mp4"
        video.parent.mkdir()
        coordinator.project_manager.project_data = {"batches": []}

        coordinator_any._persist_session_to_project_data_fallback(
            video_path=video,
            experiment_id="day1_G1_1",
            metadata={"group": "G1", "day": "Dia_1", "subject_id": "1"},
        )
        entry = coordinator.project_manager.project_data["batches"][0]["videos"][0]
        assert "trial" not in entry
        assert "trial" not in entry["metadata"]
