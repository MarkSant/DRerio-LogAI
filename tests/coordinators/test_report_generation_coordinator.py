"""Tests for report_generation_coordinator.py."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from tests.helpers.object_sidecar_files import write_heartbeat_sidecar
from zebtrack.analysis.analysis_window_service import WindowResolution
from zebtrack.analysis.summary_window import SUMMARY_WINDOW_KEY
from zebtrack.coordinators.report_generation_coordinator import ReportGenerationCoordinator
from zebtrack.core.project.project_manager import ProjectManager
from zebtrack.core.state_manager import StateManager
from zebtrack.settings import Settings
from zebtrack.ui.event_bus_v2 import EventBusV2


@pytest.fixture
def mock_state_manager():
    return MagicMock(spec=StateManager)


@pytest.fixture
def mock_project_manager():
    pm = MagicMock(spec=ProjectManager)
    pm.project_path = "some/path"
    return pm


@pytest.fixture
def mock_settings():
    settings = MagicMock(spec=Settings)
    settings.video_processing = MagicMock()
    settings.video_processing.fps = 30.0
    return settings


@pytest.fixture
def mock_event_bus():
    return MagicMock(spec=EventBusV2)


@pytest.fixture
def coordinator(mock_state_manager, mock_project_manager, mock_settings, mock_event_bus):
    coord = ReportGenerationCoordinator(
        state_manager=mock_state_manager,
        project_manager=mock_project_manager,
        settings_obj=mock_settings,
        event_bus=mock_event_bus,
    )
    return coord


def test_init(coordinator):
    """Test initialization."""
    assert coordinator is not None


def test_read_trajectory_service_injected(
    mock_state_manager, mock_project_manager, mock_settings, mock_event_bus
):
    mock_traj_service = MagicMock()
    mock_traj_service.load_trajectory.return_value = pd.DataFrame({"x": [1, 2]})

    coord = ReportGenerationCoordinator(
        state_manager=mock_state_manager,
        project_manager=mock_project_manager,
        settings_obj=mock_settings,
        event_bus=mock_event_bus,
        trajectory_data_service=mock_traj_service,
    )

    df = coord._read_trajectory(Path("test.parquet"))
    mock_traj_service.load_trajectory.assert_called_once_with("test.parquet")
    assert not df.empty


def test_generate_project_reports_empty(coordinator):
    coordinator.generate_project_reports([])
    coordinator.event_bus.publish.assert_not_called()


@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator.generate_parquet_summaries"
)
def test_generate_project_reports_success(mock_gen_summaries, coordinator, mock_project_manager):
    mock_project_manager.find_video_entry.return_value = {"path": "test.mp4"}

    with patch.object(coordinator, "_generate_single_video_reports") as mock_gen_single:
        with patch.object(coordinator, "_ensure_analysis_service_ready") as mock_ensure:
            with patch.object(coordinator, "_finalize_report_generation") as mock_finalize:
                coordinator.generate_project_reports(["test.mp4"])

                mock_gen_summaries.assert_called_once()
                mock_ensure.assert_called_once()
                mock_gen_single.assert_called_once_with("test.mp4")
                mock_finalize.assert_called_once_with(1, [])


@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator.generate_parquet_summaries"
)
def test_generate_project_reports_error(mock_gen_summaries, coordinator, mock_project_manager):
    mock_project_manager.find_video_entry.return_value = {"path": "test.mp4"}

    with patch.object(
        coordinator, "_generate_single_video_reports", side_effect=ValueError("Test error")
    ):
        with patch.object(coordinator, "_ensure_analysis_service_ready"):
            with patch.object(coordinator, "_finalize_report_generation") as mock_finalize:
                coordinator.generate_project_reports(["test.mp4"])
                mock_finalize.assert_called_once()
                assert len(mock_finalize.call_args[0][1]) == 1
                assert "Test error" in mock_finalize.call_args[0][1][0]


def test_generate_single_video_reports_no_entry(coordinator, mock_project_manager):
    mock_project_manager.find_video_entry.return_value = None
    coordinator._generate_single_video_reports("test.mp4")
    # Should just return without doing anything


@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator._generate_multi_aquarium_reports"
)
def test_generate_single_video_reports_multi(mock_multi, coordinator, mock_project_manager):
    entry: dict[str, Any] = {"metadata": {}, "multi_aquarium_outputs": {"0": {}}}
    mock_project_manager.find_video_entry.return_value = entry

    coordinator._generate_single_video_reports("test.mp4")
    mock_multi.assert_called_once_with("test.mp4", "test", entry, entry["multi_aquarium_outputs"])


@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator._generate_standard_report"
)
def test_generate_single_video_reports_standard(mock_std, coordinator, mock_project_manager):
    entry: dict[str, Any] = {"metadata": {}}
    mock_project_manager.find_video_entry.return_value = entry

    coordinator._generate_single_video_reports("test.mp4")
    mock_std.assert_called_once_with("test.mp4", "test", entry, entry["metadata"])


def test_finalize_report_generation_success(coordinator):
    coordinator._progress_coordinator = MagicMock()
    coordinator._progress_coordinator._is_batch_processing.return_value = False

    coordinator._finalize_report_generation(1, [])
    # _publish_event calls UI_SHOW_INFO
    assert coordinator.event_bus.publish.call_count == 2


def test_finalize_report_generation_errors(coordinator):
    coordinator._progress_coordinator = MagicMock()
    coordinator._progress_coordinator._is_batch_processing.return_value = False

    coordinator._finalize_report_generation(1, ["Error1"])
    # _publish_event calls UI_SHOW_WARNING
    assert coordinator.event_bus.publish.call_count == 2


@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator._process_summary_video"
)
def test_generate_parquet_summaries(mock_process, coordinator):
    mock_process.side_effect = [
        ("completed", "msg", "path", True),
        ("failed", "msg", "path", False),
        ("skipped", "msg", "path", False),
    ]
    entries = [{"path": "1.mp4"}, {"path": "2.mp4"}, {"path": "3.mp4"}]
    with patch.object(coordinator, "_find_project_roi_names") as mock_find:
        mock_find.return_value = ["ROI1"]
        coordinator.generate_parquet_summaries(entries)
        assert mock_process.call_count == 3
        assert [c.args for c in mock_process.call_args_list] == [
            (entry, ["ROI1"]) for entry in entries
        ]
        coordinator.project_manager.save_project.assert_called_once()


def test_process_summary_video_no_path(coordinator):
    with patch.object(coordinator, "_ensure_analysis_service_ready"):
        status, msg, path, changed = coordinator._process_summary_video({})
        assert status == "skipped"
        assert path is None


@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator._process_multi_summary_video"
)
def test_process_summary_video_multi(mock_multi, coordinator):
    video = {"path": "test.mp4", "multi_aquarium_outputs": {"0": {}}}
    mock_multi.return_value = ("completed", "msg", "path", True)
    with patch.object(coordinator, "_create_project_settings_snapshot"):
        with patch.object(coordinator, "_ensure_analysis_service_ready"):
            status, msg, path, changed = coordinator._process_summary_video(video)
            assert status == "completed"
            mock_multi.assert_called_once()


@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator._process_standard_summary_video"
)
def test_process_summary_video_standard(mock_std, coordinator):
    video = {"path": "test.mp4"}
    mock_std.return_value = ("completed", "msg", "path", True)
    with patch.object(coordinator, "_create_project_settings_snapshot") as snapshot:
        with patch.object(coordinator, "_ensure_analysis_service_ready"):
            status, msg, path, changed = coordinator._process_summary_video(video, ["ROI1"])
            assert status == "completed"
            # The PROJECT snapshot (built from the injected settings) is what the
            # summary is computed with -- never a caller-supplied settings object.
            mock_std.assert_called_once_with(
                video, "test", "test.mp4", snapshot.return_value, ["ROI1"]
            )


@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator._process_single_aquarium_in_multi"
)
def test_generate_multi_aquarium_reports(mock_single, coordinator, mock_project_manager):
    coordinator._ensure_analysis_service_ready = MagicMock()
    coordinator.analysis_service = MagicMock()
    mock_project_manager.get_multi_aquarium_zone_data.return_value = MagicMock()
    coordinator._generate_multi_aquarium_reports("path", "exp_id", {}, {"0": {}, "1": {}})
    assert mock_single.call_count == 2


def test_process_single_aquarium_in_multi_no_traj(coordinator):
    coordinator._process_single_aquarium_in_multi(
        "path", "exp_id", {}, 0, {}, None, {}, 30.0, 100, 100, {}
    )


@patch("os.path.exists", return_value=True)
@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator._read_trajectory"
)
@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator._build_aquarium_report_base"
)
@patch(
    "zebtrack.coordinators.report_generation_coordinator.ReportGenerationCoordinator._export_individual_outputs"
)
def test_process_single_aquarium_in_multi_success(
    mock_export, mock_build, mock_read, mock_exists, coordinator
):
    import pandas as pd

    out_info = {"results_dir": "dir", "parquet_files": {"trajectory": "traj.parquet"}}
    mock_read.return_value = pd.DataFrame(
        {"x": [1, 2], "y": [3, 4], "width": [100, 100], "height": [100, 100]}
    )
    coordinator.analysis_service = MagicMock()
    coordinator._process_single_aquarium_in_multi(
        "path", "exp_id", {}, 0, out_info, None, {}, 30.0, 100, 100, {}
    )
    mock_read.assert_called_once()
    mock_build.assert_called_once()
    coordinator.analysis_service.run_full_analysis_as_dto.assert_called_once()
    mock_export.assert_called_once()


class TestGenerateStandardReport:
    def test_missing_trajectory(self, coordinator, mock_project_manager):
        mock_project_manager.resolve_results_directory.return_value = "nonexistent_dir"
        with patch("os.path.exists", return_value=False):
            coordinator._generate_standard_report("video.mp4", "exp1", {}, {})
            mock_project_manager.register_processing_outputs.assert_not_called()

    @patch("os.path.exists", return_value=True)
    @patch("os.makedirs")
    def test_standard_report_success(
        self, mock_mkdirs, mock_exists, coordinator, mock_project_manager
    ):
        coordinator._read_trajectory = MagicMock(
            return_value=pd.DataFrame({"x": [10.0], "y": [20.0]})
        )
        mock_zone = MagicMock(
            polygon=[[0, 0], [100, 0], [100, 100], [0, 100]],
            roi_polygons=[],
            roi_names=[],
            roi_colors=[],
        )
        mock_project_manager.get_zone_data.return_value = mock_zone
        mock_project_manager.resolve_results_directory.return_value = "/results"
        coordinator._probe_video_dimensions = MagicMock(return_value=(100, 100))
        coordinator._compute_local_space_geometry = MagicMock(return_value=(0, 0, 100, 100))
        coordinator._collect_rois_for_standard = MagicMock(return_value=({}, {}))
        coordinator._normalize_df_to_local_space = MagicMock(
            return_value=pd.DataFrame({"x": [10.0], "y": [20.0]})
        )
        coordinator._resolve_pixel_cm = MagicMock(return_value=(10.0, 10.0))
        coordinator._prepare_background_image = MagicMock(return_value="bg.png")

        mock_analysis_service = MagicMock()
        mock_analysis_service.run_full_analysis_as_dto.return_value = MagicMock()
        coordinator.analysis_service = mock_analysis_service

        coordinator._export_individual_outputs = MagicMock(
            return_value={"docx": "rep.docx", "xlsx": "rep.xlsx"}
        )

        coordinator._generate_standard_report("video.mp4", "exp1", {}, {"group": "G1"})

        mock_analysis_service.run_full_analysis_as_dto.assert_called_once()
        mock_project_manager.register_processing_outputs.assert_called_once_with(
            video_path="video.mp4",
            results_dir=str(Path("/results")),
            report_path="rep.docx",
            summary_excel="rep.xlsx",
        )


class TestStandardReportReadsTheWorkerFolder:
    """The individual report looks where the worker wrote, not in a re-derived folder.

    Regression: in a project without a design, ``_generate_standard_report`` filled in
    ``single_video``/1/1 and looked in an empty ``Grupo_single_video/Dia_01/Sujeito_01``,
    so no ``4_Relatorio_*`` was ever written.
    """

    @staticmethod
    def _stub_analysis(coordinator):
        coordinator._read_trajectory = MagicMock(
            return_value=pd.DataFrame({"x": [1.0], "y": [2.0]})
        )
        coordinator._probe_video_dimensions = MagicMock(return_value=(100, 100))
        coordinator._compute_local_space_geometry = MagicMock(return_value=(0, 0, 100, 100))
        coordinator._collect_rois_for_standard = MagicMock(return_value=({}, {}))
        coordinator._normalize_df_to_local_space = MagicMock(side_effect=lambda df, *a: df)
        coordinator._resolve_pixel_cm = MagicMock(return_value=(10.0, 10.0))
        coordinator._prepare_background_image = MagicMock(return_value="bg.png")
        coordinator.analysis_service = MagicMock()
        coordinator._export_individual_outputs = MagicMock(
            return_value={"docx": "rep.docx", "xlsx": "rep.xlsx"}
        )

    def test_report_is_generated_from_the_stored_results_dir(
        self, coordinator, mock_project_manager, tmp_path
    ):
        results = tmp_path / "Grupo_Sem_Grupo" / "Dia_Indefinido" / "Sujeito_Indefinido"
        results.mkdir(parents=True)
        trajectory = results / "3_CoordMovimento_exp1.parquet"
        trajectory.write_text("x")
        entry = {"results_dir": str(results), "metadata": {}}
        mock_project_manager.get_zone_data.return_value = MagicMock(polygon=[])
        mock_project_manager.project_data = {}
        self._stub_analysis(coordinator)

        coordinator._generate_standard_report(str(tmp_path / "exp1.mp4"), "exp1", entry, {})

        mock_project_manager.resolve_results_directory.assert_not_called()
        coordinator._read_trajectory.assert_called_once_with(str(trajectory))
        coordinator._export_individual_outputs.assert_called_once()
        assert coordinator._export_individual_outputs.call_args.args[1] == str(results)
        mock_project_manager.register_processing_outputs.assert_called_once_with(
            video_path=str(tmp_path / "exp1.mp4"),
            results_dir=str(results),
            report_path="rep.docx",
            summary_excel="rep.xlsx",
        )
        # The report metadata carries no invented design.
        metadata = coordinator.analysis_service.run_full_analysis_as_dto.call_args.kwargs[
            "metadata"
        ]
        assert "group" not in metadata
        assert "subject" not in metadata

    def test_the_registered_trajectory_is_used_when_the_folder_has_none(
        self, coordinator, mock_project_manager, tmp_path
    ):
        elsewhere = tmp_path / "elsewhere" / "3_CoordMovimento_exp1.parquet"
        elsewhere.parent.mkdir()
        elsewhere.write_text("x")
        results = tmp_path / "results"
        entry = {"results_dir": str(results), "parquet_files": {"trajectory": str(elsewhere)}}
        mock_project_manager.get_zone_data.return_value = MagicMock(polygon=[])
        mock_project_manager.project_data = {}
        self._stub_analysis(coordinator)

        coordinator._generate_standard_report("exp1.mp4", "exp1", entry, {})

        coordinator._read_trajectory.assert_called_once_with(str(elsewhere))

    def test_missing_trajectory_creates_no_placeholder_folder(
        self, coordinator, mock_project_manager, tmp_path
    ):
        mock_project_manager.resolve_results_directory.return_value = tmp_path / "video_x"

        coordinator._generate_standard_report("x.mp4", "x", {"metadata": {}}, {})

        assert not (tmp_path / "video_x").exists()
        mock_project_manager.register_processing_outputs.assert_not_called()
        mock_project_manager.resolve_results_directory.assert_called_once_with(
            experiment_id="x", video_path="x.mp4", metadata=None
        )


class TestGeometryAndMetadataHelpers:
    def test_extract_metadata_from_config(self, coordinator):
        config = {
            "group": "Control",
            "group_display_name": "Control Group",
            "day": "1",
            "subject": "Fish1",
            "aquarium_width_cm": 30.0,
            "aquarium_height_cm": 15.0,
        }
        meta = coordinator._extract_metadata_from_config(config)
        assert meta["group"] == "Control"
        assert meta["group_display_name"] == "Control Group"
        assert meta["day"] == "1"
        assert meta["subject"] == "Fish1"
        assert meta["aquarium_width_cm"] == 30.0
        assert meta["aquarium_height_cm"] == 15.0

    def test_compute_local_space_geometry(self, coordinator):
        poly = [[10, 20], [110, 20], [110, 120], [10, 120]]
        off_x, off_y, loc_w, loc_h = coordinator._compute_local_space_geometry(poly, 200, 200)
        assert off_x == 10
        assert off_y == 20
        assert loc_w == 100
        assert loc_h == 100

    def test_normalize_df_to_local_space(self, coordinator):
        df = pd.DataFrame(
            {
                "x_center_px": [15.0, 5.0, 150.0],
                "y_center_px": [25.0, 5.0, 150.0],
                "x_cm": [1.0, 2.0, 3.0],
            }
        )
        res_df = coordinator._normalize_df_to_local_space(
            df, offset_x=10.0, offset_y=20.0, w=100.0, h=100.0
        )
        # x_cm should be dropped
        assert "x_cm" not in res_df.columns
        # Shifted by (10, 20) and clamped to [0, 100]
        assert res_df["x_center_px"].iloc[0] == 5.0
        assert res_df["x_center_px"].iloc[1] == 0.0
        assert res_df["x_center_px"].iloc[2] == 100.0
        assert res_df["y_center_px"].iloc[0] == 5.0
        assert res_df["y_center_px"].iloc[1] == 0.0
        assert res_df["y_center_px"].iloc[2] == 100.0


class TestMultiSummaryProcessing:
    def test_process_multi_summary_video_no_zone_data(self, coordinator, mock_project_manager):
        mock_project_manager.get_multi_aquarium_zone_data.return_value = None
        status, msg, path, changed = coordinator._process_multi_summary_video(
            {}, "exp1", "video.mp4", {"0": {}}, coordinator.settings, []
        )
        assert status == "skipped"
        assert "multi-aquarium data missing" in msg

    def test_process_multi_summary_video_completed(self, coordinator, mock_project_manager):
        mock_project_manager.get_multi_aquarium_zone_data.return_value = MagicMock()
        coordinator._process_one_aquarium_summary = MagicMock(return_value="/results/sum.parquet")
        video_entry: dict[str, Any] = {}
        status, msg, path, changed = coordinator._process_multi_summary_video(
            video_entry, "exp1", "video.mp4", {"0": {}}, coordinator.settings, []
        )
        assert status == "completed"
        assert path == "/results/sum.parquet"
        assert changed is True
        assert video_entry["has_complete_data"] is True

    def test_process_multi_summary_video_exception(self, coordinator, mock_project_manager):
        mock_project_manager.get_multi_aquarium_zone_data.side_effect = RuntimeError("DB error")
        status, msg, path, changed = coordinator._process_multi_summary_video(
            {}, "exp1", "video.mp4", {"0": {}}, coordinator.settings, []
        )
        assert status == "failed"
        assert "DB error" in msg


class TestProcessOneAquariumSummary:
    def test_trajectory_file_missing_returns_none(self, coordinator):
        res = coordinator._process_one_aquarium_summary(
            {}, "exp1", "v.mp4", 0, {"parquet_files": {}}, MagicMock(), coordinator.settings, []
        )
        assert res is None

    def test_aquarium_not_in_multi_zone(self, coordinator, tmp_path):
        traj_p = tmp_path / "traj.parquet"
        traj_p.write_text("data")
        multi_zone = MagicMock(aquariums=[])

        res = coordinator._process_one_aquarium_summary(
            {},
            "exp1",
            "v.mp4",
            0,
            {"parquet_files": {"trajectory": str(traj_p)}},
            multi_zone,
            coordinator.settings,
            [],
        )
        assert res is None

    def test_empty_dataframe_returns_none(self, coordinator, tmp_path):
        traj_p = tmp_path / "traj.parquet"
        traj_p.write_text("data")
        mock_aq = MagicMock(id=0)
        multi_zone = MagicMock(aquariums=[mock_aq])
        coordinator._read_trajectory = MagicMock(return_value=pd.DataFrame())

        res = coordinator._process_one_aquarium_summary(
            {},
            "exp1",
            "v.mp4",
            0,
            {"parquet_files": {"trajectory": str(traj_p)}},
            multi_zone,
            coordinator.settings,
            [],
        )
        assert res is None

    def test_process_one_aquarium_summary_success(self, coordinator, tmp_path):
        traj_p = tmp_path / "traj.parquet"
        traj_p.write_text("data")
        mock_aq = MagicMock(
            id=0,
            polygon=[[0, 0], [10, 0], [10, 10], [0, 10]],
            roi_polygons=[],
            roi_names=[],
            roi_colors=[],
        )
        multi_zone = MagicMock(aquariums=[mock_aq])
        df = pd.DataFrame({"x": [1, 2], "y": [3, 4], "time": [0.1, 0.2]})
        coordinator.project_manager.project_data = {"calibration": {}}
        coordinator._read_trajectory = MagicMock(return_value=df)
        coordinator._prepare_summary_geometry = MagicMock(
            return_value=(10.0, 10.0, [[0, 0], [10, 10]], 480, [], [], {})
        )

        mock_reporter = MagicMock()
        mock_reporter.generate_reports.return_value = {
            "summary_parquet": str(tmp_path / "sum.parquet")
        }

        with (
            patch("zebtrack.analysis.reporters.ReporterContext", return_value=MagicMock()),
            patch("zebtrack.analysis.reporters.ParquetSummaryReporter", return_value=mock_reporter),
        ):
            out_info = {
                "results_dir": str(tmp_path),
                "parquet_files": {"trajectory": str(traj_p)},
                "group": "G1",
                "subject_id": "S1",
                "day": "1",
            }
            video_entry: dict[str, Any] = {"multi_aquarium_outputs": {"0": {"parquet_files": {}}}}
            res = coordinator._process_one_aquarium_summary(
                video_entry, "exp1", "v.mp4", 0, out_info, multi_zone, coordinator.settings, []
            )
            expected_summary_path = str(tmp_path / "exp1_aq1_summary.parquet")
            assert res == expected_summary_path
            assert (
                video_entry["multi_aquarium_outputs"]["0"]["parquet_files"]["summary"]
                == expected_summary_path
            )


class TestReportHelpersAndOutputs:
    def test_collect_rois_for_aquarium(self, coordinator):
        mock_aq = MagicMock(
            id=0,
            roi_polygons=[[[10, 20], [30, 20], [30, 40], [10, 40]]],
            roi_names=["ZoneA"],
            roi_colors=["#ff0000"],
        )
        mock_zone_data = MagicMock(aquariums=[mock_aq])

        rois, colors = coordinator._collect_rois_for_aquarium(mock_zone_data, 0, 10.0, 20.0)

        assert len(rois) == 1
        assert rois[0].name == "ZoneA"
        assert colors["ZoneA"] == "#ff0000"

    def test_collect_rois_for_standard(self, coordinator):
        mock_zone_data = MagicMock(
            roi_polygons=[[[15, 25], [35, 25], [35, 45], [15, 45]]],
            roi_names=["StandardZone"],
            roi_colors=["#00ff00"],
        )

        rois, colors = coordinator._collect_rois_for_standard(mock_zone_data, 5.0, 5.0)

        assert len(rois) == 1
        assert rois[0].name == "StandardZone"
        assert colors["StandardZone"] == "#00ff00"

    def test_resolve_pixel_cm(self, coordinator):
        meta = {"aquarium_width_cm": 20.0, "aquarium_height_cm": 10.0}
        calib: dict[str, Any] = {}
        px_x, px_y = coordinator._resolve_pixel_cm(meta, calib, loc_w=200.0, loc_h=100.0)

        assert px_x == 10.0
        assert px_y == 10.0

    def test_prepare_background_image_success(self, coordinator, tmp_path):
        dummy_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        coordinator._extract_cropped_background_frame = MagicMock(return_value=dummy_frame)
        coordinator._frame_extractor = MagicMock()

        bg_path = coordinator._prepare_background_image(
            "video.mp4", "exp1", str(tmp_path), crop_box=(0, 0, 100, 100)
        )

        assert bg_path == str(tmp_path / "exp1_bg.png")
        coordinator._frame_extractor.save_frame.assert_called_once()

    def test_prepare_background_image_oserror_fallback(self, coordinator, tmp_path):
        dummy_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        coordinator._extract_cropped_background_frame = MagicMock(return_value=dummy_frame)
        coordinator._frame_extractor = MagicMock()
        coordinator._frame_extractor.save_frame.side_effect = OSError("Disk full")

        bg_path = coordinator._prepare_background_image(
            "video.mp4", "exp1", str(tmp_path), crop_box=(0, 0, 100, 100)
        )

        assert bg_path == "video.mp4"

    def test_export_individual_outputs(self, coordinator, tmp_path):
        mock_analysis = MagicMock()
        mock_word = MagicMock()
        mock_excel = MagicMock()

        with (
            patch(
                "zebtrack.analysis.reporters.ReporterContext.from_analysis",
                return_value=MagicMock(),
            ),
            patch("zebtrack.analysis.reporters.WordReporter", return_value=mock_word),
            patch("zebtrack.analysis.reporters.ExcelReporter", return_value=mock_excel),
        ):
            out = coordinator._export_individual_outputs(mock_analysis, str(tmp_path), "exp1")
            assert "docx" in out
            assert "xlsx" in out
            mock_word.export_individual_report.assert_called_once()
            mock_excel.export_summary.assert_called_once()

    def test_probe_video_dimensions(self, coordinator):
        coordinator._video_metadata_service = MagicMock()
        coordinator._video_metadata_service.get_video_dimensions.return_value = (1920, 1080)

        assert coordinator._probe_video_dimensions("v.mp4") == (1920, 1080)

        coordinator._video_metadata_service.get_video_dimensions.return_value = None
        assert coordinator._probe_video_dimensions("v.mp4") == (0, 0)


# ---------------------------------------------------------------------------
# Real time base: the recording's own fps, never the global setting
# ---------------------------------------------------------------------------


def _ten_fps_trajectory(n: int = 100) -> pd.DataFrame:
    """A 10 fps recording (PTS), with the pixel columns the analysis needs."""
    frames = np.arange(n)
    x = 20.0 + (frames % 40) * 1.5
    return pd.DataFrame(
        {
            "timestamp": frames / 10.0,
            "frame": frames,
            "track_id": 1,
            "x1": x - 3,
            "y1": 47.0,
            "x2": x + 3,
            "y2": 53.0,
            "x_center_px": x,
            "y_center_px": 50.0,
        }
    )


def _wire_standard_report(coordinator, mock_project_manager, df) -> None:
    coordinator._read_trajectory = MagicMock(return_value=df)
    mock_project_manager.get_zone_data.return_value = MagicMock(
        polygon=[[0, 0], [100, 0], [100, 100], [0, 100]],
        roi_polygons=[],
        roi_names=[],
        roi_colors=[],
    )
    mock_project_manager.project_data = {}
    mock_project_manager.resolve_results_directory.return_value = "/results"
    coordinator._probe_video_dimensions = MagicMock(return_value=(100, 100))
    coordinator._compute_local_space_geometry = MagicMock(return_value=(0, 0, 100, 100))
    coordinator._collect_rois_for_standard = MagicMock(return_value=([], {}))
    coordinator._normalize_df_to_local_space = MagicMock(side_effect=lambda d, *_a: d)
    coordinator._resolve_pixel_cm = MagicMock(return_value=(10.0, 10.0))
    coordinator._prepare_background_image = MagicMock(return_value="bg.png")
    coordinator._export_individual_outputs = MagicMock(
        return_value={"docx": "rep.docx", "xlsx": "rep.xlsx"}
    )


def _ledger_frame(perf_times, first_frame: int = 1) -> pd.DataFrame:
    n = len(perf_times)
    return pd.DataFrame(
        {
            "pipeline_frame": np.arange(first_frame, first_frame + n),
            "video_frame_index": np.arange(n),
            "t_capture_perf": perf_times,
            "t_capture_wall": [1_700_000_000.0 + t for t in perf_times],
            "outcome": "written",
            "is_analysis_frame": True,
            "queued_for_analysis": True,
        }
    )


class TestRealTimeBase:
    @patch("os.path.exists", return_value=True)
    @patch("os.makedirs")
    def test_standard_report_passes_the_recording_fps(
        self, _mkdirs, _exists, coordinator, mock_project_manager
    ):
        _wire_standard_report(coordinator, mock_project_manager, _ten_fps_trajectory())
        coordinator.analysis_service = MagicMock()

        coordinator._generate_standard_report("video.mp4", "exp1", {}, {})

        kwargs = coordinator.analysis_service.run_full_analysis_as_dto.call_args.kwargs
        assert coordinator.settings.video_processing.fps == 30.0
        assert kwargs["fps"] == pytest.approx(10.0)

    @patch("os.path.exists", return_value=True)
    @patch("os.makedirs")
    def test_settings_at_30_fps_and_pts_at_10_give_real_durations(
        self, _mkdirs, _exists, mock_state_manager, mock_project_manager, mock_event_bus
    ):
        """The mandatory case: a wrong global fps must not reach the numbers."""
        from zebtrack.analysis.analysis_service import AnalysisService
        from zebtrack.settings import load_settings

        settings = load_settings()
        settings.video_processing.fps = 30
        coordinator = ReportGenerationCoordinator(
            state_manager=mock_state_manager,
            project_manager=mock_project_manager,
            settings_obj=settings,
            event_bus=mock_event_bus,
            analysis_service=AnalysisService(settings_obj=settings),
        )
        _wire_standard_report(coordinator, mock_project_manager, _ten_fps_trajectory())
        export = coordinator._export_individual_outputs
        assert isinstance(export, MagicMock)

        coordinator._generate_standard_report("video.mp4", "exp1", {}, {})

        result = export.call_args.args[0]
        general = result.report["comportamento_geral"]
        assert general["duracao_video_s"] == pytest.approx(10.0)
        assert result.calibration_params.fps == pytest.approx(10.0)
        assert result.report["validacao"]["avisos"] == []

    def test_multi_aquarium_report_passes_the_recording_fps(self, coordinator):
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._build_aquarium_report_base = MagicMock(return_value="base")
        coordinator._export_individual_outputs = MagicMock()
        coordinator._prepare_background_image = MagicMock(return_value=None)
        coordinator.analysis_service = MagicMock()
        out_info = {"results_dir": "dir", "parquet_files": {"trajectory": "traj.parquet"}}

        with patch("os.path.exists", return_value=True):
            coordinator._process_single_aquarium_in_multi(
                "path", "exp_id", {}, 0, out_info, None, {}, 30.0, 100, 100, {}
            )

        kwargs = coordinator.analysis_service.run_full_analysis_as_dto.call_args.kwargs
        assert kwargs["fps"] == pytest.approx(10.0)

    def test_summary_context_gets_the_recording_fps(self, coordinator, tmp_path):
        traj_p = tmp_path / "traj.parquet"
        traj_p.write_text("data")
        aquarium = MagicMock(id=0, polygon=[], roi_polygons=[], roi_names=[], roi_colors=[])
        coordinator.project_manager.project_data = {"calibration": {}}
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._prepare_summary_geometry = MagicMock(
            return_value=(10.0, 10.0, [], 100, [], {}, None)
        )
        out_info = {"results_dir": str(tmp_path), "parquet_files": {"trajectory": str(traj_p)}}
        entry: dict[str, Any] = {"multi_aquarium_outputs": {"0": {"parquet_files": {}}}}

        with (
            patch("zebtrack.analysis.reporters.ReporterContext") as context,
            patch("zebtrack.analysis.reporters.ParquetSummaryReporter"),
        ):
            coordinator._process_one_aquarium_summary(
                entry,
                "exp1",
                "v.mp4",
                0,
                out_info,
                MagicMock(aquariums=[aquarium]),
                coordinator.settings,
                [],
            )

        assert context.call_args.kwargs["fps"] == pytest.approx(10.0)

    def test_without_timestamps_the_setting_is_the_fallback(self, coordinator):
        df, time_base = coordinator._resolve_report_time_base(
            pd.DataFrame({"x": [1.0, 2.0]}), None, fallback_fps=30.0
        )

        assert time_base.source == "fallback_fps"
        assert coordinator._report_fps(time_base, 30.0) == pytest.approx(30.0)
        assert list(df.columns) == ["x"]

    def test_live_session_is_retimed_from_its_ledger(self, coordinator, tmp_path):
        """Processing-clock timestamps are replaced by the capture instants."""
        _ledger_frame(list(50.0 + np.arange(10) / 20.0)).to_parquet(
            tmp_path / "6_FrameLedger_S1.parquet", index=False
        )
        anchor = {"t0_perf": 50.0, "t0_wall": 1_700_000_000.0}
        (tmp_path / "6_FrameLedger_S1_anchor.json").write_text(json.dumps(anchor), encoding="utf-8")
        # Processing clock: one second per frame, nothing like the capture.
        df = pd.DataFrame({"timestamp": np.arange(10) * 1.0, "frame": np.arange(1, 11)})

        retimed, time_base = coordinator._resolve_report_time_base(
            df, tmp_path / "3_CoordMovimento_S1.parquet", fallback_fps=30.0
        )

        assert time_base.source == "ledger"
        assert time_base.fps_video == pytest.approx(20.0)
        assert retimed["timestamp"].tolist() == pytest.approx(list(np.arange(10) / 20.0))
        assert df["timestamp"].tolist() == list(np.arange(10) * 1.0)

    def test_ledger_of_another_base_is_not_used(self, coordinator, tmp_path):
        _ledger_frame([0.0, 0.05]).to_parquet(tmp_path / "6_FrameLedger_OTHER.parquet", index=False)
        df = pd.DataFrame({"timestamp": np.arange(10) / 10.0, "frame": np.arange(1, 11)})

        _df, time_base = coordinator._resolve_report_time_base(
            df, tmp_path / "3_CoordMovimento_S1.parquet", fallback_fps=30.0
        )

        assert time_base.source == "trajectory_timestamps"

    def test_trajectory_outside_the_naming_contract_borrows_no_ledger(self, coordinator, tmp_path):
        # Same length as "3_CoordMovimento_": slicing the prefix off blindly
        # would yield base "S1" and pick up S1's ledger.
        _ledger_frame(list(np.arange(10) / 20.0)).to_parquet(
            tmp_path / "6_FrameLedger_S1.parquet", index=False
        )
        df = pd.DataFrame({"timestamp": np.arange(10) / 10.0, "frame": np.arange(1, 11)})

        _df, time_base = coordinator._resolve_report_time_base(
            df, tmp_path / "Trajectory_copy__S1.parquet", fallback_fps=30.0
        )

        assert time_base.source == "trajectory_timestamps"


def _vfr_beats(n: int = 99) -> np.ndarray:
    """~9.9 fps variable frame rate: alternating 0.09 s / 0.112 s gaps, ~9.9 s long."""
    gaps = np.where(np.arange(n - 1) % 2 == 0, 0.09, 0.112)
    return np.concatenate([[0.0], np.cumsum(gaps)])


def _real_report_coordinator(mock_state_manager, mock_project_manager, mock_event_bus):
    from zebtrack.analysis.analysis_service import AnalysisService
    from zebtrack.settings import load_settings

    settings = load_settings()
    return ReportGenerationCoordinator(
        state_manager=mock_state_manager,
        project_manager=mock_project_manager,
        settings_obj=settings,
        event_bus=mock_event_bus,
        analysis_service=AnalysisService(settings_obj=settings),
    )


class TestObjectSidecarTimeBase:
    """The 3c heartbeat next to the trajectory dates every report path."""

    def test_the_heartbeat_beats_the_trajectory_pts(self, coordinator, tmp_path):
        trajectory = tmp_path / "3_CoordMovimento_S1.parquet"
        write_heartbeat_sidecar(trajectory, _vfr_beats())

        _df, time_base = coordinator._resolve_report_time_base(
            _ten_fps_trajectory(50), trajectory, fallback_fps=30.0
        )

        assert time_base.source == "objects_heartbeat"
        assert time_base.fps_video == pytest.approx(98 / _vfr_beats()[-1])
        assert coordinator._report_fps(time_base, 30.0) == pytest.approx(time_base.fps_video)

    def test_the_heartbeat_beats_the_ledger_but_the_trajectory_is_still_retimed(
        self, coordinator, tmp_path
    ):
        _ledger_frame(list(50.0 + np.arange(10) / 20.0)).to_parquet(
            tmp_path / "6_FrameLedger_S1.parquet", index=False
        )
        anchor = {"t0_perf": 50.0, "t0_wall": 1_700_000_000.0}
        (tmp_path / "6_FrameLedger_S1_anchor.json").write_text(json.dumps(anchor), encoding="utf-8")
        trajectory = tmp_path / "3_CoordMovimento_S1.parquet"
        write_heartbeat_sidecar(trajectory, np.arange(40) / 20.0, frames=range(1, 41))
        df = pd.DataFrame({"timestamp": np.arange(10) * 1.0, "frame": np.arange(1, 11)})

        retimed, time_base = coordinator._resolve_report_time_base(
            df, trajectory, fallback_fps=30.0
        )

        assert time_base.source == "objects_heartbeat"
        assert time_base.duration_s == pytest.approx(2.0)
        assert retimed["timestamp"].tolist() == pytest.approx(list(np.arange(10) / 20.0))

    @patch("os.path.exists", return_value=True)
    @patch("os.makedirs")
    def test_standard_report_is_dated_by_the_heartbeat(
        self, _mkdirs, _exists, mock_state_manager, mock_project_manager, mock_event_bus, tmp_path
    ):
        """Real analysis: the subject was seen for 5 s of a ~10 s variable-rate session."""
        coordinator = _real_report_coordinator(
            mock_state_manager, mock_project_manager, mock_event_bus
        )
        _wire_standard_report(coordinator, mock_project_manager, _ten_fps_trajectory(50))
        mock_project_manager.resolve_results_directory.return_value = str(tmp_path)
        beats = _vfr_beats()
        write_heartbeat_sidecar(tmp_path / "3_CoordMovimento_exp1.parquet", beats)
        export = coordinator._export_individual_outputs
        assert isinstance(export, MagicMock)

        coordinator._generate_standard_report("video.mp4", "exp1", {}, {})

        result = export.call_args.args[0]
        # (t_last - t_first) + the heartbeat's median interval, not the 5 s of PTS.
        expected = beats[-1] + 0.101
        assert result.report["comportamento_geral"]["duracao_video_s"] == pytest.approx(expected)
        assert result.report["validacao"]["estatisticas"]["duration_s"] == pytest.approx(expected)
        assert result.calibration_params.fps == pytest.approx(98 / beats[-1])

    @patch("os.path.exists", return_value=True)
    @patch("os.makedirs")
    def test_standard_report_without_a_sidecar_is_unchanged(
        self, _mkdirs, _exists, mock_state_manager, mock_project_manager, mock_event_bus, tmp_path
    ):
        coordinator = _real_report_coordinator(
            mock_state_manager, mock_project_manager, mock_event_bus
        )
        _wire_standard_report(coordinator, mock_project_manager, _ten_fps_trajectory(50))
        mock_project_manager.resolve_results_directory.return_value = str(tmp_path)
        export = coordinator._export_individual_outputs
        assert isinstance(export, MagicMock)

        coordinator._generate_standard_report("video.mp4", "exp1", {}, {})

        result = export.call_args.args[0]
        assert result.report["comportamento_geral"]["duracao_video_s"] == pytest.approx(5.0)
        assert result.calibration_params.fps == pytest.approx(10.0)

    def test_multi_aquarium_report_hands_its_own_heartbeat_down(self, coordinator, tmp_path):
        trajectory = tmp_path / "3_CoordMovimento_exp_aquarium_1.parquet"
        trajectory.write_text("read through the mocked _read_trajectory")
        write_heartbeat_sidecar(trajectory, np.arange(200) / 20.0)
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._build_aquarium_report_base = MagicMock(return_value="base")
        coordinator._export_individual_outputs = MagicMock()
        coordinator._prepare_background_image = MagicMock(return_value=None)
        coordinator.analysis_service = MagicMock()
        out_info = {"results_dir": str(tmp_path), "parquet_files": {"trajectory": str(trajectory)}}

        coordinator._process_single_aquarium_in_multi(
            "path", "exp_id", {}, 0, out_info, None, {}, 30.0, 100, 100, {}
        )

        kwargs = coordinator.analysis_service.run_full_analysis_as_dto.call_args.kwargs
        assert kwargs["time_base"].source == "objects_heartbeat"
        assert kwargs["time_base"].duration_s == pytest.approx(10.0)
        assert kwargs["fps"] == pytest.approx(20.0)

    def test_summary_context_gets_the_heartbeat(self, coordinator, tmp_path):
        traj_p = tmp_path / "3_CoordMovimento_exp1_aquarium_1.parquet"
        traj_p.write_text("data")
        write_heartbeat_sidecar(traj_p, np.arange(100) / 5.0)
        aquarium = MagicMock(id=0, polygon=[], roi_polygons=[], roi_names=[], roi_colors=[])
        coordinator.project_manager.project_data = {"calibration": {}}
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._prepare_summary_geometry = MagicMock(
            return_value=(10.0, 10.0, [], 100, [], {}, None)
        )
        out_info = {"results_dir": str(tmp_path), "parquet_files": {"trajectory": str(traj_p)}}
        entry: dict[str, Any] = {"multi_aquarium_outputs": {"0": {"parquet_files": {}}}}

        with (
            patch("zebtrack.analysis.reporters.ReporterContext") as context,
            patch("zebtrack.analysis.reporters.ParquetSummaryReporter"),
        ):
            coordinator._process_one_aquarium_summary(
                entry,
                "exp1",
                "v.mp4",
                0,
                out_info,
                MagicMock(aquariums=[aquarium]),
                coordinator.settings,
                [],
            )

        kwargs = context.call_args.kwargs
        assert kwargs["time_base"].source == "objects_heartbeat"
        assert kwargs["fps"] == pytest.approx(5.0)


_RESOLVE = "zebtrack.coordinators.report_generation_coordinator.resolve_analysis_window"


def _frame_window_spec() -> dict:
    from zebtrack.core.conditions import FrameReached, WindowSpec

    spec = WindowSpec(start=FrameReached(frame=20), stop=FrameReached(frame=60))
    return spec.model_dump(mode="json", by_alias=True)


class TestAnalysisWindowWiring:
    """Every report entry resolves the window the same way (ADR-011)."""

    @patch("os.path.exists", return_value=True)
    @patch("os.makedirs")
    def test_standard_report_applies_the_project_window(
        self, _mkdirs, _exists, mock_state_manager, mock_project_manager, mock_event_bus
    ):
        from zebtrack.analysis.analysis_service import AnalysisService
        from zebtrack.settings import load_settings

        settings = load_settings()
        coordinator = ReportGenerationCoordinator(
            state_manager=mock_state_manager,
            project_manager=mock_project_manager,
            settings_obj=settings,
            event_bus=mock_event_bus,
            analysis_service=AnalysisService(settings_obj=settings),
        )
        _wire_standard_report(coordinator, mock_project_manager, _ten_fps_trajectory())
        mock_project_manager.project_data = {"analysis_window": _frame_window_spec()}
        export = coordinator._export_individual_outputs
        assert isinstance(export, MagicMock)

        coordinator._generate_standard_report("video.mp4", "exp1", {}, {})

        window = export.call_args.args[0].report["analysis_window"]
        assert window["start"]["frame"] == 20
        assert window["stop"]["frame"] == 60
        assert window["window_duration_s"] == pytest.approx(4.0)

    @patch("os.path.exists", return_value=True)
    @patch("os.makedirs")
    def test_standard_report_without_window_stays_whole(
        self, _mkdirs, _exists, coordinator, mock_project_manager
    ):
        _wire_standard_report(coordinator, mock_project_manager, _ten_fps_trajectory())
        coordinator.analysis_service = MagicMock()

        coordinator._generate_standard_report("video.mp4", "exp1", {}, {})

        kwargs = coordinator.analysis_service.run_full_analysis_as_dto.call_args.kwargs
        assert kwargs["window"] is None

    def test_multi_aquarium_report_gets_its_own_window(self, coordinator):
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._build_aquarium_report_base = MagicMock(return_value="base")
        coordinator._export_individual_outputs = MagicMock()
        coordinator._prepare_background_image = MagicMock(return_value=None)
        coordinator.analysis_service = MagicMock()
        out_info = {"results_dir": "dir", "parquet_files": {"trajectory": "aq2/traj.parquet"}}
        sentinel = object()

        with (
            patch("os.path.exists", return_value=True),
            patch(_RESOLVE, return_value=sentinel) as r,
        ):
            coordinator._process_single_aquarium_in_multi(
                "path", "exp_id", {}, 1, out_info, None, {}, 30.0, 100, 100, {}
            )

        assert r.call_args.args[1] == "aq2/traj.parquet"
        assert r.call_args.kwargs["aquarium_id"] == 1
        kwargs = coordinator.analysis_service.run_full_analysis_as_dto.call_args.kwargs
        assert kwargs["window"] is sentinel

    def test_multi_aquarium_summary_gets_its_own_window(self, coordinator, tmp_path):
        traj_p = tmp_path / "traj.parquet"
        traj_p.write_text("data")
        aquarium = MagicMock(id=0, polygon=[], roi_polygons=[], roi_names=[], roi_colors=[])
        coordinator.project_manager.project_data = {"calibration": {}}
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._prepare_summary_geometry = MagicMock(
            return_value=(10.0, 10.0, [], 100, [], {}, None)
        )
        out_info = {"results_dir": str(tmp_path), "parquet_files": {"trajectory": str(traj_p)}}
        entry: dict[str, Any] = {"multi_aquarium_outputs": {"0": {"parquet_files": {}}}}
        sentinel = WindowResolution(status="complete", spec_hash="sha256:" + "0" * 64)

        with (
            patch("zebtrack.analysis.reporters.ReporterContext") as context,
            patch("zebtrack.analysis.reporters.ParquetSummaryReporter"),
            patch(_RESOLVE, return_value=sentinel) as r,
        ):
            coordinator._process_one_aquarium_summary(
                entry,
                "exp1",
                "v.mp4",
                0,
                out_info,
                MagicMock(aquariums=[aquarium]),
                coordinator.settings,
                [],
            )

        assert r.call_args.kwargs["aquarium_id"] == 0
        assert context.call_args.kwargs["window"] is sentinel

    def test_standard_summary_gets_the_window(self, coordinator, tmp_path):
        traj_p = tmp_path / "3_CoordMovimento_exp1.parquet"
        traj_p.write_text("data")
        pm = coordinator.project_manager
        pm.project_data = {"calibration": {}}
        pm.resolve_results_directory.return_value = str(tmp_path)
        pm.get_metadata_for_experiment.return_value = {"experiment_id": "exp1"}
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._resolve_summary_zone_data = MagicMock(
            return_value=MagicMock(polygon=[], roi_polygons=[], roi_names=[], roi_colors=[])
        )
        coordinator._prepare_summary_geometry = MagicMock(
            return_value=(10.0, 10.0, [], 100, [], {}, None)
        )
        video: dict[str, Any] = {"parquet_files": {"trajectory": str(traj_p)}}
        sentinel = WindowResolution(status="complete", spec_hash="sha256:" + "0" * 64)

        with (
            patch("zebtrack.analysis.reporters.ReporterContext") as context,
            patch("zebtrack.analysis.reporters.ParquetSummaryReporter"),
            patch(_RESOLVE, return_value=sentinel) as r,
        ):
            status, *_ = coordinator._process_standard_summary_video(
                video, "exp1", "v.mp4", coordinator.settings, []
            )

        assert status == "completed"
        assert r.call_args.args[1] == str(traj_p)
        assert context.call_args.kwargs["window"] is sentinel

    def test_live_trajectory_is_evaluated_on_the_capture_clock(self, coordinator):
        from zebtrack.analysis.time_base import SOURCE_LEDGER, TimeBase

        time_base = TimeBase(10.0, 10.0, 1.0, 0.0, 1.0, 0.1, SOURCE_LEDGER)
        with patch(_RESOLVE, return_value=None) as r:
            coordinator._resolve_window("t.parquet", _ten_fps_trajectory(), [], time_base=time_base)

        assert r.call_args.kwargs["clock"] == "capture_perf"


# ---------------------------------------------------------------------------
# #640: every geometry an analysis compares lives in ONE coordinate space
# ---------------------------------------------------------------------------

#: Arena at a non-zero offset of a 400x400 frame; the ROI is its top-left corner.
_OFFSET_ARENA = [[200, 200], [400, 200], [400, 400], [200, 400]]
_CORNER_ROI = [(200, 200), (260, 200), (260, 260), (200, 260)]


def _animal_in_the_corner(n: int = 100) -> pd.DataFrame:
    """10 s at 10 fps of an animal sitting still inside the corner ROI (raw pixels)."""
    frames = np.arange(n)
    return pd.DataFrame(
        {
            "timestamp": frames / 10.0,
            "frame": frames,
            "track_id": 1,
            "x1": 225.0,
            "y1": 225.0,
            "x2": 235.0,
            "y2": 235.0,
            "x_center_px": 230.0,
            "y_center_px": 230.0,
        }
    )


def _real_coordinator(mock_project_manager, *, rule: Any = None):
    from zebtrack.analysis.analysis_service import AnalysisService
    from zebtrack.settings import load_settings

    settings = load_settings()
    if rule is not None:
        settings.roi_inclusion_rule = rule
    return ReportGenerationCoordinator(
        state_manager=MagicMock(spec=StateManager),
        project_manager=mock_project_manager,
        settings_obj=settings,
        event_bus=MagicMock(spec=EventBusV2),
        analysis_service=AnalysisService(settings_obj=settings),
    )


class TestOneCoordinateSpace:
    def test_seg_overlap_masks_follow_the_trajectory_into_local_space(
        self, mock_project_manager, tmp_path
    ):
        """The 3b masks are RAW pixels; the report shifts df and ROIs by the arena offset.

        Before #640 the masks stayed raw, missed the shifted ROI and the report
        said 0 s inside a ROI the animal never left — with no warning, since
        every mask matched its row.
        """
        from shapely.geometry import box

        df = _animal_in_the_corner()
        df.to_parquet(tmp_path / "3_CoordMovimento_exp1.parquet")
        pd.DataFrame(
            {
                "frame": df["frame"],
                "track_id": 1,
                "mask_wkb": [box(226, 226, 234, 234).wkb] * len(df),
            }
        ).to_parquet(tmp_path / "3b_Mascaras_exp1.parquet")
        mock_project_manager.project_data = {}
        mock_project_manager.resolve_results_directory.return_value = str(tmp_path)
        mock_project_manager.get_zone_data.return_value = SimpleNamespace(
            polygon=_OFFSET_ARENA,
            roi_polygons=[_CORNER_ROI],
            roi_names=["Canto"],
            roi_colors=[],
            video_width=400,
            video_height=400,
        )
        coordinator = _real_coordinator(mock_project_manager, rule="seg_overlap")
        coordinator._probe_video_dimensions = MagicMock(return_value=(400, 400))
        coordinator._prepare_background_image = MagicMock(return_value=None)
        export = MagicMock(return_value={"docx": "r.docx", "xlsx": "r.xlsx"})
        coordinator._export_individual_outputs = export

        coordinator._generate_standard_report("v.mp4", "exp1", {}, {})

        report = export.call_args.args[0].report
        assert report["analise_roi"]["tempo_gasto_por_roi"]["Canto"]["seconds"] == (
            pytest.approx(10.0, abs=0.2)
        )
        # The rule really ran on masks, not on the bbox fallback.
        assert not any("mask" in w.lower() for w in report["validacao"]["avisos"])

    def test_standard_summary_warps_the_trajectory_with_its_arena(
        self, mock_project_manager, tmp_path
    ):
        """Arena and ROIs go through the homography; the trajectory must go too.

        Before #640 the single-aquarium summary built its ``ReporterContext``
        without ``calibration`` (the multi-aquarium one passes it), so a raw
        trajectory was measured against a rectified arena.
        """
        df = _animal_in_the_corner()
        trajectory = tmp_path / "3_CoordMovimento_exp1.parquet"
        df.to_parquet(trajectory)
        mock_project_manager.project_data = {
            "calibration": {"aquarium_width_cm": 20, "aquarium_height_cm": 20}
        }
        mock_project_manager.resolve_results_directory.return_value = str(tmp_path)
        mock_project_manager.get_metadata_for_experiment.return_value = {"experiment_id": "exp1"}
        coordinator = _real_coordinator(mock_project_manager)
        coordinator._resolve_summary_zone_data = MagicMock(
            return_value=SimpleNamespace(
                polygon=_OFFSET_ARENA,
                roi_polygons=[_CORNER_ROI],
                roi_names=["Canto"],
                roi_colors=[],
            )
        )
        video: dict[str, Any] = {"parquet_files": {"trajectory": str(trajectory)}}

        status, *_rest = coordinator._process_standard_summary_video(
            video, "exp1", str(tmp_path / "v.mp4"), coordinator.settings, ["Canto"]
        )

        assert status == "completed"
        summary = pd.read_parquet(video["parquet_files"]["summary"]).iloc[0]
        assert summary["time_in_Canto_s"] == pytest.approx(10.0, abs=0.2)

    @pytest.mark.parametrize(
        ("video_extra", "expected"),
        [
            # Live session: the coordinator's ``day{d}_{g}_{s}`` id lives in the metadata.
            ({"metadata": {"group": "CTRL", "experiment_id": "day1_CTRL_1"}}, "day1_CTRL_1"),
            ({"experiment_id": "stored_id", "metadata": {"group": "CTRL"}}, "stored_id"),
            ({"metadata": {"group": "CTRL"}}, "exp1"),
        ],
    )
    def test_the_summary_names_its_experiment(
        self, mock_project_manager, tmp_path, video_extra, expected
    ):
        """The metadata lookup returns group/day/subject but no ``experiment_id``,
        so every summary said ``unknown`` (INVENTORY B4)."""
        df = _animal_in_the_corner()
        trajectory = tmp_path / "3_CoordMovimento_exp1.parquet"
        df.to_parquet(trajectory)
        mock_project_manager.project_data = {
            "calibration": {"aquarium_width_cm": 20, "aquarium_height_cm": 20}
        }
        mock_project_manager.resolve_results_directory.return_value = str(tmp_path)
        mock_project_manager.get_metadata_for_experiment.return_value = {
            "group": "CTRL",
            "day": 1,
            "subject": "1",
        }
        coordinator = _real_coordinator(mock_project_manager)
        coordinator._resolve_summary_zone_data = MagicMock(
            return_value=SimpleNamespace(
                polygon=_OFFSET_ARENA,
                roi_polygons=[_CORNER_ROI],
                roi_names=["Canto"],
                roi_colors=[],
            )
        )
        video: dict[str, Any] = {"parquet_files": {"trajectory": str(trajectory)}, **video_extra}

        status, *_rest = coordinator._process_standard_summary_video(
            video, "exp1", str(tmp_path / "v.mp4"), coordinator.settings, ["Canto"]
        )

        assert status == "completed"
        summary = pd.read_parquet(video["parquet_files"]["summary"])
        assert summary["experiment_id"].tolist() == [expected]
        # One vocabulary: no legacy Portuguese ROI column next to the English one (B6).
        assert not [c for c in summary.columns if c.startswith(("tempo_no_", "entradas_no_"))]
        assert summary["entries_in_Canto"].notna().all()

    def test_the_window_gets_the_masks_in_the_space_of_its_df(self, coordinator, tmp_path):
        """``RoiInside`` with ``seg_overlap`` must compare like the report does (#640)."""
        from shapely import wkb
        from shapely.geometry import box

        trajectory = tmp_path / "3_CoordMovimento_exp1.parquet"
        pd.DataFrame(
            {"frame": [0], "track_id": [1], "mask_wkb": [box(226, 226, 234, 234).wkb]}
        ).to_parquet(tmp_path / "3b_Mascaras_exp1.parquet")
        time_base = MagicMock(source="trajectory_timestamps")

        with patch(_RESOLVE, return_value=None) as resolve:
            coordinator._resolve_window(
                str(trajectory),
                _animal_in_the_corner(),
                [],
                time_base=time_base,
                local_offset=(200.0, 200.0),
            )

        masks = resolve.call_args.kwargs["mask_source"]
        assert wkb.loads(masks["mask_wkb"].iloc[0]).bounds == (26.0, 26.0, 34.0, 34.0)


# ---------------------------------------------------------------------------
# ADR-014: per-video protocol inputs reach the analysis
# ---------------------------------------------------------------------------

_BARNES_INPUTS = {"barnes": {"trial_type": "probe"}}


class TestProtocolInputsPlumbing:
    @patch("os.path.exists", return_value=True)
    @patch("os.makedirs")
    def test_standard_report_passes_the_entry_inputs(
        self, _mkdirs, _exists, coordinator, mock_project_manager
    ):
        _wire_standard_report(coordinator, mock_project_manager, _ten_fps_trajectory())
        coordinator.analysis_service = MagicMock()

        coordinator._generate_standard_report(
            "video.mp4", "exp1", {"protocol_inputs": _BARNES_INPUTS}, {}
        )

        kwargs = coordinator.analysis_service.run_full_analysis_as_dto.call_args.kwargs
        inputs = kwargs["protocol_inputs"]
        assert {name: dict(block) for name, block in inputs.items()} == _BARNES_INPUTS

    @patch("os.path.exists", return_value=True)
    @patch("os.makedirs")
    def test_standard_report_without_inputs_passes_an_empty_mapping(
        self, _mkdirs, _exists, coordinator, mock_project_manager
    ):
        _wire_standard_report(coordinator, mock_project_manager, _ten_fps_trajectory())
        coordinator.analysis_service = MagicMock()

        coordinator._generate_standard_report("video.mp4", "exp1", {}, {})

        kwargs = coordinator.analysis_service.run_full_analysis_as_dto.call_args.kwargs
        assert dict(kwargs["protocol_inputs"]) == {}

    def test_standard_summary_passes_the_entry_inputs(self, coordinator, tmp_path):
        traj_p = tmp_path / "3_CoordMovimento_exp1.parquet"
        traj_p.write_text("data")
        pm = coordinator.project_manager
        pm.project_data = {"calibration": {}}
        pm.resolve_results_directory.return_value = str(tmp_path)
        pm.get_metadata_for_experiment.return_value = {"experiment_id": "exp1"}
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._resolve_summary_zone_data = MagicMock(
            return_value=MagicMock(polygon=[], roi_polygons=[], roi_names=[], roi_colors=[])
        )
        coordinator._prepare_summary_geometry = MagicMock(
            return_value=(10.0, 10.0, [], 100, [], {}, None)
        )
        video: dict[str, Any] = {
            "parquet_files": {"trajectory": str(traj_p)},
            "protocol_inputs": _BARNES_INPUTS,
        }

        with (
            patch("zebtrack.analysis.reporters.ReporterContext") as context,
            patch("zebtrack.analysis.reporters.ParquetSummaryReporter"),
            patch(_RESOLVE, return_value=None),
        ):
            status, *_ = coordinator._process_standard_summary_video(
                video, "exp1", "v.mp4", coordinator.settings, []
            )

        assert status == "completed"
        inputs = context.call_args.kwargs["protocol_inputs"]
        assert {name: dict(block) for name, block in inputs.items()} == _BARNES_INPUTS


class TestMultiAquariumCarriesItsAquarium:
    """ADR-014: multi-aquarium paths pass ``aquarium_id`` (and no per-video inputs)."""

    def test_multi_aquarium_report_tags_the_aquarium(self, coordinator):
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._build_aquarium_report_base = MagicMock(return_value="base")
        coordinator._export_individual_outputs = MagicMock()
        coordinator._prepare_background_image = MagicMock(return_value=None)
        coordinator.analysis_service = MagicMock()
        out_info = {"results_dir": "dir", "parquet_files": {"trajectory": "traj.parquet"}}

        with patch("os.path.exists", return_value=True):
            coordinator._process_single_aquarium_in_multi(
                "path", "exp_id", {}, 1, out_info, None, {}, 30.0, 100, 100, {}
            )

        kwargs = coordinator.analysis_service.run_full_analysis_as_dto.call_args.kwargs
        assert kwargs["aquarium_id"] == 1
        assert "protocol_inputs" not in kwargs

    def test_multi_aquarium_summary_tags_the_aquarium(self, coordinator, tmp_path):
        traj_p = tmp_path / "traj.parquet"
        traj_p.write_text("data")
        aquarium = MagicMock(id=0, polygon=[], roi_polygons=[], roi_names=[], roi_colors=[])
        coordinator.project_manager.project_data = {"calibration": {}}
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._prepare_summary_geometry = MagicMock(
            return_value=(10.0, 10.0, [], 100, [], {}, None)
        )
        out_info = {"results_dir": str(tmp_path), "parquet_files": {"trajectory": str(traj_p)}}
        entry: dict[str, Any] = {"multi_aquarium_outputs": {"0": {"parquet_files": {}}}}

        with (
            patch("zebtrack.analysis.reporters.ReporterContext") as context,
            patch("zebtrack.analysis.reporters.ParquetSummaryReporter"),
        ):
            coordinator._process_one_aquarium_summary(
                entry,
                "exp1",
                "v.mp4",
                0,
                out_info,
                MagicMock(aquariums=[aquarium]),
                coordinator.settings,
                [],
            )

        assert context.call_args.kwargs["aquarium_id"] == 0
        assert "protocol_inputs" not in context.call_args.kwargs


# --- summary geometry without a tank size (INVENTORY B2) -----------------------

_ARENA = [(40, 40), (600, 40), (600, 440), (40, 440)]
_ROI = [(40, 40), (320, 40), (320, 440), (40, 440)]


def test_summary_geometry_warps_with_the_project_tank(coordinator):
    px_x, px_y, poly, video_h, rois, colors, cal = coordinator._prepare_summary_geometry(
        _ARENA,
        [_ROI],
        ["Esquerda"],
        [(255, 0, 0)],
        {"aquarium_width_cm": 20.0, "aquarium_height_cm": 15.0},
    )

    assert cal is not None and cal.homography_matrix is not None
    assert (px_x, px_y) == pytest.approx((600 / 20.0, 450 / 15.0))
    assert video_h == 450
    assert [r.name for r in rois] == ["Esquerda"]
    assert colors == {"Esquerda": (255, 0, 0)}


def test_summary_geometry_falls_back_to_the_videos_own_tank(coordinator):
    """No project tank: the video's metadata decides, as in the individual report."""
    px_x, px_y, _poly, video_h, _rois, _colors, cal = coordinator._prepare_summary_geometry(
        _ARENA,
        [_ROI],
        ["Esquerda"],
        [(255, 0, 0)],
        {"aquarium_width_cm": 0, "aquarium_height_cm": 0},
        metadata={"aquarium_width_cm": 30.0, "aquarium_height_cm": 30.0},
    )

    assert cal is not None and cal.homography_matrix is not None
    assert (px_x, px_y) == pytest.approx((20.0, 20.0))
    assert video_h == 600


def test_summary_geometry_without_any_tank_stays_in_pixels(coordinator):
    """0 x 0 is documented as "no calibration": a pixel-unit summary, never a crash.

    It used to divide by zero, so every summary failed and the unified report came
    out empty with only a log warning.
    """
    px_x, px_y, poly, video_h, rois, _colors, cal = coordinator._prepare_summary_geometry(
        _ARENA, [_ROI], ["Esquerda"], [(255, 0, 0)], {}
    )

    assert cal is None
    assert (px_x, px_y) == (1.0, 1.0)
    assert poly == [[40.0, 40.0], [600.0, 40.0], [600.0, 440.0], [40.0, 440.0]]
    # The arena's bottom edge: the geotaxis floor the individual report uses too.
    assert video_h == 440
    assert [r.name for r in rois] == ["Esquerda"]
    assert rois[0].geometry.bounds == (40.0, 40.0, 320.0, 440.0)


def test_summary_geometry_takes_the_videos_tank_before_the_projects(coordinator):
    """The individual report's precedence (``_resolve_pixel_cm``): the video's own
    metadata first, then the project calibration. The summary read them the other
    way round, so one video gave two px/cm ratios."""
    px_x, px_y, *_rest, cal = coordinator._prepare_summary_geometry(
        _ARENA,
        [_ROI],
        ["Esquerda"],
        [(255, 0, 0)],
        {"aquarium_width_cm": 20.0, "aquarium_height_cm": 15.0},
        metadata={"aquarium_width_cm": 30.0, "aquarium_height_cm": 30.0},
    )

    assert cal is not None
    assert (px_x, px_y) == pytest.approx((20.0, 20.0))


@pytest.mark.parametrize(
    ("arena", "calib", "reason"),
    [
        (_ARENA, {}, "tank size missing"),
        (
            _ARENA[:2],
            {"aquarium_width_cm": 20.0, "aquarium_height_cm": 15.0},
            "arena polygon has fewer than 3 points",
        ),
    ],
)
def test_summary_geometry_logs_the_real_reason_for_pixel_units(coordinator, arena, calib, reason):
    """A two-point arena is not "tank size missing"."""
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        *_rest, cal = coordinator._prepare_summary_geometry(arena, [], [], [], calib)

    assert cal is None
    assert [
        e["reason"] for e in logs if e["event"] == "report_generation.summary.no_calibration"
    ] == [reason]


def test_a_pixel_unit_summary_is_marked_on_its_entry_and_a_calibrated_one_clears_it():
    """The unit decision travels with the entry, so the unified report can tell a
    pixel summary from a cm one without a new column in the summary."""
    from zebtrack.coordinators.report_generation_coordinator import record_summary_units

    entry: dict = {}
    record_summary_units(entry, calibration=None, label="V1")
    assert entry == {"summary_distance_units": "px"}

    record_summary_units(entry, calibration=object(), label="V1")
    assert entry == {}


# --- summary space: a non-quadrilateral arena mirrors the individual report (§7.6) --

#: A round table cut by the top and bottom of the frame (64 points), at an offset.
_ROUND_ARENA = [
    (
        round(320 + 240 * np.cos(2 * np.pi * i / 64)),
        round(min(max(214 + 240 * np.sin(2 * np.pi * i / 64), 0), 427)),
    )
    for i in range(64)
]
_HOLE = [(540, 200), (560, 200), (560, 220), (540, 220)]


def _round_trajectory() -> pd.DataFrame:
    """Boxes partly outside the arena's bounding box, so the clip shows."""
    return pd.DataFrame(
        {
            "timestamp": [0.0, 0.1, 0.2],
            "frame": [0, 1, 2],
            "track_id": 1,
            "x1": [70.0, 300.0, 545.0],
            "y1": [-5.0, 200.0, 205.0],
            "x2": [110.0, 340.0, 575.0],
            "y2": [20.0, 230.0, 440.0],
            "x_center_px": [90.0, 320.0, 560.0],
            "y_center_px": [7.5, 215.0, 322.5],
        }
    )


def test_the_local_space_is_the_individual_reports_space(coordinator):
    """Every number is the one ``_generate_standard_report`` computes from the same
    arena: offset, shifted ROIs, the clipped trajectory and px/cm."""
    calib = {"aquarium_width_cm": 184.0, "aquarium_height_cm": 184.0}
    df = _round_trajectory()

    local = coordinator._prepare_summary_local_space(
        df, _ROUND_ARENA, [_HOLE, _HOLE], ["toca"], [(1, 2, 3), (4, 5, 6)], calib
    )

    off_x, off_y, loc_w, loc_h = coordinator._compute_local_space_geometry(_ROUND_ARENA, 1, 1)
    assert (off_x, off_y, loc_w, loc_h) == (80, 0, 480, 427)
    assert local.offset == (80.0, 0.0)
    assert local.arena == [(x - 80.0, float(y)) for x, y in _ROUND_ARENA]
    assert local.video_height_px == 427
    assert (local.pixelcm_x, local.pixelcm_y) == pytest.approx((480 / 184.0, 427 / 184.0))
    assert local.tank == (184.0, 184.0)
    pd.testing.assert_frame_equal(
        local.trajectory,
        coordinator._normalize_df_to_local_space(df, off_x, off_y, loc_w, loc_h),
    )
    # The clip to the arena's box: x shifted by 80, y never above the box.
    assert local.trajectory["x1"].tolist() == [0.0, 220.0, 465.0]
    assert local.trajectory["y2"].tolist() == [20.0, 230.0, 427.0]
    # The summary's own name fallback, the one the unified report's columns use.
    assert [r.name for r in local.rois] == ["toca", "ROI 2"]
    assert local.rois[0].geometry.bounds == (460.0, 200.0, 480.0, 220.0)
    assert local.colors == {"toca": (1, 2, 3), "ROI 2": (4, 5, 6)}
    # The raw trajectory is left alone.
    assert df["x1"].tolist() == [70.0, 300.0, 545.0]


def test_the_local_space_takes_the_videos_tank_first(coordinator):
    local = coordinator._prepare_summary_local_space(
        _round_trajectory(),
        _ROUND_ARENA,
        [],
        [],
        [],
        {"aquarium_width_cm": 184.0, "aquarium_height_cm": 184.0},
        metadata={"aquarium_width_cm": 120.0, "aquarium_height_cm": 100.0},
    )

    assert (local.pixelcm_x, local.pixelcm_y) == pytest.approx((480 / 120.0, 427 / 100.0))
    assert local.tank == (120.0, 100.0)


def test_the_local_space_without_a_tank_stays_in_pixels(coordinator):
    local = coordinator._prepare_summary_local_space(
        _round_trajectory(), _ROUND_ARENA, [_HOLE], ["toca"], [], {}
    )

    assert (local.pixelcm_x, local.pixelcm_y) == (1.0, 1.0)
    assert local.tank is None
    assert local.colors == {}


def test_the_local_space_honours_the_pixel_per_cm_override(coordinator):
    """The standard individual report reads ``pixel_per_cm_*`` first; so does its mirror."""
    local = coordinator._prepare_summary_local_space(
        _round_trajectory(),
        _ROUND_ARENA,
        [],
        [],
        [],
        {"aquarium_width_cm": 184.0, "aquarium_height_cm": 184.0},
        pixelcm_override=(3.5, 4.5),
    )

    assert (local.pixelcm_x, local.pixelcm_y) == (3.5, 4.5)


def _summary_stage(coordinator, tmp_path, polygon, calib, video=None, resolution=None):
    """A standard summary whose analysis is faked: only its geometry is observed.

    The window's kwargs come back with ``mask_offset``: the offset the ``3b`` masks
    were moved by (``_masks_in_report_space``). ``resolution`` is the window the
    fake resolver returns (``None`` = the project has none).
    """
    traj_p = tmp_path / "3_CoordMovimento_exp1.parquet"
    traj_p.write_text("data")
    pm = coordinator.project_manager
    pm.project_data = {"calibration": calib}
    pm.resolve_results_directory.return_value = str(tmp_path)
    pm.get_metadata_for_experiment.return_value = {"experiment_id": "exp1"}
    coordinator._read_trajectory = MagicMock(return_value=_round_trajectory())
    coordinator._resolve_report_time_base = MagicMock(
        side_effect=lambda df, *_a, **_k: (df, MagicMock(source="pts", fps_video=10.0))
    )
    coordinator._resolve_summary_zone_data = MagicMock(
        return_value=SimpleNamespace(
            polygon=polygon, roi_polygons=[_HOLE], roi_names=["toca"], roi_colors=[]
        )
    )
    if video is None:
        video = {"parquet_files": {"trajectory": str(traj_p)}}
    with (
        patch("zebtrack.analysis.reporters.ReporterContext") as context,
        patch("zebtrack.analysis.reporters.ParquetSummaryReporter"),
        patch(_RESOLVE, return_value=resolution) as window,
        patch.object(coordinator, "_masks_in_report_space", return_value=None) as masks,
    ):
        status, *_ = coordinator._process_standard_summary_video(
            video, "exp1", "v.mp4", coordinator.settings, []
        )
    assert status == "completed"
    return (
        video,
        context.call_args.kwargs,
        {**window.call_args.kwargs, "mask_offset": masks.call_args.args[1]},
    )


def test_a_round_arena_summary_is_computed_in_the_local_space(coordinator, tmp_path):
    calib = {"aquarium_width_cm": 184.0, "aquarium_height_cm": 184.0}
    video, ctx, window = _summary_stage(coordinator, tmp_path, _ROUND_ARENA, calib)

    assert ctx["calibration"] is None  # no homography: nothing warps the trajectory
    assert ctx["trajectory_df"]["x1"].tolist() == [0.0, 220.0, 465.0]
    assert ctx["arena_polygon_px"][0] == (480.0, 214.0)
    assert ctx["video_height_px"] == 427
    assert (ctx["pixelcm_x"], ctx["pixelcm_y"]) == pytest.approx((480 / 184.0, 427 / 184.0))
    assert ctx["rois"][0].geometry.bounds == (460.0, 200.0, 480.0, 220.0)
    # The window sees the same pair, and moves the 3b masks by the same offset.
    assert window["trajectory_df"] is ctx["trajectory_df"]
    assert window["rois"] is ctx["rois"]
    assert window["mask_offset"] == (80.0, 0.0)
    assert video["summary_space"] == "arena_local"
    assert "summary_distance_units" not in video


def test_a_round_arena_summary_without_a_tank_is_marked_in_pixels(coordinator, tmp_path):
    video, ctx, _window = _summary_stage(coordinator, tmp_path, _ROUND_ARENA, {})

    assert (ctx["pixelcm_x"], ctx["pixelcm_y"]) == (1.0, 1.0)
    assert video["summary_distance_units"] == "px"
    assert video["summary_space"] == "arena_local"


def test_a_rectangular_arena_summary_keeps_the_homography(coordinator, tmp_path):
    """Byte for byte as before: warped arena and ROIs, raw window inputs, no mark."""
    calib = {"aquarium_width_cm": 20.0, "aquarium_height_cm": 15.0}
    video, ctx, window = _summary_stage(coordinator, tmp_path, _ARENA, calib)

    assert ctx["calibration"] is not None and ctx["calibration"].homography_matrix is not None
    assert ctx["video_height_px"] == 450
    assert ctx["trajectory_df"]["x1"].tolist() == [70.0, 300.0, 545.0]  # warped later
    assert window["rois"][0].geometry.bounds == (540.0, 200.0, 560.0, 220.0)  # raw
    assert window["mask_offset"] == (0.0, 0.0)
    assert "summary_space" not in video


def test_a_marked_entry_loses_the_mark_when_its_arena_becomes_a_rectangle(coordinator, tmp_path):
    """The arena was redrawn as a rectangle: the regenerated summary is a homography
    one again, and its entry must stop claiming otherwise."""
    calib = {"aquarium_width_cm": 20.0, "aquarium_height_cm": 15.0}
    traj_p = tmp_path / "3_CoordMovimento_exp1.parquet"
    marked: dict[str, Any] = {
        "parquet_files": {"trajectory": str(traj_p)},
        "summary_space": "arena_local",
    }

    video, ctx, _window = _summary_stage(coordinator, tmp_path, _ARENA, calib, video=marked)

    assert video is marked
    assert ctx["calibration"] is not None
    assert "summary_space" not in marked


def _aquarium_stage(coordinator, tmp_path, polygon, calib, output=None, resolution=None):
    """One aquarium summary, faked like ``_summary_stage``; ``output`` is its entry output."""
    traj_p = tmp_path / "traj.parquet"
    traj_p.write_text("data")
    coordinator.project_manager.project_data = {"calibration": calib}
    coordinator._read_trajectory = MagicMock(return_value=_round_trajectory())
    coordinator._resolve_report_time_base = MagicMock(
        side_effect=lambda df, *_a, **_k: (df, MagicMock(source="pts", fps_video=10.0))
    )
    aquarium = SimpleNamespace(
        id=0, polygon=polygon, roi_polygons=[_HOLE], roi_names=["toca"], roi_colors=[]
    )
    out_info = {"results_dir": str(tmp_path), "parquet_files": {"trajectory": str(traj_p)}}
    entry: dict[str, Any] = {
        "multi_aquarium_outputs": {"0": output if output is not None else {"parquet_files": {}}}
    }
    with (
        patch("zebtrack.analysis.reporters.ReporterContext") as context,
        patch("zebtrack.analysis.reporters.ParquetSummaryReporter"),
        patch(_RESOLVE, return_value=resolution) as window,
        patch.object(coordinator, "_masks_in_report_space", return_value=None) as masks,
    ):
        coordinator._process_one_aquarium_summary(
            entry,
            "exp1",
            "v.mp4",
            0,
            out_info,
            SimpleNamespace(aquariums=[aquarium]),
            coordinator.settings,
            [],
        )
    return (
        entry["multi_aquarium_outputs"]["0"],
        context.call_args.kwargs,
        {**window.call_args.kwargs, "mask_offset": masks.call_args.args[1]},
    )


def test_a_round_aquarium_summary_is_computed_in_the_local_space(coordinator, tmp_path):
    calib = {"aquarium_width_cm": 184.0, "aquarium_height_cm": 184.0}
    out, ctx, window = _aquarium_stage(coordinator, tmp_path, _ROUND_ARENA, calib)

    assert ctx["calibration"] is None
    assert ctx["trajectory_df"]["x1"].tolist() == [0.0, 220.0, 465.0]
    assert (ctx["pixelcm_x"], ctx["pixelcm_y"]) == pytest.approx((480 / 184.0, 427 / 184.0))
    assert window["rois"] is ctx["rois"]
    assert window["mask_offset"] == (80.0, 0.0)
    assert out["summary_space"] == "arena_local"
    assert "summary_distance_units" not in out


def test_a_round_aquarium_ignores_the_standard_reports_px_override(coordinator, tmp_path):
    """The multi-aquarium individual report never reads ``pixel_per_cm_*``; nor does
    its mirror."""
    calib = {
        "aquarium_width_cm": 184.0,
        "aquarium_height_cm": 184.0,
        "pixel_per_cm_x": 9.0,
        "pixel_per_cm_y": 9.0,
    }
    _out, ctx, _window = _aquarium_stage(coordinator, tmp_path, _ROUND_ARENA, calib)

    assert (ctx["pixelcm_x"], ctx["pixelcm_y"]) == pytest.approx((480 / 184.0, 427 / 184.0))


def test_a_rectangular_aquarium_summary_keeps_the_homography(coordinator, tmp_path):
    calib = {"aquarium_width_cm": 20.0, "aquarium_height_cm": 15.0}
    out, ctx, window = _aquarium_stage(coordinator, tmp_path, _ARENA, calib)

    assert ctx["calibration"] is not None
    assert window["rois"][0].geometry.bounds == (540.0, 200.0, 560.0, 220.0)
    assert window["mask_offset"] == (0.0, 0.0)
    assert "summary_space" not in out


def test_a_round_standard_summary_honours_the_pixel_override(coordinator, tmp_path):
    calib = {
        "aquarium_width_cm": 184.0,
        "aquarium_height_cm": 184.0,
        "pixel_per_cm_x": 9.0,
        "pixel_per_cm_y": 8.0,
    }
    _video, ctx, _window = _summary_stage(coordinator, tmp_path, _ROUND_ARENA, calib)

    assert (ctx["pixelcm_x"], ctx["pixelcm_y"]) == (9.0, 8.0)


_WINDOW_HASH = "sha256:" + "a" * 64
_PREVIOUS_WINDOW_HASH = "sha256:" + "b" * 64


def _resolution(digest: str = _WINDOW_HASH) -> WindowResolution:
    return WindowResolution(status="complete", spec_hash=digest)


class TestSummaryWindowMark:
    """Each summary records the window it was computed with (``summary_window``)."""

    def test_a_windowed_summary_records_its_window(self, coordinator, tmp_path):
        video, _ctx, _window = _summary_stage(
            coordinator, tmp_path, _ARENA, {}, resolution=_resolution()
        )

        assert video[SUMMARY_WINDOW_KEY] == _WINDOW_HASH

    def test_a_summary_without_a_window_leaves_no_mark(self, coordinator, tmp_path):
        traj_p = tmp_path / "3_CoordMovimento_exp1.parquet"
        marked: dict[str, Any] = {
            "parquet_files": {"trajectory": str(traj_p)},
            SUMMARY_WINDOW_KEY: _PREVIOUS_WINDOW_HASH,
        }

        video, _ctx, _window = _summary_stage(coordinator, tmp_path, _ARENA, {}, video=marked)

        assert video is marked
        assert SUMMARY_WINDOW_KEY not in marked

    def test_a_failed_export_keeps_the_mark_of_the_file_on_disk(self, coordinator, tmp_path):
        """The file was not rewritten: the unified report must still find it outdated."""
        traj_p = tmp_path / "3_CoordMovimento_exp1.parquet"
        traj_p.write_text("data")
        pm = coordinator.project_manager
        pm.project_data = {"calibration": {}}
        pm.resolve_results_directory.return_value = str(tmp_path)
        pm.get_metadata_for_experiment.return_value = {"experiment_id": "exp1"}
        coordinator._read_trajectory = MagicMock(return_value=_round_trajectory())
        coordinator._resolve_report_time_base = MagicMock(
            side_effect=lambda df, *_a, **_k: (df, MagicMock(source="pts", fps_video=10.0))
        )
        coordinator._resolve_summary_zone_data = MagicMock(
            return_value=SimpleNamespace(
                polygon=_ARENA, roi_polygons=[_HOLE], roi_names=["toca"], roi_colors=[]
            )
        )
        video: dict[str, Any] = {
            "parquet_files": {"trajectory": str(traj_p)},
            SUMMARY_WINDOW_KEY: _PREVIOUS_WINDOW_HASH,
        }
        with (
            patch("zebtrack.analysis.reporters.ReporterContext"),
            patch("zebtrack.analysis.reporters.ParquetSummaryReporter") as reporter,
            patch(_RESOLVE, return_value=_resolution()),
            patch.object(coordinator, "_masks_in_report_space", return_value=None),
        ):
            reporter.return_value.export_summary.side_effect = OSError("disk full")
            status, *_ = coordinator._process_standard_summary_video(
                video, "exp1", "v.mp4", coordinator.settings, []
            )

        assert status == "failed"
        assert video[SUMMARY_WINDOW_KEY] == _PREVIOUS_WINDOW_HASH

    def test_an_aquarium_summary_records_its_window(self, coordinator, tmp_path):
        out, _ctx, _window = _aquarium_stage(
            coordinator, tmp_path, _ARENA, {}, resolution=_resolution()
        )

        assert out[SUMMARY_WINDOW_KEY] == _WINDOW_HASH

    def test_an_aquarium_summary_without_a_window_leaves_no_mark(self, coordinator, tmp_path):
        output: dict[str, Any] = {"parquet_files": {}, SUMMARY_WINDOW_KEY: _PREVIOUS_WINDOW_HASH}

        out, _ctx, _window = _aquarium_stage(coordinator, tmp_path, _ARENA, {}, output=output)

        assert out is output
        assert SUMMARY_WINDOW_KEY not in out


class TestSummarySpaceProbe:
    """``_summary_space_outdated``: may the unified report reuse a summary on disk?"""

    def test_an_unmarked_summary_of_a_round_arena_is_outdated(self, coordinator, tmp_path):
        coordinator.project_manager.resolve_results_directory.return_value = str(tmp_path)
        coordinator._resolve_summary_zone_data = MagicMock(
            return_value=SimpleNamespace(polygon=_ROUND_ARENA)
        )

        assert coordinator._summary_space_outdated({"path": "v.mp4"}, "v.mp4") is True
        assert (
            coordinator._summary_space_outdated(
                {"path": "v.mp4", "summary_space": "arena_local"}, "v.mp4"
            )
            is False
        )
        assert coordinator._resolve_summary_zone_data.call_args.args[0] == "v.mp4"

    def test_a_rectangular_arena_is_never_outdated(self, coordinator, tmp_path):
        coordinator.project_manager.resolve_results_directory.return_value = str(tmp_path)
        coordinator._resolve_summary_zone_data = MagicMock(
            return_value=SimpleNamespace(polygon=_ARENA)
        )

        assert coordinator._summary_space_outdated({"path": "v.mp4"}, "v.mp4") is False

    def test_no_zone_data_keeps_the_summary(self, coordinator, tmp_path):
        coordinator.project_manager.resolve_results_directory.return_value = str(tmp_path)
        coordinator._resolve_summary_zone_data = MagicMock(return_value=None)

        assert coordinator._summary_space_outdated({"path": "v.mp4"}, "v.mp4") is False

    def test_each_aquarium_is_asked_with_its_own_arena(self, coordinator):
        multi = SimpleNamespace(
            aquariums=[
                SimpleNamespace(id=0, polygon=_ARENA),
                SimpleNamespace(id=1, polygon=_ROUND_ARENA),
            ]
        )
        coordinator.project_manager.get_multi_aquarium_zone_data.return_value = multi
        stale: dict[str, Any] = {"multi_aquarium_outputs": {"0": {}, "1": {}}}
        fresh = {"multi_aquarium_outputs": {"0": {}, "1": {"summary_space": "arena_local"}}}
        unknown: dict[str, Any] = {"multi_aquarium_outputs": {"5": {}}}

        assert coordinator._summary_space_outdated(stale, "v.mp4") is True
        assert coordinator._summary_space_outdated(fresh, "v.mp4") is False
        assert coordinator._summary_space_outdated(unknown, "v.mp4") is False
        coordinator.project_manager.get_multi_aquarium_zone_data.assert_called_with("v.mp4")

    def test_a_failing_lookup_keeps_the_summary_and_says_so(self, coordinator):
        from structlog.testing import capture_logs

        coordinator.project_manager.get_multi_aquarium_zone_data.side_effect = OSError("disk")

        with capture_logs() as logs:
            outdated = coordinator._summary_space_outdated(
                {"multi_aquarium_outputs": {"0": {}}}, "v.mp4"
            )

        assert outdated is False
        assert [e["event"] for e in logs] == ["report_generation.summary_space.probe_failed"]


class TestMultiAquariumWithTrials:
    """TASK-089 I3: in a trials project, each aquarium's summary carries the video's
    trial and its report is named ``<stem>_aq<N>_..._Tentativa<t>``.

    The trial comes from the project's trial pattern (``GC1-2.mp4`` is trial 2), as
    in a pre-recorded project: no entry stores it, so only the resolution names it.
    """

    TRIALS: ClassVar[dict[str, Any]] = {
        "_wizard_metadata": {"custom_regex_patterns": {"trial_pattern": r"-(\d+)\.\w+$"}}
    }

    ENTRY: ClassVar[dict[str, Any]] = {
        "path": "C:/lab/GC1-2.mp4",
        "metadata": {"experiment_id": "GC1-2", "group": "GC", "subject": 1, "day": 1},
        "multi_aquarium_outputs": {"0": {"parquet_files": {}}},
    }

    @patch("os.path.exists", return_value=True)
    def test_the_aquarium_report_names_its_trial(self, _exists, coordinator, mock_project_manager):
        mock_project_manager.project_data = self.TRIALS
        coordinator._read_trajectory = MagicMock(
            return_value=pd.DataFrame({"x": [1, 2], "y": [3, 4], "width": [9, 9], "height": [9, 9]})
        )
        coordinator.analysis_service = MagicMock()
        coordinator._export_individual_outputs = MagicMock(return_value={})
        coordinator._process_single_aquarium_in_multi(
            "C:/lab/GC1-2.mp4",
            "GC1-2",
            dict(self.ENTRY),
            0,
            {"results_dir": "dir", "parquet_files": {"trajectory": "traj.parquet"}},
            None,
            {},
            30.0,
            100,
            100,
            {},
        )
        metadata = coordinator.analysis_service.run_full_analysis_as_dto.call_args.kwargs[
            "metadata"
        ]
        assert metadata["trial"] == 2
        report_base = coordinator._export_individual_outputs.call_args.args[2]
        assert report_base == "GC1-2_aq1_GC_1_Dia1_Tentativa2"

    @patch("os.path.exists", return_value=True)
    @patch("zebtrack.analysis.reporters.ParquetSummaryReporter")
    @patch("zebtrack.analysis.reporters.ReporterContext")
    def test_the_aquarium_summary_carries_the_trial(
        self, context, _reporter, _exists, coordinator, mock_project_manager, tmp_path
    ):
        mock_project_manager.project_data = self.TRIALS
        coordinator.analysis_service = None
        frame = pd.DataFrame({"x": [1.0], "y": [2.0]})
        coordinator._read_trajectory = MagicMock(return_value=frame)
        coordinator._resolve_report_time_base = MagicMock(return_value=(frame, MagicMock()))
        coordinator._report_fps = MagicMock(return_value=30.0)
        coordinator._prepare_summary_geometry = MagicMock(
            return_value=(10.0, 10.0, [], 100, {}, {}, None)
        )
        coordinator._resolve_window = MagicMock(return_value=None)
        aquarium = SimpleNamespace(
            id=0, polygon=[(0, 0), (9, 0), (9, 9)], roi_polygons=[], roi_names=[], roi_colors=[]
        )
        video = {**self.ENTRY, "multi_aquarium_outputs": {"0": {"parquet_files": {}}}}
        coordinator._process_one_aquarium_summary(
            video,
            "GC1-2",
            "C:/lab/GC1-2.mp4",
            0,
            {
                "results_dir": str(tmp_path / "aquarium_1"),
                "parquet_files": {"trajectory": "traj.parquet"},
                "group": "GC",
                "subject_id": 1,
                "day": 1,
            },
            SimpleNamespace(aquariums=[aquarium]),
            coordinator.settings,
            None,
        )
        metadata = context.call_args.kwargs["metadata"]
        assert metadata["trial"] == 2
        assert metadata["experiment_id"] == "GC1-2_aq1"

    @patch("os.path.exists", return_value=True)
    @patch("zebtrack.analysis.reporters.ParquetSummaryReporter")
    @patch("zebtrack.analysis.reporters.ReporterContext")
    def test_without_trials_the_summary_has_no_trial(
        self, context, _reporter, _exists, coordinator, mock_project_manager, tmp_path
    ):
        mock_project_manager.project_data = {}
        coordinator.analysis_service = None
        frame = pd.DataFrame({"x": [1.0], "y": [2.0]})
        coordinator._read_trajectory = MagicMock(return_value=frame)
        coordinator._resolve_report_time_base = MagicMock(return_value=(frame, MagicMock()))
        coordinator._report_fps = MagicMock(return_value=30.0)
        coordinator._prepare_summary_geometry = MagicMock(
            return_value=(10.0, 10.0, [], 100, {}, {}, None)
        )
        coordinator._resolve_window = MagicMock(return_value=None)
        aquarium = SimpleNamespace(
            id=0, polygon=[(0, 0), (9, 0), (9, 9)], roi_polygons=[], roi_names=[], roi_colors=[]
        )
        video = {**self.ENTRY, "multi_aquarium_outputs": {"0": {"parquet_files": {}}}}
        coordinator._process_one_aquarium_summary(
            video,
            "GC1-2",
            "C:/lab/GC1-2.mp4",
            0,
            {"results_dir": str(tmp_path / "aq"), "parquet_files": {"trajectory": "t.parquet"}},
            SimpleNamespace(aquariums=[aquarium]),
            coordinator.settings,
            None,
        )
        assert "trial" not in context.call_args.kwargs["metadata"]


class TestReportsMeasureWithTheProjectsSettings:
    """The shared service holds the session's settings, not the open project's."""

    def test_an_aquarium_report_uses_the_projects_service(self, coordinator):
        coordinator._read_trajectory = MagicMock(return_value=_ten_fps_trajectory())
        coordinator._build_aquarium_report_base = MagicMock(return_value="base")
        coordinator._export_individual_outputs = MagicMock()
        coordinator._prepare_background_image = MagicMock(return_value=None)
        coordinator.analysis_service = MagicMock()
        service = MagicMock()
        out_info = {"results_dir": "dir", "parquet_files": {"trajectory": "traj.parquet"}}

        with (
            patch("os.path.exists", return_value=True),
            patch.object(coordinator, "_project_service", return_value=service),
        ):
            coordinator._process_single_aquarium_in_multi(
                "path", "exp_id", {}, 0, out_info, None, {}, 30.0, 100, 100, {}
            )

        service.run_full_analysis_as_dto.assert_called_once()
        coordinator.analysis_service.run_full_analysis_as_dto.assert_not_called()

    def test_the_window_reads_the_projects_roi_rule(self, coordinator, tmp_path):
        from zebtrack.analysis.analysis_service import AnalysisService
        from zebtrack.settings import load_settings

        settings = load_settings()
        coordinator.settings = coordinator.settings_baseline = settings
        coordinator.analysis_service = AnalysisService(settings_obj=settings)
        coordinator.project_manager.project_path = str(tmp_path)
        coordinator.project_manager.project_data = {
            "roi_settings": {"roi_inclusion_rule": "centroid_in"}
        }

        with patch(
            "zebtrack.coordinators.report_generation_coordinator.resolve_analysis_window"
        ) as resolve:
            coordinator._resolve_window(
                tmp_path / "3_CoordMovimento_v.parquet",
                _ten_fps_trajectory(),
                [],
                time_base=MagicMock(source="trajectory"),
            )

        assert settings.roi_inclusion_rule != "centroid_in"
        assert resolve.call_args.kwargs["roi_rule"].rule == "centroid_in"
