from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from zebtrack.coordinators.sequential_processing_coordinator import SequentialProcessingCoordinator


@pytest.fixture
def mock_state_manager():
    return MagicMock()


@pytest.fixture
def mock_project_manager():
    return MagicMock()


@pytest.fixture
def mock_detector_service():
    return MagicMock()


@pytest.fixture
def mock_settings():
    s = MagicMock()
    s.video_processing.processing_interval = 1
    s.video_processing.display_interval = 1
    return s


@pytest.fixture
def mock_ui_coordinator():
    return MagicMock()


@pytest.fixture
def mock_cancel_event():
    return MagicMock()


@pytest.fixture
def mock_event_bus():
    return MagicMock()


@pytest.fixture
def coordinator(
    mock_state_manager,
    mock_project_manager,
    mock_detector_service,
    mock_settings,
    mock_ui_coordinator,
    mock_cancel_event,
    mock_event_bus,
):
    coord = SequentialProcessingCoordinator(
        state_manager=mock_state_manager,
        project_manager=mock_project_manager,
        detector_service=mock_detector_service,
        settings_obj=mock_settings,
        ui_coordinator=mock_ui_coordinator,
        cancel_event=mock_cancel_event,
        event_bus=mock_event_bus,
    )
    coord._report_coordinator = MagicMock()
    coord._progress_coordinator = MagicMock()
    coord._video_processing_coordinator = MagicMock()
    return coord


def test_sequential_context_property(coordinator):
    assert coordinator.sequential_context is None
    coordinator.sequential_context = {"test": 1}
    assert coordinator.sequential_context == {"test": 1}


@patch(
    "zebtrack.coordinators.sequential_processing_coordinator.SequentialProcessingCoordinator._process_next_aquarium_in_sequence"
)
def test_start_sequential_multi_aquarium_processing(mock_process_next, coordinator):
    mock_zone_data = MagicMock()
    mock_zone_data.aquariums = [MagicMock(), MagicMock()]

    coordinator._start_sequential_multi_aquarium_processing(
        video_path="test.mp4", multi_zone_data=mock_zone_data, single_video_config={"config": 1}
    )

    assert coordinator._sequential_context is not None
    assert coordinator._sequential_context["video_path"] == "test.mp4"
    assert coordinator._sequential_context["total"] == 2
    mock_process_next.assert_called_once()


@patch(
    "zebtrack.coordinators.sequential_processing_coordinator.SequentialProcessingCoordinator._finalize_sequential_processing"
)
def test_process_next_aquarium_in_sequence_end(mock_finalize, coordinator):
    coordinator._sequential_context = {"current_index": 2, "total": 2}

    coordinator._process_next_aquarium_in_sequence()

    mock_finalize.assert_called_once()


@patch(
    "zebtrack.coordinators.sequential_processing_coordinator.SequentialProcessingCoordinator._start_single_aquarium_for_sequential"
)
def test_process_next_aquarium_in_sequence_next(mock_start_single, coordinator):
    mock_aquarium = MagicMock()
    coordinator._sequential_context = {
        "current_index": 0,
        "total": 2,
        "aquariums": [mock_aquarium, MagicMock()],
        "video_path": "test.mp4",
    }

    coordinator._process_next_aquarium_in_sequence()

    mock_start_single.assert_called_once_with(mock_aquarium, coordinator._sequential_context)


def test_process_next_aquarium_in_sequence_no_context(coordinator):
    coordinator._sequential_context = None
    # Should not crash
    coordinator._process_next_aquarium_in_sequence()


@patch("zebtrack.core.video.processing_worker.ProcessingWorker")
def test_start_single_aquarium_for_sequential(mock_worker_class, coordinator):
    mock_worker_instance = MagicMock()
    mock_worker_class.return_value = mock_worker_instance

    mock_aquarium = MagicMock()
    mock_aquarium.id = 0
    mock_aquarium.polygon = []

    mock_zone_data = MagicMock()
    mock_zone_data.video_width = 100
    mock_zone_data.video_height = 100
    mock_zone_data.to_zone_data.return_value = MagicMock(
        polygon=[], roi_polygons=[], roi_names=[], roi_colors=[], metadata={}
    )

    ctx = {
        "video_path": "test.mp4",
        "multi_zone_data": mock_zone_data,
        "single_video_config": {"analysis_interval_frames": 2, "display_interval_frames": 2},
        "current_index": 0,
    }

    coordinator.project_manager.resolve_results_directory.return_value = "res_dir"

    # We must patch cv2.VideoCapture so it doesn't try to open test.mp4
    with patch("cv2.VideoCapture"):
        coordinator._start_single_aquarium_for_sequential(mock_aquarium, ctx)

    mock_worker_class.assert_called_once()
    mock_worker_instance.start_in_thread.assert_called_once()
    coordinator.detector_service.configure_zones.assert_called_once()


@patch("zebtrack.core.video.processing_worker.ProcessingWorker")
def test_sequential_aquarium_error_names_the_failing_video(mock_worker_class, coordinator):
    """``on_error`` receives ``(exception, experiment_id)``; the warning must say which video."""
    from structlog.testing import capture_logs

    zone_data = MagicMock(video_width=100, video_height=100)
    zone_data.to_zone_data.return_value = MagicMock(
        polygon=[], roi_polygons=[], roi_names=[], roi_colors=[], metadata={}
    )
    aquarium = MagicMock(id=1, polygon=[])
    ctx = {"video_path": "test.mp4", "multi_zone_data": zone_data, "current_index": 0}
    coordinator.project_manager.resolve_results_directory.return_value = "res_dir"

    with patch("cv2.VideoCapture"):
        coordinator._start_single_aquarium_for_sequential(aquarium, ctx)

    callbacks = mock_worker_class.call_args.kwargs["callbacks"]
    with capture_logs() as logs:
        callbacks.on_error(RuntimeError("decode failed"), "Dia_2_CECT_4")

    (warning,) = [e for e in logs if e["event"] == "processing_coordinator.sequential.aq_error"]
    assert warning["video"] == "Dia_2_CECT_4"
    assert warning["aquarium"] == 1
    assert warning["error"] == "decode failed"


@patch("zebtrack.core.video.processing_worker.ProcessingWorker")
def test_sequential_aquarium_ships_the_project_weight(mock_worker_class, coordinator, tmp_path):
    """Each sequential pass runs a worker too: it must load the PROJECT's weight."""
    rat = tmp_path / "best_det_topdown_rat_v1.pt"
    rat.write_bytes(b"rat")
    weight_manager = coordinator.detector_service.weight_manager
    weight_manager.weights = {rat.name: {"path": str(rat), "type": "det"}}
    weight_manager.get_weight_sha256.return_value = "b" * 64
    coordinator.project_manager.project_data = {
        "model_selection": {"animal_method": "det"},
        "model_overrides": {"slot_weights": {"det:zebrafish": rat.name}},
        "use_openvino": False,
    }
    coordinator.project_manager.resolve_results_directory.return_value = "res_dir"
    zone_data = MagicMock(video_width=100, video_height=100)
    zone_data.to_zone_data.return_value = MagicMock(
        polygon=[], roi_polygons=[], roi_names=[], roi_colors=[], metadata={}
    )
    aquarium = MagicMock(id=0, polygon=[])
    ctx = {"video_path": "test.mp4", "multi_zone_data": zone_data, "current_index": 0}

    with patch("cv2.VideoCapture"):
        coordinator._start_single_aquarium_for_sequential(aquarium, ctx)

    context = mock_worker_class.call_args.kwargs["context"]
    assert context.model_spec.model_path == str(rat)
    assert context.model_spec.weight_sha256 == "b" * 64


def test_register_sequential_aquarium_output_success(coordinator):
    mock_entry: dict[str, Any] = {"existing": "data"}
    coordinator.project_manager.find_video_entry.return_value = mock_entry
    coordinator.project_manager.project_path = "some_path"

    # We need to mock os.listdir to pretend there are parquet files
    with patch("os.listdir", return_value=["3_CoordMovimento.parquet"]):
        coordinator._register_sequential_aquarium_output(0, "test.mp4", "res_dir", {"group": "g1"})

    assert "multi_aquarium_outputs" in mock_entry
    assert "0" in mock_entry["multi_aquarium_outputs"]
    assert mock_entry["multi_aquarium_outputs"]["0"]["group"] == "g1"
    coordinator.project_manager.save_project.assert_called_once()


def test_register_sequential_aquarium_output_no_entry(coordinator):
    coordinator.project_manager.find_video_entry.return_value = None

    coordinator._register_sequential_aquarium_output(0, "test.mp4", "res_dir", {"group": "g1"})

    coordinator.project_manager.save_project.assert_not_called()


def test_handle_sequential_multi_aquarium(coordinator):
    coordinator._sequential_context = {"video_path": "test.mp4"}

    assert coordinator._handle_sequential_multi_aquarium("test.mp4") is True
    assert coordinator._handle_sequential_multi_aquarium("other.mp4") is False


def test_handle_sequential_single_video_start(coordinator):
    mock_zone_data = MagicMock()
    mock_zone_data.sequential_processing = True

    coordinator._start_sequential_multi_aquarium_processing = MagicMock()

    assert coordinator._handle_sequential_single_video_start("test.mp4", mock_zone_data, {}) is True
    coordinator._start_sequential_multi_aquarium_processing.assert_called_once()


def test_handle_sequential_single_video_start_false(coordinator):
    mock_zone_data = MagicMock()
    mock_zone_data.sequential_processing = False

    assert (
        coordinator._handle_sequential_single_video_start("test.mp4", mock_zone_data, {}) is False
    )


def test_finalize_sequential_processing(coordinator):
    coordinator._sequential_context = {"video_path": "test.mp4", "completed": [0], "failed": []}

    coordinator._finalize_sequential_processing()

    assert coordinator._sequential_context is None
    coordinator.state_manager.update_processing_state.assert_called_once()
    coordinator._report_coordinator.generate_project_reports.assert_called_once_with(["test.mp4"])


# --- a folder another video already uses is refused (TASK-089 S1, INVENTORY B7) ---


def _aquarium_ctx(video_path: str) -> tuple[MagicMock, dict[str, Any]]:
    aquarium = MagicMock(id=0, polygon=[], group="CTRL", subject_id="1", day=1)
    zones = MagicMock(video_width=100, video_height=100)
    zones.to_zone_data.return_value = MagicMock(
        polygon=[], roi_polygons=[], roi_names=[], roi_colors=[], metadata={}
    )
    ctx = {
        "video_path": video_path,
        "multi_zone_data": zones,
        "single_video_config": {"analysis_interval_frames": 2, "display_interval_frames": 2},
        "current_index": 0,
        "completed": [],
        "failed": [],
    }
    return aquarium, ctx


@patch(
    "zebtrack.coordinators.sequential_processing_coordinator.SequentialProcessingCoordinator._process_next_aquarium_in_sequence"
)
@patch("zebtrack.core.video.processing_worker.ProcessingWorker")
def test_an_aquarium_whose_folder_holds_another_videos_results_is_refused(
    mock_worker_class, mock_next, coordinator, tmp_path
):
    folder = tmp_path / "Grupo_CTRL" / "Dia_01" / "Sujeito_01"
    folder.mkdir(parents=True)
    (folder / "3_CoordMovimento_DAY1_aq1.parquet").write_bytes(b"t")
    (folder / "4_Relatorio_CTRL_1_Dia1.docx").write_bytes(b"r")
    coordinator.project_manager.resolve_results_directory.return_value = folder
    coordinator.project_manager.get_all_videos.return_value = []
    coordinator.root = None
    aquarium, ctx = _aquarium_ctx("/in/DAY2.mp4")

    with patch("cv2.VideoCapture"):
        coordinator._start_single_aquarium_for_sequential(aquarium, ctx)

    mock_worker_class.assert_not_called()
    coordinator.detector_service.configure_zones.assert_not_called()
    assert ctx["failed"] == [0]
    assert ctx["current_index"] == 1
    assert ctx["refused"] == [(0, str(folder), ["3_CoordMovimento_DAY1_aq1.parquet"], None)]
    mock_next.assert_called_once()
    assert (folder / "4_Relatorio_CTRL_1_Dia1.docx").read_bytes() == b"r"


def test_foreign_results_ignore_the_videos_own_and_see_other_registered_videos(
    coordinator, tmp_path
):
    folder = tmp_path / "Sujeito_01"
    folder.mkdir()
    (folder / "3_CoordMovimento_CECT_4_aq1.parquet").write_bytes(b"t")  # own name
    (folder / "1_ProcessingArea_CECT_4_aq1.parquet").write_bytes(b"a")
    own = str(tmp_path / "Dia_2" / "CECT_4.mp4")
    homonym = str(tmp_path / "Dia_1" / "CECT_4.mp4")
    coordinator.project_manager.get_all_videos.return_value = [
        {"path": own, "multi_aquarium_outputs": {"0": {"results_dir": str(folder)}}},
        {"path": str(tmp_path / "other.mp4"), "results_dir": str(tmp_path / "elsewhere")},
    ]

    assert coordinator._foreign_aquarium_results(own, 0, folder) == []
    assert coordinator._foreign_aquarium_results(own, 0, tmp_path / "missing") == []

    coordinator.project_manager.get_all_videos.return_value.append(
        {"path": homonym, "multi_aquarium_outputs": {"0": {"results_dir": str(folder)}}}
    )
    assert coordinator._foreign_aquarium_results(own, 0, folder) == ["CECT_4.mp4"]

    coordinator.project_manager.get_all_videos.return_value = [
        {"path": str(tmp_path / "solo.mp4"), "results_dir": str(folder)}
    ]
    assert coordinator._foreign_aquarium_results(own, 0, folder) == ["solo.mp4"]


@patch("zebtrack.core.video.processing_worker.ProcessingWorker")
def test_reprocessing_the_same_video_is_not_refused(mock_worker_class, coordinator, tmp_path):
    folder = tmp_path / "Sujeito_01"
    folder.mkdir()
    (folder / "3_CoordMovimento_DAY2_aq1.parquet").write_bytes(b"t")
    coordinator.project_manager.resolve_results_directory.return_value = folder
    coordinator.project_manager.get_all_videos.return_value = [
        {"path": "/in/DAY2.mp4", "multi_aquarium_outputs": {"0": {"results_dir": str(folder)}}}
    ]
    aquarium, ctx = _aquarium_ctx("/in/DAY2.mp4")

    with patch("cv2.VideoCapture"):
        coordinator._start_single_aquarium_for_sequential(aquarium, ctx)

    mock_worker_class.assert_called_once()
    assert ctx["failed"] == [] and "refused" not in ctx


def test_the_summary_says_why_an_aquarium_was_refused(coordinator):
    coordinator._sequential_context = {
        "video_path": "DAY2.mp4",
        "completed": [1],
        "failed": [0],
        "refused": [(0, "/p/Grupo_CTRL/Dia_01/Sujeito_01", ["DAY1.mp4"], None)],
    }

    coordinator._finalize_sequential_processing()

    (event,) = [
        call.args[0]
        for call in coordinator.event_bus.publish.call_args_list
        if call.args[0].type.name == "UI_SHOW_WARNING"
    ]
    message = event.data["message"]
    assert "Aquarium 1 was not processed" in message
    assert "DAY1.mp4" in message and "/p/Grupo_CTRL/Dia_01/Sujeito_01" in message


@patch("zebtrack.core.video.processing_worker.ProcessingWorker")
def test_swapping_subjects_and_reprocessing_the_same_video_is_not_refused(
    mock_worker_class, coordinator, tmp_path
):
    """No trials. aq0 -> S1 and aq1 -> S2 were processed; the user swapped the
    subjects. Each folder now holds the OTHER aquarium of the SAME video."""
    s1, s2 = tmp_path / "Sujeito_S1", tmp_path / "Sujeito_S2"
    s1.mkdir()
    s2.mkdir()
    (s1 / "3_CoordMovimento_VID_aq1.parquet").write_bytes(b"t")
    (s2 / "3_CoordMovimento_VID_aq2.parquet").write_bytes(b"t")
    coordinator.project_manager.get_all_videos.return_value = [
        {
            "path": "/in/VID.mp4",
            "multi_aquarium_outputs": {
                "0": {"results_dir": str(s1)},
                "1": {"results_dir": str(s2)},
            },
        }
    ]

    assert coordinator._foreign_aquarium_results("/in/VID.mp4", 0, s2) == []
    assert coordinator._foreign_aquarium_results("/in/VID.mp4", 1, s1) == []

    coordinator.project_manager.resolve_results_directory.return_value = s2
    aquarium, ctx = _aquarium_ctx("/in/VID.mp4")
    with patch("cv2.VideoCapture"):
        coordinator._start_single_aquarium_for_sequential(aquarium, ctx)

    mock_worker_class.assert_called_once()
    assert ctx["failed"] == [] and "refused" not in ctx


def test_two_aquariums_of_one_video_sharing_a_design_are_not_foreign(coordinator, tmp_path):
    folder = tmp_path / "Sujeito_01"
    folder.mkdir()
    (folder / "3_CoordMovimento_VID_aq1.parquet").write_bytes(b"t")
    coordinator.project_manager.get_all_videos.return_value = []

    assert coordinator._foreign_aquarium_results("/in/VID.mp4", 1, folder) == []


def test_a_video_whose_stem_only_starts_like_this_one_is_still_foreign(coordinator, tmp_path):
    folder = tmp_path / "Sujeito_01"
    folder.mkdir()
    (folder / "3_CoordMovimento_VID-2_aq1.parquet").write_bytes(b"t")
    (folder / "3_CoordMovimento_VID_aq1_extra.parquet").write_bytes(b"t")
    coordinator.project_manager.get_all_videos.return_value = []

    assert coordinator._foreign_aquarium_results("/in/VID.mp4", 0, folder) == [
        "3_CoordMovimento_VID-2_aq1.parquet",
        "3_CoordMovimento_VID_aq1_extra.parquet",
    ]


@patch(
    "zebtrack.coordinators.sequential_processing_coordinator.SequentialProcessingCoordinator._process_next_aquarium_in_sequence"
)
@patch("zebtrack.core.video.processing_worker.ProcessingWorker")
def test_an_unreadable_aquarium_folder_fails_that_aquarium_and_the_run_goes_on(
    mock_worker_class, mock_next, coordinator, tmp_path, monkeypatch
):
    """Hub review #8: an OSError while checking the folder escaped, so the next
    aquarium never started and ``_finalize_sequential_processing`` never ran
    (``is_processing`` stayed True)."""
    from pathlib import Path

    folder = tmp_path / "Sujeito_01"
    folder.mkdir()
    real_iterdir = Path.iterdir

    def iterdir(self):
        if self == folder:
            raise PermissionError("denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    coordinator.project_manager.resolve_results_directory.return_value = folder
    coordinator.project_manager.get_all_videos.return_value = []
    coordinator.root = None
    aquarium, ctx = _aquarium_ctx("/in/VID.mp4")

    with patch("cv2.VideoCapture"):
        coordinator._start_single_aquarium_for_sequential(aquarium, ctx)

    mock_worker_class.assert_not_called()
    assert ctx["failed"] == [0] and ctx["current_index"] == 1
    assert ctx["refused"] == [(0, str(folder), [], "denied")]
    mock_next.assert_called_once()


def test_the_summary_says_an_aquarium_folder_could_not_be_read(coordinator):
    coordinator._sequential_context = {
        "video_path": "VID.mp4",
        "completed": [],
        "failed": [0],
        "refused": [(0, "/p/Sujeito_01", [], "denied")],
    }

    coordinator._finalize_sequential_processing()

    (event,) = [
        call.args[0]
        for call in coordinator.event_bus.publish.call_args_list
        if call.args[0].type.name == "UI_SHOW_WARNING"
    ]
    message = event.data["message"]
    assert "Aquarium 1 was not processed: its folder could not be read (denied)" in message
    assert "/p/Sujeito_01" in message
    assert "another video" not in message


def test_the_summary_numbers_failed_aquariums_from_one(coordinator):
    """Hub review #9: the failures list said "0" for the aquarium the next
    paragraph calls "Aquarium 1"."""
    coordinator._sequential_context = {
        "video_path": "VID.mp4",
        "completed": [1],
        "failed": [0, 2],
    }

    coordinator._finalize_sequential_processing()

    (event,) = [
        call.args[0]
        for call in coordinator.event_bus.publish.call_args_list
        if call.args[0].type.name == "UI_SHOW_WARNING"
    ]
    assert "Failures: 1, 3" in event.data["message"]


@pytest.mark.parametrize("windows", [True, False])
def test_the_own_video_name_ignores_case_only_on_windows(monkeypatch, windows):
    """Re-review #3: Windows file names are case-insensitive, and the registry check
    beside it compares with ``normcase``; the name rule must agree."""
    from zebtrack.coordinators import sequential_processing_coordinator as module

    monkeypatch.setattr(module, "_CASE_INSENSITIVE_NAMES", windows)
    own = SequentialProcessingCoordinator._own_video_trajectory("/in/vid.MP4")

    assert own.fullmatch("3_CoordMovimento_vid_aq2.parquet")
    assert bool(own.fullmatch("3_CoordMovimento_VID_aq1.parquet")) is windows
    assert own.fullmatch("3_CoordMovimento_VID-2_aq1.parquet") is None


def test_the_case_rule_is_the_platforms():
    import os

    from zebtrack.coordinators import sequential_processing_coordinator as module

    assert module._CASE_INSENSITIVE_NAMES is (os.name == "nt")


@patch("zebtrack.core.video.processing_worker.ProcessingWorker")
@pytest.mark.parametrize("project_path", ["C:/proj", None])
def test_sequential_aquarium_runs_with_the_projects_settings(
    mock_worker_class, project_path, coordinator
):
    """The worker reads the ROI rule (masks) from the settings it is handed."""
    from tests.helpers.prerecorded_pipeline import load_pristine_settings

    settings = load_pristine_settings()
    settings.video_processing.single_animal_per_aquarium = True
    session = settings.model_dump()
    coordinator.settings = settings
    coordinator.project_manager.project_path = project_path
    coordinator.project_manager.project_data = {
        "roi_settings": {"roi_inclusion_rule": "seg_overlap"},
        "single_animal_per_aquarium": False,
    }
    coordinator.project_manager.resolve_results_directory.return_value = "res_dir"
    zone_data = MagicMock(video_width=100, video_height=100)
    zone_data.to_zone_data.return_value = MagicMock(
        polygon=[], roi_polygons=[], roi_names=[], roi_colors=[], metadata={}
    )
    ctx = {"video_path": "test.mp4", "multi_zone_data": zone_data, "current_index": 0}

    with patch("cv2.VideoCapture"):
        coordinator._start_single_aquarium_for_sequential(MagicMock(id=0, polygon=[]), ctx)

    used = mock_worker_class.call_args.kwargs["context"].settings
    if project_path is None:
        assert used is settings
    else:
        assert used.roi_inclusion_rule == "seg_overlap"
        # The animal count was resolved into the session already (#649).
        assert used.video_processing.single_animal_per_aquarium is True
    assert settings.model_dump() == session
