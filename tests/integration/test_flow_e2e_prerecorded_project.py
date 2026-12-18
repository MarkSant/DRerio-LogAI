"""End to end: a PRE-RECORDED PROJECT, from "process pending videos" to the reports.

The contract this guards
------------------------
A pre-recorded project is the flow where identity is the PATH, never the stem.
A longitudinal project films the same animal every day, so
``Dia_1/CECT_4/CECT_4.mp4`` and ``Dia_2/CECT_4/CECT_4.mp4`` share the
experiment id ``CECT_4``. The flow must, for each video:

* write every artefact into ``<project>/Grupo_X/Dia_YY/Sujeito_ZZ/`` derived from
  THAT video's metadata, so day 2 never overwrites day 1;
* process it with ITS OWN arena: the arena of video A is not the arena of
  video B (``save_zone_data`` no longer mirrors per-video zones into the global
  default of a pre-recorded project, see CLAUDE.md);
* record the immutable trajectory schema, in order;
* produce the individual report (``4_Relatorio_<base>.{docx,xlsx}``) and register
  it in the project entry of THAT video.

What runs for real
------------------
``VideoProcessingCoordinator.process_pending_project_videos`` — the handler of
the project's "process pending" action — with a real ``ProjectManager`` on
``tmp_path``, the real selection / validation / classification services, the real
``ProcessingWorker`` monitor thread and callbacks, the real ``_WorkerProcess``
loop (``run()``), the real ``VideoCompletionMixin`` and the real
``ReportGenerationCoordinator`` with a real ``AnalysisService``.

What is faked, and why
----------------------
Only the boundaries a headless test cannot cross:

* the PROCESS boundary — ``_WorkerProcess.start`` runs ``run()`` in this process
  (``is_alive``/``join`` follow suit). Spawning would re-import the module tree
  in the child, where the deterministic detector cannot be injected;
* the MODEL — the YOLO plugin class the worker imports becomes
  ``GoldenDeterministicPlugin`` (no weights, no inference variance); the rest of
  ``_initialize_detector`` runs for real;
* the worker's ``configure_logging`` — it would reconfigure structlog for the
  whole test session and write ``analysis_worker.log`` into the cwd.

Zones are saved exactly as the Zones tab saves them (raw pixels of the video,
no source size). The module fixture sets ``camera.desired_*`` to the video size;
the tests at the bottom keep the shipped 1280x720 reference and prove the
camera reference plays no part in a pre-recorded run (A8-001), and that a zone
which states its source size keeps it all the way to the worker (A8-002).

With trials (TASK-089): the lab films each animal three times a day
(``GC1-1.mp4`` .. ``GC1-3.mp4`` = group GC, animal 1, trials 1-3). The variant at
the bottom drives the same entry point on such a project, with the lab's trial
pattern ``-(\\d+)\\.\\w+$`` enriched exactly as the wizard does, and asserts each
trial gets its own ``Grupo_GC/Dia_01/Sujeito_01/Tentativa_N/`` folder.

Runs in CI's default job (no ``slow``/``gui`` marker).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from tests.helpers.flow_e2e import (
    build_processing_coordinator,
    flow_settings,
    make_zone,
    run_worker_in_process,
    wait_for_processing,
)
from tests.helpers.prerecorded_pipeline import (
    HEIGHT,
    TRAJECTORY_COLUMNS,
    WIDTH,
    write_golden_video,
)
from zebtrack.core.detection import ZoneData
from zebtrack.core.project.project_manager import ProjectManager
from zebtrack.core.project.project_workflow_service import ProjectWorkflowService
from zebtrack.core.services import trial_policy
from zebtrack.settings import Settings

pytestmark = pytest.mark.integration

STEM = "CECT_4"
GROUP = "CEC"
SUBJECT = 4

#: Video A (day 1) sees the whole tank; video B (day 2) only its right half.
#: The subject travels x = 100 -> 500 px and later zig-zags back to x ~ 280,
#: so a run with B's arena can only keep detections whose centre is at
#: x >= 320, while a run with A's arena keeps the left half too.
ARENA_A = [(40, 40), (600, 40), (600, 440), (40, 440)]
ARENA_B = [(320, 40), (600, 40), (600, 440), (320, 440)]
ROI_A = [(40, 40), (320, 40), (320, 440), (40, 440)]
ROI_B = [(320, 40), (460, 40), (460, 440), (320, 440)]


def _entry(pm: ProjectManager, path: str) -> dict[str, Any]:
    entry = pm.find_video_entry(path=path)
    assert entry is not None, f"{path} is not in the project"
    return entry


def _run_project(root: Path, settings: Settings, zones: dict[int, ZoneData]) -> dict[str, Any]:
    """Create the project in ``root``, process both days, return what the tests read."""
    videos = {}
    for day in (1, 2):
        path = root / "videos" / f"Dia_{day}" / STEM / f"{STEM}.mp4"
        path.parent.mkdir(parents=True)
        try:
            write_golden_video(path)
        except RuntimeError as exc:  # pragma: no cover - codec-less runner
            pytest.skip(str(exc))
        videos[day] = path

    with pytest.MonkeyPatch.context() as monkeypatch:
        run_worker_in_process(monkeypatch)
        project_dir = root / "project"
        pm = ProjectManager(settings_obj=settings)
        pm.create_new_project(
            project_dir,
            "pre-recorded",
            video_files=[
                {
                    "path": str(videos[day]),
                    "metadata": {"group": GROUP, "day": day, "subject": SUBJECT},
                }
                for day in (1, 2)
            ],
        )
        stored = {day: _entry(pm, str(videos[day]))["path"] for day in (1, 2)}
        for day, zone in zones.items():
            pm.save_zone_data(zone, stored[day])

        coordinator = build_processing_coordinator(pm, settings)
        coordinator.process_pending_project_videos([stored[1], stored[2]])
        wait_for_processing(coordinator)

    return {
        "project_dir": project_dir,
        "videos": videos,
        "stored_paths": stored,
        "pm": pm,
        "folders": {
            day: project_dir / f"Grupo_{GROUP}" / f"Dia_{day:02d}" / f"Sujeito_{SUBJECT:02d}"
            for day in (1, 2)
        },
    }


@pytest.fixture(scope="module")
def project_run(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Process both days once, with zones shaped exactly like the Zones tab saves them."""
    return _run_project(
        tmp_path_factory.mktemp("flow_prerecorded_project"),
        flow_settings(),
        {1: make_zone(ARENA_A, ROI_A, "Esquerda"), 2: make_zone(ARENA_B, ROI_B, "Faixa")},
    )


def test_each_day_lands_in_its_own_group_day_subject_folder(project_run: dict) -> None:
    for day, folder in project_run["folders"].items():
        for name in (
            f"1_ProcessingArea_{STEM}.parquet",
            f"3_CoordMovimento_{STEM}.parquet",
            f"4_Relatorio_{STEM}.docx",
            f"4_Relatorio_{STEM}.xlsx",
        ):
            assert (folder / name).is_file(), f"day {day}: {name} missing in {folder}"


def test_nothing_is_written_next_to_the_source_videos(project_run: dict) -> None:
    """The project's tree is the only destination; the input folders stay clean."""
    for video in project_run["videos"].values():
        assert sorted(p.name for p in video.parent.iterdir()) == [video.name]


def test_trajectory_keeps_the_immutable_schema(project_run: dict) -> None:
    for day, folder in project_run["folders"].items():
        df = pd.read_parquet(folder / f"3_CoordMovimento_{STEM}.parquet")
        assert list(df.columns) == TRAJECTORY_COLUMNS, f"day {day}"
        assert len(df) > 0, f"day {day}: the trajectory is empty"


def test_each_video_was_processed_with_its_own_arena(project_run: dict) -> None:
    """Day 2's arena is the right half; day 1's is the whole tank."""
    folders = project_run["folders"]
    day1 = pd.read_parquet(folders[1] / f"3_CoordMovimento_{STEM}.parquet")
    day2 = pd.read_parquet(folders[2] / f"3_CoordMovimento_{STEM}.parquet")

    assert (day1["x_center_px"] < 320).any(), "day 1 lost the left half of its arena"
    assert (day2["x_center_px"] >= 320 - 12).all(), (
        "day 2 kept detections outside its own arena — it ran with another video's"
    )
    assert len(day1) > len(day2)

    arena1 = pd.read_parquet(folders[1] / f"1_ProcessingArea_{STEM}.parquet")
    arena2 = pd.read_parquet(folders[2] / f"1_ProcessingArea_{STEM}.parquet")
    assert not arena1.equals(arena2), "both days recorded the same arena polygon"


def test_day_two_did_not_overwrite_day_one(project_run: dict) -> None:
    """Different arenas -> different numbers; equal reports would mean one copy."""
    folders = project_run["folders"]
    traj1 = (folders[1] / f"3_CoordMovimento_{STEM}.parquet").read_bytes()
    traj2 = (folders[2] / f"3_CoordMovimento_{STEM}.parquet").read_bytes()
    assert traj1 != traj2
    sheet1 = pd.read_excel(folders[1] / f"4_Relatorio_{STEM}.xlsx", sheet_name=0)
    sheet2 = pd.read_excel(folders[2] / f"4_Relatorio_{STEM}.xlsx", sheet_name=0)
    assert not sheet1.equals(sheet2)


def test_the_project_registers_each_report_on_its_own_entry(project_run: dict) -> None:
    pm: ProjectManager = project_run["pm"]
    for day, stored in project_run["stored_paths"].items():
        entry = pm.find_video_entry(path=stored)
        assert entry is not None
        folder = project_run["folders"][day]
        # ``update_video_status(..., "complete")`` persists the canonical "processed".
        assert entry.get("status") == "processed", f"day {day}: {entry.get('status')}"
        files = entry.get("parquet_files") or {}
        expected = {
            "trajectory": folder / f"3_CoordMovimento_{STEM}.parquet",
            "report_docx": folder / f"4_Relatorio_{STEM}.docx",
            "summary_excel": folder / f"4_Relatorio_{STEM}.xlsx",
        }
        for key, path in expected.items():
            assert files.get(key), f"day {day}: {key} not registered: {files}"
            assert Path(files[key]).resolve() == path.resolve(), f"day {day}: {key}"
        assert Path(entry["results_dir"]).resolve() == folder.resolve()


def test_identity_is_the_path_even_for_byte_identical_videos(project_run: dict) -> None:
    """Both days are the SAME bytes (same sha256) and the same stem.

    Only the path tells the two entries apart, so any lookup by stem or by
    content hash would have folded day 2 into day 1.
    """
    pm: ProjectManager = project_run["pm"]
    entries = [_entry(pm, p) for p in project_run["stored_paths"].values()]
    assert entries[0] is not entries[1]
    assert entries[0]["sha256"] == entries[1]["sha256"]
    assert [e["metadata"]["day"] for e in entries] == [1, 2]


def _halved(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
    return [(x // 2, y // 2) for x, y in points]


def test_project_worker_receives_the_zone_source_size(tmp_path: Path) -> None:
    """Zones that DO state their source size must be scaled from it (A8-002).

    Shipped camera reference (1280x720), a 640x480 video, and both arenas saved
    at HALF size WITH ``source_video_width/height = 320x240``, as a zone drawn on
    a 320x240 proxy would be. Only that metadata turns the half-size polygon back
    into the whole tank: without it the worker reads the points as this video's
    own pixels (the A8-001 default), the arena ends at x = 300 and the subject's
    walk to x = 500 px is dropped. So this fails exactly when the project batch
    (``_load_zones_for_eligible_videos``) strips ``metadata`` on the way to the
    worker, whatever the default for zones without a size.
    """
    half = (WIDTH // 2, HEIGHT // 2)
    run = _run_project(
        tmp_path,
        flow_settings(camera_matches_video=False),
        {
            1: make_zone(_halved(ARENA_A), _halved(ROI_A), "Esquerda", source_size=half),
            2: make_zone(_halved(ARENA_A), _halved(ROI_A), "Esquerda", source_size=half),
        },
    )
    for day in (1, 2):
        df = pd.read_parquet(run["folders"][day] / f"3_CoordMovimento_{STEM}.parquet")
        assert df["x_center_px"].max() > 400, f"day {day}"


def test_zones_without_a_source_size_are_this_videos_pixels(tmp_path: Path) -> None:
    """Shipped 1280x720 camera reference, 640x480 videos, zones with NO source size.

    That is how every Zones-tab zone is saved (A8-001): raw pixels of the video
    they belong to. The camera reference is the live camera's resolution, never
    a coordinate base for a file, so the whole-tank arena must keep the walk to
    x = 500 px on both days.
    """
    run = _run_project(
        tmp_path,
        flow_settings(camera_matches_video=False),
        {1: make_zone(ARENA_A, ROI_A, "Esquerda"), 2: make_zone(ARENA_A, ROI_A, "Esquerda")},
    )
    for day in (1, 2):
        df = pd.read_parquet(run["folders"][day] / f"3_CoordMovimento_{STEM}.parquet")
        assert df["x_center_px"].max() > 400, f"day {day}"


# --- with trials (TASK-089 S1, CONTRACTS §3.2) -------------------------------------

LAB_TRIALS = (1, 2, 3)
LAB_PATTERNS = {
    "group_pattern": "(GC)",
    "subject_pattern": r"GC(\d+)-",
    "trial_pattern": r"-(\d+)\.\w+$",
}


@pytest.fixture(scope="module")
def trials_run(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Three trials of one animal on one day, processed through "process pending"."""
    root = tmp_path_factory.mktemp("flow_prerecorded_trials")
    source = root / "VideosGC-Dia1"
    source.mkdir()
    videos = {}
    for trial in LAB_TRIALS:
        path = source / f"GC1-{trial}.mp4"
        try:
            write_golden_video(path)
        except RuntimeError as exc:  # pragma: no cover - codec-less runner
            pytest.skip(str(exc))
        videos[trial] = path

    video_files = [
        {"path": str(videos[t]), "metadata": {"group": "GC", "day": 1, "subject": 1}}
        for t in LAB_TRIALS
    ]
    assert ProjectWorkflowService._enrich_videos_with_trials(video_files, LAB_PATTERNS) == []

    settings = flow_settings()
    with pytest.MonkeyPatch.context() as monkeypatch:
        run_worker_in_process(monkeypatch)
        project_dir = root / "project"
        pm = ProjectManager(settings_obj=settings)
        pm.create_new_project(
            project_dir,
            "pre-recorded",
            video_files=video_files,
            _wizard_metadata={"custom_regex_patterns": dict(LAB_PATTERNS)},
        )
        stored = {t: _entry(pm, str(videos[t]))["path"] for t in LAB_TRIALS}
        for trial in LAB_TRIALS:
            pm.save_zone_data(make_zone(ARENA_A, ROI_A, "Esquerda"), stored[trial])

        coordinator = build_processing_coordinator(pm, settings)
        coordinator.process_pending_project_videos([stored[t] for t in LAB_TRIALS])
        wait_for_processing(coordinator)
        # S3: the unified report of the three trials (CONTRACTS §5.4, §9).
        reports = coordinator._report_coordinator
        assert reports is not None
        reports.generate_unified_report([stored[t] for t in LAB_TRIALS], replace_existing=True)

    subject = project_dir / "Grupo_GC" / "Dia_01" / "Sujeito_01"
    return {
        "unified_dir": project_dir / "unified_reports" / "total",
        "pm": pm,
        "videos": videos,
        "stored_paths": stored,
        "subject_dir": subject,
        "folders": {t: subject / f"Tentativa_{t}" for t in LAB_TRIALS},
    }


def test_trials_each_trial_lands_in_its_own_tentativa_folder(trials_run: dict) -> None:
    for trial, folder in trials_run["folders"].items():
        stem = f"GC1-{trial}"
        for name in (
            f"1_ProcessingArea_{stem}.parquet",
            f"3_CoordMovimento_{stem}.parquet",
            f"4_Relatorio_{stem}.docx",
            f"4_Relatorio_{stem}.xlsx",
        ):
            assert (folder / name).is_file(), f"trial {trial}: {name} missing in {folder}"
        others = sorted(p.name for p in folder.glob("3_CoordMovimento_*"))
        assert others == [f"3_CoordMovimento_{stem}.parquet"], f"trial {trial}: {others}"


def test_trials_the_subject_folder_holds_only_the_trial_folders(trials_run: dict) -> None:
    assert sorted(p.name for p in trials_run["subject_dir"].iterdir()) == [
        "Tentativa_1",
        "Tentativa_2",
        "Tentativa_3",
    ]


def test_trials_keep_the_immutable_trajectory_schema(trials_run: dict) -> None:
    for trial, folder in trials_run["folders"].items():
        df = pd.read_parquet(folder / f"3_CoordMovimento_GC1-{trial}.parquet")
        assert list(df.columns) == TRAJECTORY_COLUMNS, f"trial {trial}"
        assert len(df) > 0, f"trial {trial}: the trajectory is empty"


def test_trials_each_entry_registers_its_own_trial_folder(trials_run: dict) -> None:
    pm: ProjectManager = trials_run["pm"]
    for trial, stored in trials_run["stored_paths"].items():
        entry = pm.find_video_entry(path=stored)
        assert entry is not None
        folder = trials_run["folders"][trial]
        assert trial_policy.trial_of_entry(entry) == trial
        assert trial_policy.resolve_entry_trial(entry, pm.project_data) == trial
        assert Path(entry["results_dir"]).resolve() == folder.resolve(), f"trial {trial}"
        trajectory = (entry.get("parquet_files") or {}).get("trajectory")
        assert trajectory, f"trial {trial}: trajectory not registered"
        assert (
            Path(trajectory).resolve()
            == (folder / f"3_CoordMovimento_GC1-{trial}.parquet").resolve()
        )


def test_trials_the_project_declares_them_and_no_cell_is_duplicated(trials_run: dict) -> None:
    pm: ProjectManager = trials_run["pm"]
    assert trial_policy.trials_enabled(pm.project_data)
    assert trial_policy.duplicate_cells(pm.get_all_videos(), pm.project_data) == {}


def test_the_project_without_a_pattern_has_no_trial_anywhere(project_run: dict) -> None:
    """The no-trial run above: no trial key on any entry and no Tentativa folder."""
    pm: ProjectManager = project_run["pm"]
    assert not trial_policy.trials_enabled(pm.project_data)
    assert all(trial_policy.trial_of_entry(e) is None for e in pm.get_all_videos())
    assert not list(project_run["project_dir"].rglob("Tentativa_*"))


def _trials_unified_sheets(trials_run: dict) -> dict[str, pd.DataFrame]:
    workbooks = sorted(trials_run["unified_dir"].glob("unified_summary_*.xlsx"))
    assert len(workbooks) == 1, workbooks
    return pd.read_excel(workbooks[0], sheet_name=None)


def test_trials_summaries_carry_the_trial_column(trials_run: dict) -> None:
    """CONTRACTS §5.1: each ``<stem>_summary.parquet`` says which trial it is."""
    for trial, folder in trials_run["folders"].items():
        summary = pd.read_parquet(folder / f"GC1-{trial}_summary.parquet")
        assert list(summary[trial_policy.TRIAL_COLUMN]) == [trial]


def test_trials_unified_report_has_the_trial_column_and_every_level(trials_run: dict) -> None:
    sheets = _trials_unified_sheets(trials_run)
    assert list(sheets) == [
        "Data",
        "Descriptive Stats",
        "Notes",
        "animal_day",
        "group_day_trial",
        "group_day",
        "learning_curve",
        "wide_by_animal",
    ]
    data = sheets["Data"]
    assert list(data.columns[:4]) == ["Group", "Subject", "Day", "Trial"]
    assert sorted(data["Trial"]) == list(LAB_TRIALS)


def test_trials_of_one_animal_count_as_one_animal(trials_run: dict) -> None:
    """Three trials of GC 1: n = 1 animal everywhere, never 3 (pseudo-replication)."""
    sheets = _trials_unified_sheets(trials_run)
    assert list(sheets["animal_day"]["n_trials"]) == [3]
    assert list(sheets["group_day"]["n_animals"]) == [1]
    assert set(sheets["group_day_trial"]["n_animals"]) == {1}
    assert list(sheets["learning_curve"]["session"]) == ["D1-T1", "D1-T2", "D1-T3"]
    assert len(sheets["wide_by_animal"]) == 1
    counts = [c for c in sheets["Descriptive Stats"].columns if c.endswith("_count")]
    assert counts and {int(sheets["Descriptive Stats"][c].iloc[0]) for c in counts} <= {0, 1}
