"""Characterisation net: what every flow writes TODAY, pinned before the Trial dimension.

Why this exists
---------------
TASK-089 (``docs/tasks/v8.2/trials/PLAN.md``) adds an optional 4th design dimension,
the Trial, to every flow. The user's constraint is that a project which declares no
trials comes out **identical** to today's. These tests capture today's output of
every flow and compare it with committed goldens under
``tests/fixtures/characterization/``; every stage of TASK-089 must keep them green.

What is compared (per scenario)
-------------------------------
* the folder tree, relative to the scenario root, every file and folder name;
* every summary / unified table: columns, row count and values (pre-recorded) or
  the identity columns only (live: its timestamp is a processing clock);
* the frame-level artefacts (trajectory, sidecars, ledger): columns and row count;
* every ``.xlsx``: sheet names, header rows, and all rows when deterministic;
* every ``.docx``: the heading list (style + text);
* every ``project_config.json``: top-level keys and the video entries, volatile
  fields masked; plus the pure rules the Trial will extend (results-folder
  resolution, combined regex, wizard enrichment, completed-session scan).

Normalised: the scenario root (``<ROOT>``), wall-clock stamps (``<TS>``,
``<DATETIME>``), and floats (6 decimals, compared with a 1e-6 tolerance). See
``tests/helpers/characterization.py``.

What runs for real, and what is faked
-------------------------------------
The same boundaries as the four flow e2e tests (``tests/helpers/flow_e2e.py``,
``tests/helpers/live_flow.py``): only the worker PROCESS boundary, the MODEL and the
CAMERA are replaced. Barnes trajectories come from the real worker
(``run_barnes_pipeline``) and are then reported through the real project chain.

Regenerating the goldens (deliberately, never automatically)::

    ZEBTRACK_UPDATE_CHARACTERIZATION=1 pytest tests/integration/test_characterization_outputs.py -n0

A difference on a project without trials is a regression and blocks a TASK-089
merge. A deliberate change (Barnes metrics v2 in S6) regenerates its golden and
the commit justifies every line of the golden diff.

Runs in CI's default job (``integration`` marker only, ~1 min).
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import cv2
import numpy as np
import pandas as pd
import pytest

from tests.helpers.characterization import (
    VIDEO_HASH_MARK,
    assert_matches_golden,
    diff_snapshots,
    normalize_value,
    snapshot_entry,
    snapshot_outputs,
)
from tests.helpers.flow_e2e import (
    build_processing_coordinator,
    flow_settings,
    make_zone,
    run_worker_in_process,
    wait_for_processing,
)
from tests.helpers.live_flow import build_live_rig, drive_live_session
from tests.helpers.prerecorded_pipeline import (
    ARENA_POLYGON,
    BARNES_ARENA,
    BARNES_TOCA,
    FPS,
    HEIGHT,
    ROI_LEFT,
    WIDTH,
    GoldenDeterministicPlugin,
    load_pristine_settings,
    run_barnes_pipeline,
    subject_center,
    write_golden_video,
)
from zebtrack.analysis.analysis_service import AnalysisService
from zebtrack.analysis.protocols.barnes.contract import expected_roi_names, hole_roi_name
from zebtrack.analysis.protocols.base import ProtocolId, set_protocol_input
from zebtrack.coordinators.report_generation_coordinator import ReportGenerationCoordinator
from zebtrack.core.conditions.presets import barnes_maze_preset_v2
from zebtrack.core.detection import AquariumData, MultiAquariumZoneData, ZoneData
from zebtrack.core.project.metadata_manager import MetadataManager
from zebtrack.core.project.project_manager import ProjectManager
from zebtrack.core.project.project_workflow_service import ProjectWorkflowService
from zebtrack.core.services.session_duration_resolver import duration_override_key
from zebtrack.core.state_manager import StateManager
from zebtrack.ui.wizard.models import MultiAquariumData

pytestmark = pytest.mark.integration

LEGACY_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "legacy" / "project_7_2_0"

#: Pre-recorded project: two groups, a longitudinal subject (same stem on two
#: days), and one ROI per video so that every animal has different numbers.
ARENA = [(40, 40), (600, 40), (600, 440), (40, 440)]
# Every project declares its tank, as the wizard does; the cm-calibrated summary path
# is the one these goldens pin. The single video declares none (0 x 0, "no
# calibration"), so its summary is the pixel-unit one (INVENTORY.md B2).
TANK_CM = (20.0, 15.0)
PRERECORDED_VIDEOS: tuple[tuple[str, str, int, int, list[tuple[int, int]], str], ...] = (
    ("Dia_1/CTRL_1.mp4", "CTRL", 1, 1, [(40, 40), (320, 40), (320, 440), (40, 440)], "Esquerda"),
    ("Dia_1/CTRL_2.mp4", "CTRL", 2, 1, [(320, 40), (600, 40), (600, 440), (320, 440)], "Direita"),
    ("Dia_1/CBD_1/CBD_1.mp4", "CBD", 1, 1, [(200, 40), (440, 40), (440, 440), (200, 440)], "Meio"),
    ("Dia_2/CBD_1/CBD_1.mp4", "CBD", 1, 2, [(40, 40), (600, 40), (600, 240), (40, 240)], "Topo"),
)


def _skip_without_codec(exc: RuntimeError) -> None:  # pragma: no cover - codec-less runner
    pytest.skip(f"cannot write the fixture video: {exc}")


def _report_coordinator(pm: ProjectManager, settings: Any) -> ReportGenerationCoordinator:
    """The report coordinator as ``di_registrations`` wires it, headless."""
    return ReportGenerationCoordinator(
        state_manager=StateManager(),
        project_manager=pm,
        settings_obj=settings,
        settings_baseline=settings,
        analysis_service=AnalysisService(settings_obj=settings),
    )


# ---------------------------------------------------------------------------
# Scenario 1: multi-group pre-recorded project (+ unified total and partial)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def prerecorded_project(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("char_prerecorded")
    settings = flow_settings()
    videos: list[Path] = []
    for rel, *_rest in PRERECORDED_VIDEOS:
        path = root / "videos" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            write_golden_video(path)
        except RuntimeError as exc:  # pragma: no cover
            _skip_without_codec(exc)
        videos.append(path)

    project_dir = root / "project"
    with pytest.MonkeyPatch.context() as monkeypatch:
        run_worker_in_process(monkeypatch)
        pm = ProjectManager(settings_obj=settings)
        pm.create_new_project(
            project_dir,
            "pre-recorded",
            aquarium_width_cm=TANK_CM[0],
            aquarium_height_cm=TANK_CM[1],
            video_files=[
                {"path": str(path), "metadata": {"group": g, "day": d, "subject": s}}
                for path, (_rel, g, s, d, _roi, _name) in zip(
                    videos, PRERECORDED_VIDEOS, strict=True
                )
            ],
        )
        stored = [cast(dict, pm.find_video_entry(path=str(p)))["path"] for p in videos]
        for path, (_rel, _g, _s, _d, roi, name) in zip(stored, PRERECORDED_VIDEOS, strict=True):
            pm.save_zone_data(make_zone(ARENA, roi, name), path)

        coordinator = build_processing_coordinator(pm, settings)
        coordinator.process_pending_project_videos(stored)
        wait_for_processing(coordinator)
        reports = coordinator._report_coordinator
        assert reports is not None
        reports.generate_unified_report(stored, replace_existing=True)
        reports.generate_unified_report(stored[:2], replace_existing=True, report_scope="selected")
    return {"root": root, "project_dir": project_dir, "pm": pm, "stored": stored}


def test_prerecorded_project_outputs(prerecorded_project: dict) -> None:
    snapshot = snapshot_outputs(prerecorded_project["root"], exclude=("videos",))
    assert_matches_golden("prerecorded_project", snapshot)


def test_prerecorded_project_entries_and_folders(prerecorded_project: dict) -> None:
    """What the project's readers resolve for each entry, without trials."""
    pm: ProjectManager = prerecorded_project["pm"]
    root: Path = prerecorded_project["root"]
    rows = []
    for path in prerecorded_project["stored"]:
        entry = cast(dict, pm.find_video_entry(path=path))
        rows.append(
            {
                "entry": snapshot_entry(entry, root),
                "resolved": normalize_value(
                    pm.resolve_results_directory(Path(path).stem, video_path=path), root
                ),
                "metadata_for_experiment": snapshot_entry(
                    pm.get_metadata_for_experiment(Path(path).stem, video_path=path), root
                ),
            }
        )
    assert_matches_golden("prerecorded_project_entries", rows)


# ---------------------------------------------------------------------------
# Scenario 2: single video, no project
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def single_video(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("char_single")
    video = root / "input" / "SINGLE_01.mp4"
    video.parent.mkdir(parents=True)
    try:
        write_golden_video(video)
    except RuntimeError as exc:  # pragma: no cover
        _skip_without_codec(exc)
    settings = flow_settings()
    with pytest.MonkeyPatch.context() as monkeypatch:
        run_worker_in_process(monkeypatch)
        pm = ProjectManager(settings_obj=settings)
        coordinator = build_processing_coordinator(pm, settings)
        coordinator.start_single_video_processing(
            video_path=str(video),
            config={},
            zone_data=make_zone(
                [(int(x), int(y)) for x, y in ARENA_POLYGON],
                [(int(x), int(y)) for x, y in ROI_LEFT],
                "Esquerda",
            ),
        )
        wait_for_processing(coordinator)
    return {"root": root, "video": video, "pm": pm}


def test_single_video_outputs(single_video: dict) -> None:
    root: Path = single_video["root"]
    pm: ProjectManager = single_video["pm"]
    entry = cast(dict, pm.find_video_entry(path=str(single_video["video"])))
    snapshot = {
        "outputs": snapshot_outputs(root, exclude=()),
        "entry": snapshot_entry(entry, root),
        "project_path": normalize_value(pm.project_path, root),
    }
    assert_matches_golden("single_video", snapshot)


# ---------------------------------------------------------------------------
# Scenario 3 and 4: live project and live ad-hoc session
# ---------------------------------------------------------------------------

LIVE_FRAMES = 40
#: Live numbers depend on a processing clock: only these columns are pinned.
#: Identity columns of the live tables, under both their raw names (summaries,
#: trajectories) and the display names the unified files are written with.
LIVE_IDENTITY_COLUMNS = (
    "group_id",
    "group",
    "group_display_name",
    "Group",
    "subject",
    "subject_id",
    "Subject",
    "day",
    "Day",
    "experiment_id",
    "Experiment ID",
    "aquarium_id",
    "Aquarium",
)


@pytest.fixture(scope="module")
def live_project(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("char_live_project")
    weight = root / "scripted.pt"
    weight.write_bytes(b"not a real model")
    project_dir = root / "project"
    with pytest.MonkeyPatch.context() as monkeypatch:
        settings = flow_settings()
        pm = ProjectManager(settings_obj=settings)
        pm.create_new_project(
            project_dir,
            "live",
            aquarium_width_cm=TANK_CM[0],
            aquarium_height_cm=TANK_CM[1],
            group_names=["CTRL"],
            num_groups=1,
            experiment_days=1,
            subjects_per_group=2,
            animals_per_aquarium=1,
            analysis_interval_frames=1,
            display_interval_frames=1,
            recording_duration_s=600,
        )
        pm.save_zone_data(
            make_zone(
                [(int(x), int(y)) for x, y in ARENA_POLYGON],
                [(int(x), int(y)) for x, y in ROI_LEFT],
                "Esquerda",
            )
        )
        rig = build_live_rig(monkeypatch, pm, settings, frames=LIVE_FRAMES, weight_file=weight)
        session = drive_live_session(
            rig,
            lambda: rig.coordinator.start_live_project_session(
                day=1,
                group="CTRL",
                subject="1",
                duration_s=600,
                camera_index_override=0,
                zones_validated=True,
            ),
        )
        reloaded = ProjectManager(settings_obj=settings)
        reloaded.load_project(project_dir)
        paths = [str(v["path"]) for v in reloaded.get_all_videos()]
        _report_coordinator(reloaded, settings).generate_unified_report(
            paths, replace_existing=True
        )
    return {
        "root": root,
        "project_dir": project_dir,
        "session": session,
        "pm": reloaded,
    }


def test_live_project_outputs(live_project: dict) -> None:
    root: Path = live_project["root"]
    pm: ProjectManager = live_project["pm"]
    snapshot = {
        "outputs": snapshot_outputs(root, values=LIVE_IDENTITY_COLUMNS, exclude=("scripted.pt",)),
        "completed_sessions": sorted(list(s) for s in pm.get_completed_sessions()),
    }
    assert_matches_golden("live_project", snapshot)


@pytest.fixture(scope="module")
def live_adhoc(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("char_live_adhoc")
    weight = root / "scripted.pt"
    weight.write_bytes(b"not a real model")
    output = root / "sessions"
    with pytest.MonkeyPatch.context() as monkeypatch:
        settings = flow_settings()
        pm = ProjectManager(settings_obj=settings)
        pm.save_zone_data(
            make_zone(
                [(int(x), int(y)) for x, y in ARENA_POLYGON],
                [(int(x), int(y)) for x, y in ROI_LEFT],
                "Esquerda",
            ),
            persist=False,
        )
        rig = build_live_rig(monkeypatch, pm, settings, frames=LIVE_FRAMES, weight_file=weight)
        session = drive_live_session(
            rig,
            lambda: rig.coordinator.start_session_from_config(
                {
                    "camera_index": 0,
                    "duration_s": 600,
                    "experiment_id": "ADHOC_CAM",
                    "output_folder": str(output),
                    "record_video": True,
                    "analysis_interval_frames": 1,
                    "display_interval_frames": 1,
                },
                zones_validated=True,
            ),
        )
    return {"root": root, "session": session, "pm": pm}


def test_live_adhoc_outputs(live_adhoc: dict) -> None:
    root: Path = live_adhoc["root"]
    pm: ProjectManager = live_adhoc["pm"]
    entries = [
        snapshot_entry(v, root)
        for v in pm.get_all_videos()
        if Path(str(v.get("path", ""))).parent == live_adhoc["session"]
    ]
    snapshot = {
        "outputs": snapshot_outputs(root, values=LIVE_IDENTITY_COLUMNS, exclude=("scripted.pt",)),
        "entry_keys": [sorted(e) for e in entries],
        "metadata": [e.get("metadata") for e in entries],
    }
    assert_matches_golden("live_adhoc", snapshot)


# ---------------------------------------------------------------------------
# Scenario 5: multi-aquarium pre-recorded video in a project
# ---------------------------------------------------------------------------


class _AllSquaresPlugin(GoldenDeterministicPlugin):
    """Every drawn square (one per aquarium), largest first; deterministic."""

    def detect(
        self, frame: np.ndarray, conf_threshold: float | None = None
    ) -> list[tuple[int, int, int, int, float, int | None, int]]:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        contours, _ = cv2.findContours(gray, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        boxes = sorted((cv2.boundingRect(c) for c in contours), key=lambda b: (b[0], b[1]))
        # Class 1: under the legacy two-class map (no names) class 0 is the
        # aquarium and class 1 the fish.
        return [(x, y, x + w, y + h, 0.99, None, 1) for x, y, w, h in boxes if w * h >= 100]


def _write_dual_video(path: Path) -> None:
    """One square per half of the frame, both following ``subject_center``."""
    fourcc = cast(Any, cv2).VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, FPS, (WIDTH, HEIGHT))
    if not writer.isOpened():
        raise RuntimeError(f"Failed to open a VideoWriter for {path}")
    try:
        for i in range(FPS * 12):
            frame = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
            cx, cy = subject_center(i)
            left = 60 + (cx - 100) // 2
            for x in (left, left + 340):
                cv2.rectangle(frame, (x - 12, cy - 12), (x + 12, cy + 12), (255, 255, 255), -1)
            writer.write(frame)
    finally:
        writer.release()


@pytest.fixture(scope="module")
def multi_aquarium_project(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("char_multi_aquarium")
    video = root / "videos" / "DUAL_01.mp4"
    video.parent.mkdir(parents=True)
    try:
        _write_dual_video(video)
    except RuntimeError as exc:  # pragma: no cover
        _skip_without_codec(exc)
    settings = flow_settings()
    project_dir = root / "project"
    with pytest.MonkeyPatch.context() as monkeypatch:
        run_worker_in_process(monkeypatch)
        monkeypatch.setattr(
            "zebtrack.plugins.ultralytics_detector.UltralyticsDetectorPlugin",
            lambda model_path="", settings_obj=None: _AllSquaresPlugin(str(model_path or "")),
        )
        pm = ProjectManager(settings_obj=settings)
        pm.create_new_project(
            project_dir,
            "pre-recorded",
            aquarium_width_cm=TANK_CM[0],
            aquarium_height_cm=TANK_CM[1],
            video_files=[{"path": str(video)}],
        )
        stored = cast(dict, pm.find_video_entry(path=str(video)))["path"]
        multi = MultiAquariumZoneData(
            aquariums=[
                AquariumData(
                    id=0,
                    polygon=[(20, 50), (310, 50), (310, 430), (20, 430)],
                    roi_polygons=[[(20, 50), (160, 50), (160, 430), (20, 430)]],
                    roi_names=["Esquerda"],
                    roi_colors=[(255, 0, 0)],
                    group="CTRL",
                    subject_id="1",
                    day=1,
                ),
                AquariumData(
                    id=1,
                    polygon=[(330, 50), (620, 50), (620, 430), (330, 430)],
                    roi_polygons=[[(330, 50), (480, 50), (480, 430), (330, 430)]],
                    roi_names=["Esquerda"],
                    roi_colors=[(255, 0, 0)],
                    group="CBD",
                    subject_id="2",
                    day=1,
                ),
            ],
            video_width=WIDTH,
            video_height=HEIGHT,
            sequential_processing=False,
        )
        pm.save_multi_aquarium_zone_data(stored, multi)
        coordinator = build_processing_coordinator(pm, settings)
        coordinator.process_pending_project_videos([stored])
        wait_for_processing(coordinator)
        reports = coordinator._report_coordinator
        assert reports is not None
        reports.generate_unified_report([stored], replace_existing=True)
    return {"root": root, "pm": pm, "stored": stored}


def test_multi_aquarium_outputs(multi_aquarium_project: dict) -> None:
    root: Path = multi_aquarium_project["root"]
    pm: ProjectManager = multi_aquarium_project["pm"]
    entry = cast(dict, pm.find_video_entry(path=multi_aquarium_project["stored"]))
    snapshot = {
        "outputs": snapshot_outputs(root, exclude=("videos",)),
        "entry": snapshot_entry(entry, root),
    }
    assert_matches_golden("multi_aquarium_project", snapshot)


# ---------------------------------------------------------------------------
# Scenario 6: Barnes project (protocol metrics, tidy columns, Barnes sheets)
# ---------------------------------------------------------------------------

#: Hole ring of the synthetic table: centred so that ``toca`` (BARNES_TOCA, the
#: rectangle the scripted rat enters) sits on it at angle 0.
_RING_CENTER = (300.0, 240.0)
_RING_RADIUS = 146.0
_HOLE_HALF = 12
N_HOLES = 18

#: (video stem, group, subject, scenario, trial type)
BARNES_VIDEOS = (
    ("BARNES_A", "A", 1, "burrow_entry", "training"),
    ("BARNES_B", "B", 1, "escape", "training"),
    ("BARNES_C", "B", 2, "touch_only", "probe"),
)


def _barnes_zone() -> ZoneData:
    """The full 18-hole layout, in the order the arena assistant stores it (pixels)."""
    polygons: dict[str, list[tuple[int, int]]] = {}
    for offset in range(-(N_HOLES // 2) + 1, N_HOLES // 2 + 1):
        name = hole_roi_name(offset, N_HOLES)
        if name == "toca":
            polygons[name] = [(round(x), round(y)) for x, y in BARNES_TOCA]
            continue
        angle = 2.0 * np.pi * offset / N_HOLES
        cx = round(_RING_CENTER[0] + _RING_RADIUS * np.cos(angle))
        cy = round(_RING_CENTER[1] + _RING_RADIUS * np.sin(angle))
        polygons[name] = [
            (cx - _HOLE_HALF, cy - _HOLE_HALF),
            (cx + _HOLE_HALF, cy - _HOLE_HALF),
            (cx + _HOLE_HALF, cy + _HOLE_HALF),
            (cx - _HOLE_HALF, cy + _HOLE_HALF),
        ]
    centre = (round(_RING_CENTER[0]), round(_RING_CENTER[1]))
    wedge = [centre]
    for degrees in (-50, -25, 0, 25, 50):
        rad = np.deg2rad(degrees)
        wedge.append(
            (round(_RING_CENTER[0] + 220 * np.cos(rad)), round(_RING_CENTER[1] + 220 * np.sin(rad)))
        )
    polygons["quadrante_alvo"] = wedge
    names = list(expected_roi_names(N_HOLES))
    return ZoneData(
        polygon=[(round(x), round(y)) for x, y in BARNES_ARENA],
        roi_polygons=[polygons[name] for name in names],
        roi_names=names,
        roi_colors=[(255, 255, 0)] * len(names),
        metadata={},
    )


@pytest.fixture(scope="module")
def barnes_project(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("char_barnes")
    settings = load_pristine_settings()
    scratch = root / "scratch"
    project_dir = root / "project"
    videos: list[Path] = []
    runs = []
    for stem, _group, _subject, scenario, _trial_type in BARNES_VIDEOS:
        try:
            run = run_barnes_pipeline(scratch / stem, settings, scenario=scenario)
        except RuntimeError as exc:  # pragma: no cover
            _skip_without_codec(exc)
        video = root / "videos" / f"{stem}.mp4"
        video.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(run.output_dir.parent / "BARNES_01.mp4", video)
        videos.append(video)
        runs.append(run)

    pm = ProjectManager(settings_obj=settings)
    pm.create_new_project(
        project_dir,
        "pre-recorded",
        aquarium_width_cm=184.0,
        aquarium_height_cm=184.0,
        video_files=[
            {
                "path": str(video),
                "metadata": {
                    "group": group,
                    "day": 1,
                    "subject": subject,
                    "aquarium_width_cm": 184.0,
                    "aquarium_height_cm": 184.0,
                },
            }
            for video, (_stem, group, subject, _sc, _tt) in zip(videos, BARNES_VIDEOS, strict=True)
        ],
    )
    pm.project_data["behavioral_config"] = {
        "animal_model": "rodent",
        "protocol": "barnes",
        "protocol_params": {"barnes": {"n_holes": N_HOLES}},
    }
    # A project saved before the S8b calibration: its stored window keeps the
    # entry thresholds it was built with (0.5 / 0.35 / 0.5 s), and its outputs
    # must not move when the defaults do. Pinned, not taken from the defaults.
    pm.project_data["analysis_window"] = barnes_maze_preset_v2(
        k_frames=3, entry_min_cover=0.5, entry_max_visible_fraction=0.35, entry_hold_s=0.5
    ).model_dump(mode="json", by_alias=True)
    stored: list[str] = []
    for video, run, (stem, _g, _s, _sc, trial_type) in zip(
        videos, runs, BARNES_VIDEOS, strict=True
    ):
        entry = cast(dict, pm.find_video_entry(path=str(video)))
        path = str(entry["path"])
        stored.append(path)
        set_protocol_input(entry, ProtocolId.BARNES, "trial_type", trial_type)
        pm.save_zone_data(_barnes_zone(), path)
        results = Path(pm.resolve_results_directory(stem, video_path=path))
        results.mkdir(parents=True, exist_ok=True)
        trajectory = results / f"3_CoordMovimento_{stem}.parquet"
        shutil.copyfile(run.trajectory_path, trajectory)
        shutil.copyfile(run.objects_path, results / f"3c_Objetos_{stem}.parquet")
        pm.register_processing_outputs(
            path, results_dir=str(results), trajectory_path=str(trajectory)
        )
    pm.save_project()
    shutil.rmtree(scratch)

    reports = _report_coordinator(pm, settings)
    reports.generate_project_reports(stored)
    reports.generate_unified_report(stored, replace_existing=True)
    return {"root": root, "pm": pm, "stored": stored}


def test_barnes_project_outputs(barnes_project: dict) -> None:
    """S6 (Barnes metrics v2) changes this golden ON PURPOSE; nothing else may."""
    snapshot = snapshot_outputs(barnes_project["root"], exclude=("videos",))
    assert_matches_golden("barnes_project", snapshot)


# ---------------------------------------------------------------------------
# Scenario 7: the frozen 7.2.0 project
# ---------------------------------------------------------------------------


def test_legacy_7_2_0_project_opens_with_the_same_design(tmp_path: Path) -> None:
    project_dir = tmp_path / "Zebrafish_CBD_2026"
    shutil.copytree(LEGACY_FIXTURE, project_dir)
    pm = ProjectManager(settings_obj=load_pristine_settings())
    pm.load_project(project_dir)
    data = pm.project_data
    design = data["_wizard_metadata"]["detected_design"]
    folders = {
        f"{group}|{day}|{subject}": normalize_value(
            pm.resolve_results_directory(
                f"{group}_{subject}",
                metadata={"group": group, "day": day, "subject": subject},
            ),
            tmp_path,
        )
        for group, subjects in design["subjects_per_group"].items()
        for day in design["days"]
        for subject in subjects
    }
    snapshot = {
        "keys": sorted(data),
        "design": {
            key: normalize_value(data.get(key), tmp_path)
            for key in ("groups", "num_groups", "experiment_days", "subjects_per_group")
        },
        "custom_regex_patterns": data["_wizard_metadata"].get("custom_regex_patterns"),
        "session_duration_overrides": data.get("session_duration_overrides"),
        "folders": folders,
        "completed_sessions": sorted(list(s) for s in pm.get_completed_sessions()),
        "tree": sorted(p.relative_to(project_dir).as_posix() for p in project_dir.rglob("*")),
    }
    assert_matches_golden("legacy_project_7_2_0", snapshot)


# ---------------------------------------------------------------------------
# Scenario 8: the pure rules the Trial dimension extends
# ---------------------------------------------------------------------------

#: Metadata shapes found in the wild for a results folder (pre-recorded, live, legacy).
RESOLVER_CASES: tuple[dict[str, Any], ...] = (
    {"group": "CTRL", "day": 1, "subject": 1},
    {"group": "CTRL", "day": "1", "subject": "1"},
    {"group": "CTRL", "day": "Dia_1", "subject_id": "1"},
    {"group": "CTRL", "day": "Day01", "subject": "S01"},
    {"group": "GC", "day": "Dia1", "subject": "S01"},
    {"group": "Controle Ação", "day": "Dia 2", "subject": "Rato A"},
    {"group_display_name": "Grupo Um", "group": "G1", "day": 3, "subject": 12},
    {"group": "CTRL", "day": 1.0, "subject": 2.0},
    {"group": "CTRL"},
    {"day": 2},
    {"subject": 7},
    {"group": "CTRL", "day": 1, "subject": 1, "trial": 2},
)

#: The lab's real naming: group GC, animal 1..2, trials 1..3, day from the folder.
LAB_FILES = tuple(f"lab/VideosGC-Dia1/GC{a}-{t}.mp4" for a in (1, 2) for t in (1, 2, 3))


def test_design_rules_without_trials(tmp_path: Path) -> None:
    settings = load_pristine_settings()
    pm = ProjectManager(settings_obj=settings)
    pm.create_new_project(tmp_path / "project", "pre-recorded", video_files=[])
    resolved = [
        {
            "metadata": case,
            "folder": normalize_value(
                pm.resolve_results_directory("EXP", metadata=dict(case)), tmp_path
            ),
        }
        for case in RESOLVER_CASES
    ]
    no_project = ProjectManager(settings_obj=settings)
    no_project_folder = normalize_value(
        no_project.resolve_results_directory(
            "GC1-1", video_path=str(tmp_path / "in" / "GC1-1.mp4")
        ),
        tmp_path,
    )

    combined = {
        name: MultiAquariumData.build_combined_regex_pattern(**patterns)
        for name, patterns in {
            "atomic": {
                "group_pattern": r"G(\d+)",
                "day_pattern": r"D(\d+)",
                "subject_pattern": r"S(\d+)",
            },
            "full_context": {
                "group_pattern": r"(G\d+)_D\d+_C\d+",
                "day_pattern": r"G\d+_D(\d+)_C\d+",
                "subject_pattern": r"G\d+_D\d+_(C\d+)",
            },
            "lab": {
                "group_pattern": "GC",
                "day_pattern": r"Dia(\d+)",
                "subject_pattern": r"GC(\d+)-",
            },
            "subject_only": {"subject_pattern": r"S(\d+)"},
            "none": {},
        }.items()
    }

    service = ProjectWorkflowService(
        project_manager=MagicMock(name="project_manager"),
        model_service=MagicMock(name="model_service"),
        state_manager=MagicMock(name="state_manager"),
    )
    enriched = service._enrich_videos_with_design_metadata(
        [{"path": path} for path in LAB_FILES],
        {"groups": ["GC"], "days": ["Dia1"], "subjects_per_group": {"GC": ["1", "2"]}},
        custom_patterns={
            "group_pattern": "GC",
            "day_pattern": r"Dia(\d+)",
            "subject_pattern": r"GC(\d+)-",
        },
    )

    sessions_root = tmp_path / "sessions"
    for rel in (
        "Grupo_CTRL/Dia_01/Sujeito_01/live_20261214_101010/3_CoordMovimento_a.parquet",
        "Grupo_CTRL/Dia_01/Sujeito_02/live_20261214_101011/1_ProcessingArea_b.parquet",
        "Grupo_CBD/Dia_02/Sujeito_03/live_20261214_101012/3_CoordMovimento_c.parquet",
        "day1_CTRL_4_20261214_101013/3_CoordMovimento_d.parquet",
        # A text subject is completed like a numeric one (INVENTORY.md B8, fixed).
        "Grupo_CTRL/Dia_01/Sujeito_S05/live_20261214_101014/3_CoordMovimento_e.parquet",
    ):
        target = sessions_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"")

    snapshot = {
        "results_directory": resolved,
        "results_directory_no_project": no_project_folder,
        "combined_regex": combined,
        "lab_enrichment": [snapshot_entry(v, None) for v in enriched],
        "duration_override_keys": [
            duration_override_key(day, "GC", subject)
            for day, subject in ((1, "1"), ("1", 1), ("Dia_1", "S01"), ("Dia_01", "*"))
        ],
        "completed_sessions": sorted(
            list(s) for s in MetadataManager.get_completed_sessions(sessions_root)
        ),
    }
    assert_matches_golden("design_rules", snapshot)


# ---------------------------------------------------------------------------
# The comparison itself must bite
# ---------------------------------------------------------------------------


def test_the_comparison_reports_renamed_folders_and_changed_values() -> None:
    expected = {
        "tree": ["Grupo_A/", "Grupo_A/Dia_01/", "Grupo_A/Dia_01/Sujeito_01/"],
        "files": {"x.parquet": {"columns": ["group_id", "day"], "values": {"v": [1.0]}}},
    }
    renamed = json.loads(json.dumps(expected))
    renamed["tree"][2] = "Grupo_A/Dia_01/Sujeito_01/Tentativa_1/"
    renamed["files"]["x.parquet"]["columns"].append("trial")
    renamed["files"]["x.parquet"]["values"]["v"] = [1.01]

    problems = diff_snapshots(expected, renamed)

    assert any("$.tree[2]" in p and "Tentativa_1" in p for p in problems), problems
    assert any("columns" in p and "length 3 != expected 2" in p for p in problems), problems
    assert any("$.files.x.parquet.values.v[0]" in p for p in problems), problems
    # Within tolerance: the last bits of a float are not a contract.
    within = json.loads(json.dumps(expected))
    within["files"]["x.parquet"]["values"]["v"] = [1.0 + 1e-9]
    assert diff_snapshots(expected, within) == []


def test_a_changed_workbook_cell_is_reported_by_its_column_header() -> None:
    sheet = {
        "header": ["Subject", "Latency (s)"],
        "rows": 2,
        "values": [["Subject", "Latency (s)"], [1, 240]],
    }
    changed = json.loads(json.dumps(sheet))
    changed["values"][1][1] = 180
    reordered = json.loads(json.dumps(sheet))
    reordered["header"] = ["Latency (s)", "Subject"]

    assert diff_snapshots(sheet, changed) == ["$.values[1][1] 'Latency (s)': expected 240, got 180"]
    # A changed header is reported as such, never as a pile of shifted cells.
    assert any(p.startswith("$.header[0]") for p in diff_snapshots(sheet, reordered))
    assert diff_snapshots(sheet, json.loads(json.dumps(sheet))) == []


def test_normalisation_masks_the_root_and_wall_clock_stamps(tmp_path: Path) -> None:
    raw = {
        "path": str(tmp_path / "project" / "Grupo_A" / "live_20261214_101530" / "x.mp4"),
        "run": "unified_summary_20261214_101530_123456.xlsx",
        "when": "2026-12-14T10:15:30.123",
        "value": 0.1 + 0.2,
        "flag": True,
        "missing": float("nan"),
    }
    assert normalize_value(raw, tmp_path) == {
        "path": "<ROOT>/project/Grupo_A/live_<TS>/x.mp4",
        "run": "unified_summary_<TS>.xlsx",
        "when": "<DATETIME>",
        "value": 0.3,
        "flag": True,
        "missing": "NaN",
    }


def test_volatile_entry_fields_are_masked_but_kept() -> None:
    entry = {"path": "a.mp4", "timestamp": "anything", "metadata": {"processed_at": 3}}
    assert snapshot_entry(entry, None) == {
        "path": "a.mp4",
        "timestamp": "<volatile>",
        "metadata": {"processed_at": "<volatile>"},
    }


def test_video_hash_is_checked_against_the_file_then_masked(tmp_path: Path) -> None:
    """The encoded video differs per platform, so only "hash of its own file" is pinned."""
    video = tmp_path / "v.mp4"
    video.write_bytes(b"not really a video")
    right = hashlib.sha256(b"not really a video").hexdigest()
    entry = {"path": str(video), "sha256": right}
    assert snapshot_entry(entry, tmp_path)["sha256"] == VIDEO_HASH_MARK
    wrong = {"path": str(video), "sha256": "0" * 64}
    assert snapshot_entry(wrong, tmp_path)["sha256"] == "0" * 64
    missing = {"path": str(tmp_path / "gone.mp4"), "sha256": right}
    assert snapshot_entry(missing, tmp_path)["sha256"] == right
    no_path = {"sha256": right}
    assert snapshot_entry(no_path, tmp_path)["sha256"] == right


def test_snapshots_keep_column_order(tmp_path: Path) -> None:
    pd.DataFrame({"b": [1], "a": [2]}).to_parquet(tmp_path / "s_summary.parquet")
    snap = snapshot_outputs(tmp_path)
    assert snap["files"]["s_summary.parquet"]["columns"] == ["b", "a"]
    assert snap["tree"] == ["s_summary.parquet"]
