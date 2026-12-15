"""Regressões do layout de saída multi-aquário por metadados.

Cobre:
- ``VideoCompletionMixin._scan_multi_aquarium_outputs`` agora é RECURSIVO: acha as
  trajetórias de cada aquário tanto no layout antigo ``aquarium_N/`` quanto no novo
  por metadados ``Grupo_X/Dia_YY/Sujeito_Z/`` (sob a pasta-raiz ``<video>_results``).
- ``ReportGenerationCoordinator._build_aquarium_report_base`` nomeia o relatório por
  metadados: ``Grupo_Sujeito_DiaN`` (ex.: ``Controle_S01_Dia1``).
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
    """Nome do relatório vem dos metadados: ``Grupo_Sujeito_DiaN``."""
    base = ReportGenerationCoordinator._build_aquarium_report_base(
        {"group": "Controle", "subject": "S01", "day": 1}, 0
    )
    assert base == "Controle_S01_Dia1"


def test_report_base_sanitizes_and_extracts_day():
    """Sanitiza espaços/caracteres e extrai dígitos do dia (ex.: 'Dia 3')."""
    base = ReportGenerationCoordinator._build_aquarium_report_base(
        {"group": "Grupo Teste", "subject": "S 02", "day": "Dia 3"}, 1
    )
    assert base == "Grupo_Teste_S_02_Dia3"


def test_report_base_falls_back_when_missing():
    """Sem metadados, cai em ``aquario_{N+1}_S{NN}_Dia1``."""
    base = ReportGenerationCoordinator._build_aquarium_report_base({}, 1)
    assert base == "aquario_2_S02_Dia1"


# --- one folder rule for every multi-aquarium path (INVENTORY B1, B7) ----------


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


def test_worker_uses_the_folders_resolved_by_the_project():
    from zebtrack.core.video.processing_worker import _WorkerProcess

    aquariums = [_aquarium(0, "CTRL", "1", 1), _aquarium(1, "CBD", "2", 2)]
    folders = _WorkerProcess._aquarium_output_folders(
        "/p/DUAL_01", aquariums, {0: "/p/Grupo_CTRL/Dia_01/Sujeito_01", "1": "/p/x"}
    )

    assert folders == {0: "/p/Grupo_CTRL/Dia_01/Sujeito_01", 1: "/p/x"}


def test_worker_without_a_project_keeps_its_own_rule_under_the_results_folder():
    """A single video has no project to resolve with: ``<video>_results/Grupo_X/...``."""
    from zebtrack.core.video.processing_worker import _WorkerProcess

    aquariums = [_aquarium(0, "CTRL", "1", 1), _aquarium(1, "Controle Ação", "S02", 2)]
    folders = _WorkerProcess._aquarium_output_folders("/v/DUAL_results", aquariums, None)

    assert {k: Path(v).as_posix() for k, v in folders.items()} == {
        0: "/v/DUAL_results/Grupo_CTRL/Dia_01/Sujeito_1",
        1: "/v/DUAL_results/Grupo_Controle_Ação/Dia_02/Sujeito_S02",
    }


def test_completion_reads_the_resolved_folders_and_the_aquarium_design(tmp_path):
    """The parallel path used to register each aquarium with group/subject "" and
    day 1, so the unified report showed group and subject N/A (B1)."""
    from unittest.mock import MagicMock

    from zebtrack.core.detection import MultiAquariumZoneData

    dirs = {
        0: tmp_path / "Grupo_CTRL" / "Dia_01" / "Sujeito_01",
        1: tmp_path / "Grupo_CBD" / "Dia_02" / "Sujeito_02",
    }
    for aq_id, folder in dirs.items():
        _touch(folder / f"3_CoordMovimento_DUAL_01_aquarium_{aq_id + 1}.parquet")
    # A sibling video's trajectory in the same folder is not this video's output.
    _touch(dirs[0] / "3_CoordMovimento_OTHER_aquarium_1.parquet")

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

    video = tmp_path / "DUAL_01.mp4"
    per_video = tmp_path / "DUAL_01"
    per_video.mkdir()
    host._on_video_completed(
        [
            {
                "path": str(video),
                "results_dir": str(per_video),
                "experiment_id": "DUAL_01",
                "aquarium_results_dirs": {k: str(v) for k, v in dirs.items()},
            }
        ],
        0,
        1,
        "DUAL_01",
        True,
    )

    registered = host.project_manager.register_multi_aquarium_outputs.call_args.kwargs
    outputs = registered["outputs_by_aquarium"]
    assert {aq: Path(o["parquet_files"]["trajectory"]).name for aq, o in outputs.items()} == {
        0: "3_CoordMovimento_DUAL_01_aquarium_1.parquet",
        1: "3_CoordMovimento_DUAL_01_aquarium_2.parquet",
    }
    assert {aq: Path(o["results_dir"]) for aq, o in outputs.items()} == dirs
    assert {aq: (o["group"], o["subject_id"], o["day"]) for aq, o in outputs.items()} == {
        0: ("CTRL", "1", 1),
        1: ("CBD", "2", 2),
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
