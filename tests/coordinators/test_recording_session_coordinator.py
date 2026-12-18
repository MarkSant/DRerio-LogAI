from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from zebtrack.coordinators.recording_session_coordinator import (
    CoordinatorValidationError,
    RecordingSessionCoordinator,
)
from zebtrack.core.services import live_trial
from zebtrack.core.services.live_start_outcome import LiveStartOutcome
from zebtrack.ui.event_bus_v2 import UIEvents


@pytest.fixture
def mock_state_manager():
    return MagicMock()


@pytest.fixture
def mock_recording_service():
    return MagicMock()


@pytest.fixture
def mock_live_camera_service():
    return MagicMock()


@pytest.fixture
def mock_project_manager():
    pm = MagicMock()
    pm.project_path = "test/path"
    pm.project_data = {}
    return pm


@pytest.fixture
def mock_settings():
    s = MagicMock()
    s.camera.index = 0
    return s


@pytest.fixture
def mock_live_calibration_coordinator():
    cc = MagicMock()
    cc.ensure_zones_before_recording.return_value = True
    cc.pending_zone_confirmation = False
    return cc


@pytest.fixture
def mock_event_bus():
    return MagicMock()


@pytest.fixture
def mock_arduino_manager():
    return MagicMock()


@pytest.fixture
def coordinator(
    mock_state_manager,
    mock_recording_service,
    mock_live_camera_service,
    mock_project_manager,
    mock_settings,
    mock_live_calibration_coordinator,
    mock_event_bus,
    mock_arduino_manager,
):
    return RecordingSessionCoordinator(
        state_manager=mock_state_manager,
        recording_service=mock_recording_service,
        live_camera_service=mock_live_camera_service,
        project_manager=mock_project_manager,
        settings_obj=mock_settings,
        live_calibration_coordinator=mock_live_calibration_coordinator,
        event_bus=mock_event_bus,
        arduino_manager=mock_arduino_manager,
    )


def test_validate_dependencies_success(coordinator):
    assert coordinator.validate_dependencies() is True


def test_validate_dependencies_missing_recording_service(coordinator):
    coordinator.recording_service = None
    with pytest.raises(CoordinatorValidationError):
        coordinator.validate_dependencies()


def test_validate_dependencies_missing_live_camera_service(coordinator):
    coordinator.live_camera_service = None
    with pytest.raises(CoordinatorValidationError):
        coordinator.validate_dependencies()


def test_validate_dependencies_missing_project_manager(coordinator):
    coordinator.project_manager = None
    with pytest.raises(CoordinatorValidationError):
        coordinator.validate_dependencies()


def test_start_recording_with_explicit_context(coordinator):
    context = {
        "output_folder": "test/out",
        "folder_name": "test_folder",
        "experiment_id": "test_exp",
        "duration": 300,
    }

    result = coordinator.start_recording(context=context)

    assert result is True
    coordinator.recording_service.schedule_recording.assert_called_once()
    assert coordinator.state_manager.update_state.call_count > 0


def test_start_recording_no_context_with_path(coordinator):
    result = coordinator.start_recording(output_path="test/out", experiment_id="test_exp")

    assert result is True
    coordinator.recording_service.schedule_recording.assert_called_once()


def test_start_recording_zones_not_validated(coordinator):
    coordinator.live_calibration_coordinator.ensure_zones_before_recording.return_value = False

    result = coordinator.start_recording(output_path="test/out", experiment_id="test_exp")

    assert result is False
    coordinator.recording_service.schedule_recording.assert_not_called()
    assert coordinator.last_start_outcome is LiveStartOutcome.FAILED_SILENT


def test_start_recording_zones_pending_confirmation(coordinator):
    coordinator.live_calibration_coordinator.ensure_zones_before_recording.return_value = False
    coordinator.live_calibration_coordinator.pending_zone_confirmation = True

    result = coordinator.start_recording(output_path="test/out", experiment_id="test_exp")

    assert result is False
    assert coordinator._pending_recording_context is not None
    # S5 review round 2, item 5: the pending-zones banner is this call's own message.
    assert coordinator.last_start_outcome is LiveStartOutcome.DEFERRED_ZONES


def test_start_recording_zones_pending_without_a_bus_is_silent(coordinator):
    coordinator.event_bus = None
    coordinator.live_calibration_coordinator.ensure_zones_before_recording.return_value = False
    coordinator.live_calibration_coordinator.pending_zone_confirmation = True

    assert coordinator.start_recording(output_path="test/out", experiment_id="e") is False
    assert coordinator.last_start_outcome is LiveStartOutcome.FAILED_SILENT


def test_an_asynchronous_gate_that_ends_without_zones_drops_the_saved_context(coordinator):
    """A6-03: the gate can end later, on Tk, without zones; the context must go."""
    calibration = coordinator.live_calibration_coordinator
    captured: dict = {}

    def _ensure(**kwargs):
        captured.update(kwargs)
        calibration.pending_zone_confirmation = True  # deferred while the worker runs
        return False

    calibration.ensure_zones_before_recording.side_effect = _ensure

    assert coordinator.start_recording(output_path="test/out", experiment_id="slow") is False
    assert coordinator._pending_recording_context is not None

    captured["on_abandoned"]()

    assert coordinator._pending_recording_context is None
    coordinator.recording_service.schedule_recording.assert_not_called()


def test_stop_recording_success(coordinator):
    recording_state = MagicMock()
    recording_state.is_recording = True
    coordinator.state_manager.get_recording_state.return_value = recording_state

    result = coordinator.stop_recording()

    assert result is True
    coordinator.recording_service.stop_session.assert_called_once()


def test_stop_recording_not_recording(coordinator):
    recording_state = MagicMock()
    recording_state.is_recording = False
    coordinator.state_manager.get_recording_state.return_value = recording_state

    result = coordinator.stop_recording()

    assert result is False
    coordinator.recording_service.stop_session.assert_not_called()


def test_is_recording(coordinator):
    recording_state = MagicMock()
    recording_state.is_recording = True
    coordinator.state_manager.get_recording_state.return_value = recording_state

    assert coordinator.is_recording() is True


@pytest.mark.parametrize(
    "decision", ["REJECT_NO_ARDUINO", "REJECT_ARDUINO_OFFLINE", "REJECT_CONFLICTING_TRIGGERS"]
)
@patch("zebtrack.core.services.external_trigger_gate.decide_external_trigger")
def test_handle_external_trigger_reject(mock_decide, coordinator, decision):
    from zebtrack.core.services.external_trigger_gate import ExternalTriggerDecision

    mock_decide.return_value = ExternalTriggerDecision[decision]

    result = coordinator._handle_external_trigger({}, False)

    assert result is True
    assert coordinator._pending_external_trigger is None
    # Round 2, item 5: the refusal is this call's own error.
    assert coordinator.last_start_outcome is LiveStartOutcome.FAILED_SHOWN
    published = coordinator.event_bus.publish.call_args.args[0]
    assert published.type == UIEvents.UI_SHOW_ERROR


@patch("zebtrack.core.services.external_trigger_gate.decide_external_trigger")
def test_handle_external_trigger_outcomes_without_a_bus_are_silent(mock_decide, coordinator):
    from zebtrack.core.services.external_trigger_gate import ExternalTriggerDecision

    coordinator.event_bus = None
    for decision in (
        ExternalTriggerDecision.REJECT_NO_ARDUINO,
        ExternalTriggerDecision.ARM_AND_WAIT,
    ):
        mock_decide.return_value = decision
        assert coordinator._handle_external_trigger({"folder_name": "f"}, True) is True
        assert coordinator.last_start_outcome is LiveStartOutcome.FAILED_SILENT


def test_handle_external_trigger_refuses_conflicting_triggers(coordinator):
    """Legacy flag + an analysis window waiting for the Arduino: refuse, never arm."""
    from zebtrack.core.conditions.presets import external_trigger_preset
    from zebtrack.core.services.external_trigger_gate import conflicting_triggers_message

    coordinator.project_manager.project_data = {
        "external_trigger_mode": True,
        "use_arduino": True,
        "analysis_window": external_trigger_preset().model_dump(mode="json", by_alias=True),
    }

    result = coordinator._handle_external_trigger({"folder_name": "f"}, True)

    assert result is True
    assert coordinator._pending_external_trigger is None
    messages = [
        c.args[0].data.message
        for c in coordinator.event_bus.publish.call_args_list
        if getattr(c.args[0].data, "message", None)
    ]
    assert messages == [conflicting_triggers_message()]


@patch("zebtrack.core.services.external_trigger_gate.decide_external_trigger")
def test_handle_external_trigger_arm(mock_decide, coordinator):
    from zebtrack.core.services.external_trigger_gate import ExternalTriggerDecision

    mock_decide.return_value = ExternalTriggerDecision.ARM_AND_WAIT

    context = {"folder_name": "test"}
    result = coordinator._handle_external_trigger(context, True)

    assert result is True
    assert coordinator._pending_external_trigger is context
    assert coordinator.last_start_outcome is LiveStartOutcome.ARMED_TRIGGER


def test_trigger_recording(coordinator):
    context = {"output_folder": "test", "folder_name": "test"}
    coordinator._pending_external_trigger = context

    coordinator.trigger_recording(1)

    assert coordinator._pending_external_trigger is None
    coordinator.recording_service.schedule_recording.assert_called_once()


def test_trigger_recording_no_pending(coordinator):
    coordinator._pending_external_trigger = None

    coordinator.trigger_recording(1)

    coordinator.recording_service.schedule_recording.assert_not_called()


def test_on_arduino_event_start(coordinator):
    context = {"output_folder": "test", "folder_name": "test"}
    coordinator._pending_external_trigger = context

    coordinator.on_arduino_event(1)

    assert coordinator._pending_external_trigger is None
    coordinator.recording_service.schedule_recording.assert_called_once()


def test_on_arduino_event_stop(coordinator):
    recording_state = MagicMock()
    recording_state.is_recording = True
    coordinator.state_manager.get_recording_state.return_value = recording_state

    coordinator.on_arduino_event(0)

    coordinator.recording_service.stop_session.assert_called_once()


def test_schedule_recording_live_analysis(coordinator):
    context = {"is_live_analysis": True, "output_folder": "test"}
    coordinator.live_camera_service.start_session.return_value = True

    coordinator._schedule_recording(context, {}, trigger_source="manual")

    coordinator.live_camera_service.start_session.assert_called_once()
    assert coordinator.state_manager.update_state.call_count > 0


def test_on_zone_saved(coordinator):
    context = {"output_folder": "test", "folder_name": "test"}
    coordinator._pending_recording_context = context
    coordinator.live_calibration_coordinator.pending_zone_confirmation = True

    coordinator._on_zone_saved()

    coordinator.recording_service.schedule_recording.assert_called_once()


class TestStartRecordingDetailsAndExplicitPath:
    def test_start_recording_no_params_no_view_raises(self, coordinator):
        from zebtrack.coordinators.recording_session_coordinator import (
            RecordingSessionCoordinatorError,
        )

        coordinator.view = None
        with pytest.raises(
            RecordingSessionCoordinatorError, match="Cannot request recording details"
        ):
            coordinator.start_recording()

    def test_start_recording_dialog_cancelled(self, coordinator):
        coordinator.view = MagicMock()
        coordinator.view.ask_recording_details_unified.return_value = None

        res = coordinator.start_recording()
        assert res is False

    def test_start_recording_dialog_confirmed(self, coordinator, tmp_path):
        coordinator.view = MagicMock()
        coordinator.view.ask_recording_details_unified.return_value = {
            "day": 1,
            "group": "G1",
            "cobaia": "S1",
        }
        coordinator.project_manager.project_path = str(tmp_path)
        coordinator._handle_external_trigger = MagicMock(return_value=False)
        coordinator._schedule_recording = MagicMock()

        res = coordinator.start_recording()
        assert res is True
        coordinator.project_manager.save_last_session_details.assert_called_once_with(1, "G1")
        coordinator._schedule_recording.assert_called_once()

    def test_start_recording_explicit_path_missing_params_raises(self, coordinator):
        with pytest.raises(ValueError, match="experiment_id is required"):
            coordinator.start_recording(
                context=None, day=None, output_path="out.mp4", experiment_id=None
            )

    def test_on_arduino_event_disarm_on_zero(self, coordinator):
        coordinator._pending_external_trigger = {"dummy": True}
        recording_state = MagicMock(is_recording=False)
        coordinator.state_manager.get_recording_state.return_value = recording_state

        coordinator.on_arduino_event(0)
        assert coordinator._pending_external_trigger is None


def test_the_recording_service_reports_through_the_coordinator(
    mock_state_manager,
    mock_live_camera_service,
    mock_project_manager,
    mock_settings,
    mock_live_calibration_coordinator,
    mock_event_bus,
):
    """A2-13: the plain RecordingService path had no UI callbacks wired.

    A timed recording therefore never stopped by itself, and the service's
    status and error messages reached nobody. The real service now calls back
    into the coordinator, which publishes on the bus.
    """
    from zebtrack.core.recording.recording_service import RecordingService
    from zebtrack.ui import payloads
    from zebtrack.ui.event_bus_v2 import UIEvents

    service = RecordingService(state_manager=MagicMock(), project_manager=MagicMock())
    coord = RecordingSessionCoordinator(
        state_manager=mock_state_manager,
        recording_service=service,
        live_camera_service=mock_live_camera_service,
        project_manager=mock_project_manager,
        settings_obj=mock_settings,
        live_calibration_coordinator=mock_live_calibration_coordinator,
        event_bus=mock_event_bus,
    )
    mock_event_bus.publish.reset_mock()

    assert service._ui_callbacks["stop_recording_callback"] == coord.stop_recording
    service._show_error("Camera", "not found")
    service._set_status("Recording session: S1")
    service._update_button_state("record", "disabled")

    published = [(c.args[0].type, c.args[0].data) for c in mock_event_bus.publish.call_args_list]
    assert published == [
        (UIEvents.SHOW_ERROR, payloads.MessagePayload(title="Camera", message="not found")),
        (UIEvents.UI_SET_STATUS, payloads.StatusPayload(message="Recording session: S1")),
        (
            UIEvents.UI_UPDATE_BUTTON_STATE,
            payloads.UpdateButtonStatePayload(button_name="record", state="disabled"),
        ),
    ]


class TestLegacyStartPathTrials:
    """TASK-089 S5: ``details["trial"]`` on the legacy start path (CONTRACTS §4.1)."""

    @pytest.fixture
    def trials(self, coordinator, tmp_path):
        pm = coordinator.project_manager
        pm.project_path = str(tmp_path)
        pm.project_data = {"trials_per_day": 3}
        pm.get_completed_trials.return_value = {(1, "G1", "1", 1)}
        trial_dir = tmp_path / "Grupo_G1" / "Dia_01" / "Sujeito_01"

        def _resolve(_experiment_id, *, metadata):
            return str(trial_dir / f"Tentativa_{metadata['trial']}")

        pm.resolve_results_directory.side_effect = _resolve
        coordinator.view = MagicMock()
        coordinator._handle_external_trigger = MagicMock(return_value=False)
        coordinator._schedule_recording = MagicMock()
        return coordinator

    @staticmethod
    def _context(coordinator) -> dict:
        return coordinator._schedule_recording.call_args.args[0]

    def test_an_explicit_trial_lands_in_its_trial_folder(self, trials, tmp_path):
        trials.view.ask_recording_details_unified.return_value = {
            "day": 1,
            "group": "G1",
            "cobaia": "1",
            "trial": 1,
        }

        assert trials.start_recording() is True

        context = self._context(trials)
        assert context["trial"] == 1
        assert context["experiment_id"] == "day1_G1_1_t1"
        folder = Path(context["output_folder"])
        assert folder.parent == tmp_path / "Grupo_G1" / "Dia_01" / "Sujeito_01" / "Tentativa_1"
        assert folder.name == context["session_folder_name"]
        assert folder.name.startswith("live_") and folder.is_dir()
        resolve = trials.project_manager.resolve_results_directory
        assert resolve.call_args.kwargs["metadata"]["trial"] == 1

    def test_without_a_chosen_trial_the_next_missing_one_is_recorded(self, trials):
        trials.view.ask_recording_details_unified.return_value = {
            "day": 1,
            "group": "G1",
            "cobaia": "1",
        }

        assert trials.start_recording() is True
        assert self._context(trials)["trial"] == 2

    def test_a_complete_cell_without_a_trial_is_refused(self, trials):
        trials.project_manager.get_completed_trials.return_value = {
            (1, "G1", "1", trial) for trial in (1, 2, 3)
        }
        trials.view.ask_recording_details_unified.return_value = {
            "day": 1,
            "group": "G1",
            "cobaia": "1",
        }

        assert trials.start_recording() is False
        trials._schedule_recording.assert_not_called()
        published = trials.event_bus.publish.call_args.args[0]
        assert published.data.title == "Every trial is recorded"
        assert trials.last_start_outcome is LiveStartOutcome.REFUSED_SHOWN

    def _ask(self, trials, **details) -> None:
        trials.view.ask_recording_details_unified.return_value = {
            "day": 1,
            "group": "G1",
            "cobaia": "1",
            **details,
        }

    def test_a_started_session_is_started_and_named_in_the_status(self, trials):
        self._ask(trials)
        assert trials.start_recording() is True
        assert trials.last_start_outcome is LiveStartOutcome.STARTED
        statuses = [
            c.args[0].data.message
            for c in trials.event_bus.publish.call_args_list
            if c.args[0].type == UIEvents.UI_SET_STATUS
        ]
        assert live_trial.recording_trial_status(2) in statuses

    def test_a_second_automatic_start_gets_the_next_trial(self, trials):
        """Round 1, item 10: the first session's folder exists before its flush."""
        self._ask(trials)
        assert trials.start_recording() is True
        assert self._context(trials)["trial"] == 2
        assert trials.start_recording() is True
        assert self._context(trials)["trial"] == 3

    def test_an_unreadable_folder_refuses_an_automatic_start(self, trials):
        trials.project_manager.scan_completed_trials.return_value = live_trial.TrialScan(
            frozenset(), readable=False
        )
        self._ask(trials)

        assert trials.start_recording() is False
        trials._schedule_recording.assert_not_called()
        published = trials.event_bus.publish.call_args.args[0]
        assert published.data.title == live_trial.refusal_title(live_trial.TrialRefusal.UNREADABLE)
        assert trials.last_start_outcome is LiveStartOutcome.REFUSED_SHOWN

    def test_an_explicit_trial_never_scans(self, trials):
        self._ask(trials, trial=2)
        assert trials.start_recording() is True
        trials.project_manager.scan_completed_trials.assert_not_called()
        trials.project_manager.get_completed_trials.assert_not_called()

    def test_a_trial_above_the_declared_count_is_refused(self, trials):
        self._ask(trials, trial=5)
        assert trials.start_recording() is False
        trials._schedule_recording.assert_not_called()
        published = trials.event_bus.publish.call_args.args[0]
        assert published.data.title == live_trial.refusal_title(
            live_trial.TrialRefusal.INVALID_TRIAL
        )

    def test_a_trial_folder_failure_never_falls_back(self, trials, tmp_path):
        """Round 1, item 3: no ``D1_GG1_S1`` folder for a trial session."""
        trials.project_manager.resolve_results_directory.side_effect = RuntimeError("bad")
        self._ask(trials)

        assert trials.start_recording() is False
        trials._schedule_recording.assert_not_called()
        assert not (tmp_path / "D1_GG1_S1").exists()
        published = trials.event_bus.publish.call_args.args[0]
        assert published.type == UIEvents.UI_SHOW_ERROR
        assert "bad" in published.data.message
        assert trials.last_start_outcome is LiveStartOutcome.FAILED_SHOWN

    def test_a_refusal_without_a_bus_is_silent(self, trials):
        trials.event_bus = None
        self._ask(trials, trial=9)
        assert trials.start_recording() is False
        assert trials.last_start_outcome is LiveStartOutcome.FAILED_SILENT

    def test_a_cancelled_dialog_is_cancelled(self, trials):
        trials.view.ask_recording_details_unified.return_value = None
        assert trials.start_recording() is False
        assert trials.last_start_outcome is LiveStartOutcome.CANCELLED

    def test_a_corrupt_trials_per_day_with_trial_folders_warns(self, coordinator, tmp_path):
        """Round 1, item 11, on the legacy path."""
        pm = coordinator.project_manager
        pm.project_path = str(tmp_path)
        pm.project_data = {"trials_per_day": "abc"}
        pm.scan_completed_trials.return_value = live_trial.TrialScan(frozenset({(1, "G1", "1", 1)}))
        coordinator.view = MagicMock()
        coordinator.view.ask_recording_details_unified.return_value = {
            "day": 1,
            "group": "G1",
            "cobaia": "1",
        }
        coordinator._handle_external_trigger = MagicMock(return_value=False)
        coordinator._schedule_recording = MagicMock()

        assert coordinator.start_recording() is True
        warnings = [
            c.args[0].data.message
            for c in coordinator.event_bus.publish.call_args_list
            if c.args[0].type == UIEvents.SHOW_WARNING
        ]
        assert warnings == [live_trial.trials_declaration_corrupt_message()]
        assert (
            Path(coordinator._schedule_recording.call_args.args[0]["output_folder"])
            == tmp_path / "D1_GG1_S1"
        )

    def test_a_project_without_trials_keeps_the_legacy_folder(self, coordinator, tmp_path):
        coordinator.project_manager.project_path = str(tmp_path)
        coordinator.view = MagicMock()
        coordinator.view.ask_recording_details_unified.return_value = {
            "day": 1,
            "group": "G1",
            "cobaia": "1",
            "trial": 2,
        }
        coordinator._handle_external_trigger = MagicMock(return_value=False)
        coordinator._schedule_recording = MagicMock()

        assert coordinator.start_recording() is True

        context = coordinator._schedule_recording.call_args.args[0]
        assert Path(context["output_folder"]) == tmp_path / "D1_GG1_S1"
        assert "trial" not in context and "experiment_id" not in context
        coordinator.project_manager.get_completed_trials.assert_not_called()
        coordinator.project_manager.resolve_results_directory.assert_not_called()

    def test_the_armed_trigger_keeps_the_trial(self, trials):
        trials.view.ask_recording_details_unified.return_value = {
            "day": 1,
            "group": "G1",
            "cobaia": "1",
            "trial": 3,
        }
        armed: dict = {}

        def _arm(context, _enabled):
            armed.update(context)
            trials._pending_external_trigger = context
            return True

        trials._handle_external_trigger = MagicMock(side_effect=_arm)

        assert trials.start_recording() is False
        assert armed["trial"] == 3

        trials.trigger_recording(1)
        assert self._context(trials)["trial"] == 3
        # S5 review round 2, item 3: the Arduino-started session is named in the
        # status and counted as in progress, like a direct start.
        statuses = [
            c.args[0].data.message
            for c in trials.event_bus.publish.call_args_list
            if c.args[0].type == UIEvents.UI_SET_STATUS
        ]
        assert live_trial.recording_trial_status(3) in statuses
        scan = live_trial.completed_trials_for(trials.project_manager, {"trials_per_day": 3})
        assert (1, "G1", "1", 3) in scan.done

    def test_stopping_the_recording_frees_the_in_progress_trial(self, trials):
        """Round 2, item 6: only the trajectory keeps a stopped session's trial."""
        self._ask(trials)
        assert trials.start_recording() is True
        assert self._context(trials)["trial"] == 2
        trials.state_manager.get_recording_state.return_value = MagicMock(is_recording=True)

        assert trials.stop_recording() is True

        assert trials.start_recording() is True
        assert self._context(trials)["trial"] == 2


def test_schedule_live_analysis_names_the_trial_session_folder(coordinator, tmp_path):
    folder = tmp_path / "Tentativa_2" / "live_20261216_101010"
    context = {
        "is_live_analysis": True,
        "output_folder": str(folder),
        "session_folder_name": folder.name,
        "experiment_id": "day1_G1_1_t2",
        "group": "G1",
        "day": 1,
        "cobaia": "1",
        "trial": 2,
    }
    coordinator.live_camera_service.start_session.return_value = True

    coordinator._schedule_recording(context, {}, trigger_source="manual")

    kwargs = coordinator.live_camera_service.start_session.call_args.kwargs
    assert Path(kwargs["output_base_dir"]) == folder.parent
    assert kwargs["session_folder_name"] == folder.name
    assert kwargs["experiment_id"] == "day1_G1_1_t2"
    assert kwargs["analysis_config"]["trial"] == 2


def test_schedule_live_analysis_without_a_trial_is_the_call_it_always_was(coordinator):
    context = {"is_live_analysis": True, "output_folder": "out", "group": "G1", "cobaia": "1"}
    coordinator.live_camera_service.start_session.return_value = True

    coordinator._schedule_recording(context, {}, trigger_source="manual")

    kwargs = coordinator.live_camera_service.start_session.call_args.kwargs
    assert kwargs["output_base_dir"] == "out"
    assert "session_folder_name" not in kwargs
    assert "trial" not in kwargs["analysis_config"]
