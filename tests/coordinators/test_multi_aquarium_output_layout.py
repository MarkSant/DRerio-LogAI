"""Regressões do layout de saída multi-aquário por metadados.

Cobre:
- ``VideoCompletionMixin._scan_multi_aquarium_outputs`` agora é RECURSIVO: acha as
  trajetórias de cada aquário tanto no layout antigo ``aquarium_N/`` quanto no novo
  por metadados ``Grupo_X/Dia_YY/Sujeito_Z/`` (sob a pasta-raiz ``<video>_results``).
- ``ReportGenerationCoordinator._build_aquarium_report_base`` nomeia o relatório pelo
  vídeo, pelo aquário e pelos metadados: ``<stem>_aq<N>_Grupo_Sujeito_DiaN`` (ex.:
  ``video_aq1_Controle_S01_Dia1``), mais ``_Tentativa<t>`` num projeto com tentativas.
"""

from pathlib import Path

from zebtrack.coordinators._video_completion_mixin import VideoCompletionMixin
from zebtrack.coordinators.report_generation_coordinator import ReportGenerationCoordinator


def _touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")


def test_scan_finds_metadata_layout(tmp_path):
    """Layout por metadados (``Grupo_X/Dia/Sujeito_Y``) é encontrado recursivamente."""
    root = tmp_path / "exp_results"
    _touch(
        root
        / "Grupo_Controle"
        / "Dia_01"
        / "Sujeito_S01"
        / "3_CoordMovimento_exp_aquarium_1.parquet"
    )
    _touch(
        root
        / "Grupo_Tratamento"
        / "Dia_01"
        / "Sujeito_S02"
        / "3_CoordMovimento_exp_aquarium_2.parquet"
    )

    outputs: dict[int, dict] = {}
    VideoCompletionMixin._scan_multi_aquarium_outputs(str(root), "exp", outputs)

    assert set(outputs.keys()) == {0, 1}
    assert outputs[0]["results_dir"].endswith("Sujeito_S01")
    assert outputs[1]["results_dir"].endswith("Sujeito_S02")
    assert outputs[0]["parquet_files"]["trajectory"].endswith("_aquarium_1.parquet")


def test_scan_still_finds_legacy_aquarium_layout(tmp_path):
    """Layout antigo ``aquarium_N/`` continua sendo encontrado."""
    root = tmp_path / "exp_results"
    _touch(root / "aquarium_1" / "3_CoordMovimento_exp_aquarium_1.parquet")
    _touch(root / "aquarium_2" / "3_CoordMovimento_exp_aquarium_2.parquet")

    outputs: dict[int, dict] = {}
    VideoCompletionMixin._scan_multi_aquarium_outputs(str(root), "exp", outputs)

    assert set(outputs.keys()) == {0, 1}


def test_scan_ignores_single_trajectory(tmp_path):
    """Single (sem sufixo ``_aquarium_N``) não é tratado como multi-aquário."""
    root = tmp_path / "exp_results"
    _touch(root / "3_CoordMovimento_exp.parquet")

    outputs: dict[int, dict] = {}
    VideoCompletionMixin._scan_multi_aquarium_outputs(str(root), "exp", outputs)

    assert outputs == {}


def test_report_base_uses_metadata():
    """Without a stem the name starts at the aquarium: ``aq<N>_Grupo_Sujeito_DiaN``."""
    base = ReportGenerationCoordinator._build_aquarium_report_base(
        {"group": "Controle", "subject": "S01", "day": 1}, 0
    )
    assert base == "aq1_Controle_S01_Dia1"


def test_report_base_sanitizes_and_extracts_day():
    """Sanitiza espaços/caracteres e extrai dígitos do dia (ex.: 'Dia 3')."""
    base = ReportGenerationCoordinator._build_aquarium_report_base(
        {"group": "Grupo Teste", "subject": "S 02", "day": "Dia 3"}, 1
    )
    assert base == "aq2_Grupo_Teste_S_02_Dia3"


def test_report_base_falls_back_when_missing():
    """Sem metadados, cai em ``aq{N+1}_aquario_{N+1}_S{NN}_Dia1``."""
    base = ReportGenerationCoordinator._build_aquarium_report_base({}, 1)
    assert base == "aq2_aquario_2_S02_Dia1"


def test_report_base_keeps_two_videos_two_aquariums_and_two_trials_apart():
    """CONTRACTS §7.1: one design shared by two videos, by the two aquariums of one
    video, or by two trials used to write ONE ``4_Relatorio_CTRL_1_Dia1``: the
    second report silently replaced the first in a shared sequential folder."""
    design = {"group": "CTRL", "subject": "1", "day": 1}
    build = ReportGenerationCoordinator._build_aquarium_report_base
    names = {
        build({**design, "experiment_id": "video_A"}, 0),
        build({**design, "experiment_id": "video_B"}, 0),
        build({**design, "experiment_id": "video_A"}, 1),
        build({**design, "experiment_id": "GC1-1"}, 0, trial=1),
        build({**design, "experiment_id": "GC1-1"}, 0, trial=2),
    }
    assert len(names) == 5
    assert build({**design, "experiment_id": "video_A"}, 0) == "video_A_aq1_CTRL_1_Dia1"
    assert build({**design, "experiment_id": "GC1-1"}, 0, trial=2) == (
        "GC1-1_aq1_CTRL_1_Dia1_Tentativa2"
    )


def test_report_base_keeps_the_stem_as_written():
    """S1b attributes a report to its video by ``4_Relatorio_<stem>_aq<N>``: a stem
    with spaces or dots must not be re-spelled, or the report is never claimed."""
    build = ReportGenerationCoordinator._build_aquarium_report_base
    design = {"group": "CTRL", "subject": "1", "day": 1, "experiment_id": "tank video.v2"}
    assert build(design, 1) == "tank video.v2_aq2_CTRL_1_Dia1"


def test_report_base_ignores_a_trial_that_is_not_one():
    """An undeclared or unparseable trial adds nothing (no ``_TentativaNone``)."""
    build = ReportGenerationCoordinator._build_aquarium_report_base
    design = {"group": "CTRL", "subject": "1", "day": 1, "experiment_id": "v"}
    assert build(design, 0, trial=None) == "v_aq1_CTRL_1_Dia1"
    assert build(design, 0, trial="garbage") == "v_aq1_CTRL_1_Dia1"
    assert build(design, 0, trial="Tentativa_3") == "v_aq1_CTRL_1_Dia1_Tentativa3"


# --- per-video aquarium folders (B7) and the aquarium design (B1) --------------


def _aquarium(aq_id: int, group: str, subject: str, day: int):
    from zebtrack.core.detection import AquariumData

    x = 20 + 320 * aq_id
    return AquariumData(
        id=aq_id,
        polygon=[(x, 50), (x + 290, 50), (x + 290, 430), (x, 430)],
        group=group,
        subject_id=subject,
        day=day,
    )


def test_two_videos_with_one_aquarium_design_never_share_a_folder():
    """Every aquarium folder hangs under its VIDEO's results folder. The aquarium
    design (group, subject, day from the zones) does not follow the video, so
    reused zones give two videos the same ``Grupo/Dia/Sujeito`` (INVENTORY B7)."""
    from zebtrack.core.video.processing_worker import _WorkerProcess

    aquariums = [_aquarium(0, "CTRL", "1", 1), _aquarium(1, "CBD", "2", 1)]
    first = _WorkerProcess._aquarium_output_folders("/p/DAY1", aquariums)
    second = _WorkerProcess._aquarium_output_folders("/p/DAY2", aquariums)

    assert not set(first.values()) & set(second.values())
    assert all(Path(f).as_posix().startswith("/p/DAY1/") for f in first.values())


def test_worker_without_a_project_keeps_its_own_rule_under_the_results_folder():
    """A single video has no project to resolve with: ``<video>_results/Grupo_X/...``."""
    from zebtrack.core.video.processing_worker import _WorkerProcess

    aquariums = [_aquarium(0, "CTRL", "1", 1), _aquarium(1, "Controle Ação", "S02", 2)]
    folders = _WorkerProcess._aquarium_output_folders("/v/DUAL_results", aquariums)

    assert {k: Path(v).as_posix() for k, v in folders.items()} == {
        0: "/v/DUAL_results/Grupo_CTRL/Dia_01/Sujeito_1",
        1: "/v/DUAL_results/Grupo_Controle_Ação/Dia_02/Sujeito_S02",
    }


def test_completion_fills_the_design_of_a_scanned_layout_too(tmp_path):
    """Old projects and single videos are found by the scan; the design still
    comes from the aquarium zones, never a hard-coded day 1."""
    from unittest.mock import MagicMock

    from zebtrack.core.detection import MultiAquariumZoneData

    root = tmp_path / "DUAL_results"
    _touch(root / "Grupo_CBD" / "Dia_02" / "Sujeito_2" / "3_CoordMovimento_D_aquarium_2.parquet")
    host = VideoCompletionMixin()
    host.project_manager = MagicMock()
    host.project_manager.get_multi_aquarium_zone_data.return_value = MultiAquariumZoneData(
        aquariums=[_aquarium(0, "CTRL", "1", 1), _aquarium(1, "CBD", "2", 2)],
        video_width=640,
        video_height=480,
    )
    host._report_coordinator = None
    host._sequential_coordinator = None
    host._publish_event = MagicMock()

    host._on_video_completed(
        [{"path": str(tmp_path / "D.mp4"), "results_dir": str(root), "experiment_id": "D"}],
        0,
        1,
        "D",
        True,
    )

    outputs = host.project_manager.register_multi_aquarium_outputs.call_args.kwargs[
        "outputs_by_aquarium"
    ]
    assert {aq: (o["group"], o["subject_id"], o["day"]) for aq, o in outputs.items()} == {
        1: ("CBD", "2", 2)
    }


def _design_host(multi):
    from unittest.mock import MagicMock

    host = VideoCompletionMixin()
    host.project_manager = MagicMock()
    host.project_manager.get_multi_aquarium_zone_data.return_value = multi
    return host


def test_an_undeclared_day_keeps_the_scanned_day():
    """``AquariumData.day`` defaults to 0, "not declared". Written over the
    scan's day 1 it registered day 0 while the folder says ``Dia_01``."""
    from zebtrack.core.detection import MultiAquariumZoneData

    host = _design_host(
        MultiAquariumZoneData(
            aquariums=[_aquarium(0, "CTRL", "1", 0)], video_width=640, video_height=480
        )
    )
    outputs = {0: {"group": "", "subject_id": "", "day": 1}}

    host._fill_aquarium_design("v.mp4", outputs)

    assert outputs[0] == {"group": "CTRL", "subject_id": "1", "day": 1}


def test_every_skipped_design_is_logged():
    """No zones, no aquarium list or an output without its zone used to return
    or ``continue`` silently, leaving the aquarium as group ``N/A``."""
    from structlog.testing import capture_logs

    from zebtrack.core.detection import MultiAquariumZoneData

    events = []
    for multi in (
        None,
        MultiAquariumZoneData(
            aquariums=[_aquarium(0, "CTRL", "1", 1)], video_width=640, video_height=480
        ),
    ):
        with capture_logs() as logs:
            _design_host(multi)._fill_aquarium_design("v.mp4", {0: {}, 1: {"day": 1}})
        events.append({(e["event"], e.get("reason")) for e in logs})

    assert ("controller.video_completed.aquarium_design_skipped", "no_multi_aquarium_data") in (
        events[0]
    )
    assert ("controller.video_completed.aquarium_design_skipped", "no_matching_zone") in events[1]
    assert ("controller.video_completed.aquarium_without_group", None) in events[1]


def test_a_broken_zone_object_is_not_swallowed():
    """``AttributeError`` is a bug in the caller, not "the zones are unavailable"."""
    import pytest

    host = _design_host(None)
    host.project_manager.get_multi_aquarium_zone_data.side_effect = AttributeError("bug")

    with pytest.raises(AttributeError):
        host._fill_aquarium_design("v.mp4", {0: {}})


# --- the trial level, one rule for both modes (TASK-089 S1, CONTRACTS §3.4) -----


def test_every_aquarium_folder_gets_the_videos_trial():
    from zebtrack.core.video.processing_worker import _WorkerProcess

    aquariums = [_aquarium(0, "CTRL", "1", 1), _aquarium(1, "CBD", "S02", 1)]
    folders = _WorkerProcess._aquarium_output_folders("/p/GC1-2", aquariums, trial=2)

    assert {k: Path(v).as_posix() for k, v in folders.items()} == {
        0: "/p/GC1-2/Grupo_CTRL/Dia_01/Sujeito_1/Tentativa_2",
        1: "/p/GC1-2/Grupo_CBD/Dia_01/Sujeito_S02/Tentativa_2",
    }
    assert _WorkerProcess._aquarium_output_folders("/p/GC1-2", aquariums) == (
        _WorkerProcess._aquarium_output_folders("/p/GC1-2", aquariums, trial=None)
    )
    assert all(
        "Tentativa" not in v
        for v in _WorkerProcess._aquarium_output_folders("/p/GC1-2", aquariums).values()
    )


def test_the_task_trial_is_only_the_one_the_task_builder_stamped():
    """The worker cannot tell whether the project has trials (no project_data): it
    applies only the trial the main process resolved and stamped (hub review #7),
    never one the entry merely stores, and never twice."""
    from zebtrack.core.video.processing_worker import AQUARIUM_TRIAL_TASK_KEY, _WorkerProcess

    stamped = {"path": "/in/GC1-2.mp4", AQUARIUM_TRIAL_TASK_KEY: 2}

    assert _WorkerProcess._task_trial(stamped, "/p/GC1-2") == 2
    assert _WorkerProcess._task_trial({"path": "/in/GC1-2.mp4", "trial": 3}, "/p/x") is None
    stored = {"path": "/in/GC1-2.mp4", "metadata": {"trial": 2}}
    assert _WorkerProcess._task_trial(stored, "/p/x") is None
    assert _WorkerProcess._task_trial({**stamped, AQUARIUM_TRIAL_TASK_KEY: "x"}, "/p/x") is None
    assert _WorkerProcess._task_trial(stamped, "/p/Grupo_GC/Dia_01/Sujeito_01/Tentativa_2") is None


def test_sequential_and_parallel_put_the_trial_under_each_aquariums_subject(tmp_path):
    """Both modes end in ``Sujeito_*/Tentativa_N`` for the same video; only the
    anchor differs (project folders vs the video's own folder)."""
    from zebtrack.core.project.project_manager import ProjectManager
    from zebtrack.core.services import trial_policy
    from zebtrack.core.video.processing_worker import AQUARIUM_TRIAL_TASK_KEY, _WorkerProcess

    video = "/in/dual/GC1-2.mp4"
    pm = ProjectManager(settings_obj=None)
    pm.project_path = tmp_path
    pm.project_data = {
        "project_type": "pre-recorded",
        "_wizard_metadata": {"custom_regex_patterns": {"trial_pattern": r"-(\d+)\.\w+$"}},
        "batches": [{"videos": [{"path": video, "metadata": {"trial": 2}}]}],
    }
    aquarium = _aquarium(0, "CTRL", "1", 1)
    aq_metadata = {"group": "CTRL", "group_display_name": "CTRL", "subject": "1", "day": 1}

    sequential = pm.resolve_results_directory("GC1-2_aq1", video_path=video, metadata=aq_metadata)
    anchor = pm.resolve_results_directory("GC1-2", video_path=video)
    entry = pm.find_video_entry(path=video)
    assert entry is not None
    task = {
        **entry,
        AQUARIUM_TRIAL_TASK_KEY: trial_policy.resolve_entry_trial(entry, pm.project_data),
    }
    parallel = _WorkerProcess._aquarium_output_folders(
        anchor, [aquarium], trial=_WorkerProcess._task_trial(task, anchor)
    )[0]

    assert sequential == tmp_path / "Grupo_CTRL" / "Dia_01" / "Sujeito_01" / "Tentativa_2"
    assert anchor == tmp_path / "GC1-2"
    assert Path(parallel) == anchor / "Grupo_CTRL" / "Dia_01" / "Sujeito_1" / "Tentativa_2"


def test_sequential_registers_only_its_own_trajectory(tmp_path, caplog):
    """Reused zones send two videos to one design folder (INVENTORY B7): the
    sequential path took the first ``3_CoordMovimento*`` it listed, another video's."""
    import structlog.testing

    from zebtrack.coordinators.sequential_processing_coordinator import (
        SequentialProcessingCoordinator,
    )

    folder = tmp_path / "Grupo_CTRL" / "Dia_01" / "Sujeito_01"
    _touch(folder / "3_CoordMovimento_A_day1_aq1.parquet")  # another video, sorts first
    _touch(folder / "3_CoordMovimento_B_day2_aq1.parquet")

    with structlog.testing.capture_logs() as logs:
        found = SequentialProcessingCoordinator._own_aquarium_trajectory(
            "/in/B_day2.mp4", 0, folder
        )

    assert found == folder / "3_CoordMovimento_B_day2_aq1.parquet"
    (shared,) = [e for e in logs if e["event"].endswith("shared_aquarium_folder")]
    assert shared["other_trajectories"] == ["3_CoordMovimento_A_day1_aq1.parquet"]
    assert shared["log_level"] == "warning"


def test_the_videos_other_aquarium_in_the_folder_is_not_another_video(tmp_path):
    """Re-review #2: two aquariums of ONE video sharing a design write to one folder;
    aquarium 1's trajectory there is this video's, not "two videos share this design"."""
    import structlog.testing

    from zebtrack.coordinators.sequential_processing_coordinator import (
        SequentialProcessingCoordinator,
    )

    folder = tmp_path / "Sujeito_01"
    _touch(folder / "3_CoordMovimento_VID_aq1.parquet")
    _touch(folder / "3_CoordMovimento_VID_aq2.parquet")

    with structlog.testing.capture_logs() as logs:
        found = SequentialProcessingCoordinator._own_aquarium_trajectory("/in/VID.mp4", 1, folder)

    assert found == folder / "3_CoordMovimento_VID_aq2.parquet"
    assert [e for e in logs if e["event"].endswith("shared_aquarium_folder")] == []

    _touch(folder / "3_CoordMovimento_VID-2_aq1.parquet")  # another video, same prefix
    with structlog.testing.capture_logs() as logs:
        SequentialProcessingCoordinator._own_aquarium_trajectory("/in/VID.mp4", 1, folder)
    (shared,) = [e for e in logs if e["event"].endswith("shared_aquarium_folder")]
    assert shared["other_trajectories"] == ["3_CoordMovimento_VID-2_aq1.parquet"]


def test_sequential_without_its_trajectory_registers_none(tmp_path):
    import structlog.testing

    from zebtrack.coordinators.sequential_processing_coordinator import (
        SequentialProcessingCoordinator,
    )

    folder = tmp_path / "Sujeito_01"
    _touch(folder / "3_CoordMovimento_A_aq1.parquet")
    with structlog.testing.capture_logs() as logs:
        assert (
            SequentialProcessingCoordinator._own_aquarium_trajectory("/in/B.mp4", 0, folder) is None
        )
        assert (
            SequentialProcessingCoordinator._own_aquarium_trajectory(
                "/in/B.mp4", 0, tmp_path / "missing"
            )
            is None
        )
    events = [e["event"] for e in logs]
    assert "processing_coordinator.sequential.trajectory_missing" in events
    assert "processing_coordinator.sequential.results_dir_unreadable" in events


def test_sequential_alone_in_its_folder_warns_nothing(tmp_path):
    import structlog.testing

    from zebtrack.coordinators.sequential_processing_coordinator import (
        SequentialProcessingCoordinator,
    )

    folder = tmp_path / "Sujeito_01"
    _touch(folder / "3_CoordMovimento_B_aq2.parquet")
    _touch(folder / "1_ProcessingArea_B_aq2.parquet")
    with structlog.testing.capture_logs() as logs:
        found = SequentialProcessingCoordinator._own_aquarium_trajectory("/in/B.mp4", 1, folder)

    assert found == folder / "3_CoordMovimento_B_aq2.parquet"
    assert logs == []
