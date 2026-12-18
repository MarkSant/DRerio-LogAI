"""One trial, one answer: the summary computes in the individual report's space (§7.6).

The defect (TASK-089 S8b, ``docs/tasks/v8.1/barnes/VALIDATION.md`` §7.6)
-------------------------------------------------------------------------
The summary that feeds the unified and partial reports rectified the arena with
``Calibration``'s four-corner homography whenever a tank size resolved. The
individual report (``4_Relatorio_*``) never did: it works in the arena's local raw
pixels. ``Calibration`` takes its four corners from ``cv2.minAreaRect``, so for a
round Barnes table cut by the frame the "corners" are a rotated rectangle around
it. After the rotation the rat's box is re-boxed and grows, so it covered a hole
the individual report saw it merely pass. On the lab's 45 videos the unified
report's first hole differed in 3 and one encounter was 161 s apart.

This test drives the real chain on a synthetic table built the same way: a round
table seen in perspective (an ellipse), rolled 30 deg and clipped by the top and
the bottom of the frame. The rat stops beside ``buraco_+01`` (19.6 % of the hole
covered in raw pixels, 39 % after the warp) and then enters ``toca``.
"""

from __future__ import annotations

import math
import shutil
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import cv2
import numpy as np
import pandas as pd
import pytest
import shapely

from tests.helpers.prerecorded_pipeline import (
    FPS,
    HEIGHT,
    WIDTH,
    load_pristine_settings,
    write_golden_video,
)
from zebtrack.analysis.analysis_service import AnalysisService
from zebtrack.analysis.protocols.barnes.contract import expected_roi_names, hole_roi_name
from zebtrack.analysis.summary_space import (
    SUMMARY_SPACE_ARENA_LOCAL,
    SUMMARY_SPACE_KEY,
    arena_is_quadrilateral,
)
from zebtrack.coordinators import report_generation_coordinator as rgc
from zebtrack.coordinators.report_generation_coordinator import ReportGenerationCoordinator
from zebtrack.core.detection import ZoneData
from zebtrack.core.detection.calibration import Calibration
from zebtrack.core.project.project_manager import ProjectManager
from zebtrack.core.state_manager import StateManager

pytestmark = pytest.mark.integration

TANK_CM = 184.0
N_HOLES = 18
CENTER = (WIDTH / 2.0, HEIGHT / 2.0)
RING_RADIUS = 180.0
HOLE_HALF = 12
BOX_W, BOX_H = 40, 24
#: How far inside ``buraco_+01`` the rat stops, along the ring's radius (px).
STOP_INSIDE = 26.0
STEM = "BARNES_ROUND"

#: Protocol metrics the summary and the individual report must agree on.
COMPARED = (
    "first_hole_score",
    "encounter_latency_s",
    "primary_errors",
    "total_errors",
    "attempts_to_target",
    "first_error_latency_s",
    "trial_path_length_cm",
)


def _table() -> list[tuple[int, int]]:
    """The round table seen in perspective, rolled 30 deg, cut by the frame (64 points)."""
    a, b, roll = 300.0, 225.0, math.radians(30.0)
    points = []
    for i in range(64):
        u = 2.0 * math.pi * i / 64
        x, y = a * math.cos(u), b * math.sin(u)
        px = CENTER[0] + x * math.cos(roll) - y * math.sin(roll)
        py = CENTER[1] + x * math.sin(roll) + y * math.cos(roll)
        points.append((round(px), round(min(max(py, 0.0), HEIGHT - 1.0))))
    return points


def _hole_center(offset: int) -> tuple[float, float]:
    angle = 2.0 * math.pi * offset / N_HOLES
    return CENTER[0] + RING_RADIUS * math.cos(angle), CENTER[1] + RING_RADIUS * math.sin(angle)


def _square(cx: float, cy: float) -> list[tuple[int, int]]:
    x, y = round(cx), round(cy)
    return [
        (x - HOLE_HALF, y - HOLE_HALF),
        (x + HOLE_HALF, y - HOLE_HALF),
        (x + HOLE_HALF, y + HOLE_HALF),
        (x - HOLE_HALF, y + HOLE_HALF),
    ]


def _zone() -> ZoneData:
    polygons: dict[str, list[tuple[int, int]]] = {}
    for offset in range(-(N_HOLES // 2) + 1, N_HOLES // 2 + 1):
        polygons[hole_roi_name(offset, N_HOLES)] = _square(*_hole_center(offset))
    wedge = [(round(CENTER[0]), round(CENTER[1]))]
    for degrees in (-50, -25, 0, 25, 50):
        rad = math.radians(degrees)
        wedge.append(
            (round(CENTER[0] + 200 * math.cos(rad)), round(CENTER[1] + 200 * math.sin(rad)))
        )
    polygons["quadrante_alvo"] = wedge
    names = list(expected_roi_names(N_HOLES))
    return ZoneData(
        polygon=_table(),
        roi_polygons=[polygons[name] for name in names],
        roi_names=names,
        roi_colors=[(255, 255, 0)] * len(names),
        metadata={},
    )


def _stop() -> tuple[float, float]:
    """Where the rat waits beside ``buraco_+01``: inside it along the ring's radius."""
    hx, hy = _hole_center(1)
    ux, uy = (hx - CENTER[0]) / RING_RADIUS, (hy - CENTER[1]) / RING_RADIUS
    return hx - STOP_INSIDE * ux, hy - STOP_INSIDE * uy


def _polar(radius: float, degrees: float) -> tuple[float, float]:
    rad = math.radians(degrees)
    return CENTER[0] + radius * math.cos(rad), CENTER[1] + radius * math.sin(rad)


def _path() -> list[tuple[float, float]]:
    """Centre -> beside buraco_+01 (3 s) -> around inside the ring -> toca (5 s)."""
    legs: list[tuple[tuple[float, float], int]] = [
        (CENTER, 10),
        (_stop(), 20),
        (_stop(), 30),
        (_polar(110.0, 20.0), 15),
        (_polar(110.0, 0.0), 15),
        (_hole_center(0), 15),
        (_hole_center(0), 50),
    ]
    points: list[tuple[float, float]] = []
    current = CENTER
    for target, frames in legs:
        for step in range(1, frames + 1):
            f = step / frames
            points.append(
                (
                    current[0] + (target[0] - current[0]) * f,
                    current[1] + (target[1] - current[1]) * f,
                )
            )
        current = target
    return points


def _trajectory() -> pd.DataFrame:
    centers = _path()
    frames = np.arange(len(centers))
    xs = np.array([c[0] for c in centers])
    ys = np.array([c[1] for c in centers])
    return pd.DataFrame(
        {
            "timestamp": frames / float(FPS),
            "frame": frames,
            "track_id": 1,
            "x1": xs - BOX_W / 2,
            "y1": ys - BOX_H / 2,
            "x2": xs + BOX_W / 2,
            "y2": ys + BOX_H / 2,
            "confidence": 0.9,
        }
    )


def _cover(box: tuple[float, float, float, float], hole: list[Any]) -> float:
    polygon = shapely.Polygon(hole)
    return float(shapely.area(shapely.intersection(shapely.box(*box), polygon)) / polygon.area)


@pytest.fixture
def barnes_round_project(tmp_path: Path) -> dict[str, Any]:
    settings = load_pristine_settings()
    video = tmp_path / "videos" / f"{STEM}.mp4"
    video.parent.mkdir(parents=True)
    try:
        write_golden_video(video)
    except RuntimeError as exc:  # pragma: no cover - codec-less runner
        pytest.skip(f"cannot write the fixture video: {exc}")

    pm = ProjectManager(settings_obj=settings)
    pm.create_new_project(
        tmp_path / "project",
        "pre-recorded",
        aquarium_width_cm=TANK_CM,
        aquarium_height_cm=TANK_CM,
        video_files=[{"path": str(video), "metadata": {"group": "A", "day": 1, "subject": 1}}],
    )
    pm.project_data["behavioral_config"] = {
        "animal_model": "rodent",
        "protocol": "barnes",
        "protocol_params": {"barnes": {"n_holes": N_HOLES}},
    }
    entry = cast(dict, pm.find_video_entry(path=str(video)))
    path = str(entry["path"])
    pm.save_zone_data(_zone(), path)
    results = Path(pm.resolve_results_directory(STEM, video_path=path))
    results.mkdir(parents=True, exist_ok=True)
    trajectory = results / f"3_CoordMovimento_{STEM}.parquet"
    _trajectory().to_parquet(trajectory)
    pm.register_processing_outputs(path, results_dir=str(results), trajectory_path=str(trajectory))
    pm.save_project()

    reports = ReportGenerationCoordinator(
        state_manager=StateManager(),
        project_manager=pm,
        settings_obj=settings,
        settings_baseline=settings,
        analysis_service=AnalysisService(settings_obj=settings),
    )
    return {"pm": pm, "path": path, "reports": reports, "results": results}


def _individual_metrics(reports: ReportGenerationCoordinator, path: str) -> dict[str, Any]:
    """What the individual report computes, captured before it writes the .docx/.xlsx."""
    captured: list[Any] = []

    def _capture(analysis_result: Any, results_dir: Any, exp_id: str) -> dict[str, str]:
        captured.append(analysis_result)
        base = Path(results_dir) / f"4_Relatorio_{exp_id}"
        return {"docx": f"{base}.docx", "xlsx": f"{base}.xlsx"}

    with patch.object(reports, "_export_individual_outputs", side_effect=_capture):
        reports._generate_single_video_reports(path)
    assert len(captured) == 1
    return dict(captured[0].report["protocol_metrics"])


def _summary_metrics(pm: ProjectManager, path: str) -> dict[str, Any]:
    entry = cast(dict, pm.find_video_entry(path=path))
    row = pd.read_parquet(entry["parquet_files"]["summary"]).iloc[0]
    return {key: row[f"barnes_{key}"] for key in COMPARED}


def _unified_metrics(pm: ProjectManager) -> dict[str, Any]:
    root = Path(cast(Path, pm.project_path)) / "unified_reports" / "total"
    row = pd.read_parquet(sorted(root.glob("unified_summary_*.parquet"))[-1]).iloc[0]
    return {key: row[f"barnes_{key}"] for key in COMPARED}


def _same(a: Any, b: Any) -> bool:
    if a is None or (isinstance(a, float) and math.isnan(a)):
        return b is None or (isinstance(b, float) and math.isnan(b))
    return bool(np.isclose(float(a), float(b), rtol=0, atol=1e-9))


def test_the_synthetic_table_is_the_lab_case() -> None:
    """The scene reproduces the mechanism: not a quadrilateral, a ROTATED minAreaRect,
    and a stop the warp turns into a visit that raw pixels do not see."""
    table = _table()
    assert any(y in (0, HEIGHT - 1) for _x, y in table), "the frame must cut the table"
    assert not arena_is_quadrilateral(table)
    angle = cv2.minAreaRect(np.array(table, dtype=np.float32))[2] % 90.0
    assert min(angle, 90.0 - angle) > 20.0, "the four 'corners' must be a rotated rectangle"

    calibration = Calibration(np.array(table), TANK_CM, TANK_CM)
    hole = _square(*_hole_center(1))
    sx, sy = _stop()
    box = (sx - BOX_W / 2, sy - BOX_H / 2, sx + BOX_W / 2, sy + BOX_H / 2)
    raw = _cover(box, hole)
    warped = _cover(
        calibration.transform_bbox(*box), calibration.transform_points([list(p) for p in hole])
    )
    assert raw < 0.3 <= warped  # BarnesParams.visit_min_cover = 0.3


def test_the_summary_and_the_individual_report_give_one_answer(
    barnes_round_project: dict[str, Any],
) -> None:
    pm, path, reports = (
        barnes_round_project["pm"],
        barnes_round_project["path"],
        barnes_round_project["reports"],
    )
    individual = _individual_metrics(reports, path)
    assert individual["status"] == "ok"
    # The rat only passed beside buraco_+01: its first hole is the target, which
    # scores 1 on the lab's scale (``contract.error_score``).
    assert individual["first_hole_score"] == 1
    assert individual["primary_errors"] == 0

    reports.generate_parquet_summaries([cast(dict, pm.find_video_entry(path=path))])
    summary = _summary_metrics(pm, path)

    assert {k: v for k, v in summary.items() if not _same(v, individual[k])} == {}
    entry = cast(dict, pm.find_video_entry(path=path))
    assert entry[SUMMARY_SPACE_KEY] == SUMMARY_SPACE_ARENA_LOCAL


def test_the_old_homography_summary_saw_a_visit_the_individual_report_did_not(
    barnes_round_project: dict[str, Any],
) -> None:
    """The scene is sensitive: under the old geometry the two reports disagree."""
    pm, path, reports = (
        barnes_round_project["pm"],
        barnes_round_project["path"],
        barnes_round_project["reports"],
    )
    individual = _individual_metrics(reports, path)
    with patch.object(rgc, "summary_in_arena_local_space", return_value=False):
        reports.generate_parquet_summaries([cast(dict, pm.find_video_entry(path=path))])
    legacy = _summary_metrics(pm, path)

    # buraco_+01 became the first hole: one error, scored 2 instead of the target's 1.
    assert (legacy["primary_errors"], individual["primary_errors"]) == (1, 0)
    assert (legacy["first_hole_score"], individual["first_hole_score"]) == (2, 1)


def test_the_unified_report_regenerates_a_summary_written_before_the_rule(
    barnes_round_project: dict[str, Any],
) -> None:
    """A summary on disk from before the fix carries no mark: regenerating the unified
    report must notice it, not reuse its homography numbers."""
    pm, path, reports = (
        barnes_round_project["pm"],
        barnes_round_project["path"],
        barnes_round_project["reports"],
    )
    individual = _individual_metrics(reports, path)
    with patch.object(rgc, "summary_in_arena_local_space", return_value=False):
        reports.generate_parquet_summaries([cast(dict, pm.find_video_entry(path=path))])
    entry = cast(dict, pm.find_video_entry(path=path))
    assert SUMMARY_SPACE_KEY not in entry  # what a pre-fix summary looks like

    reports.generate_unified_report([path], replace_existing=True)

    unified = _unified_metrics(pm)
    assert {k: v for k, v in unified.items() if not _same(v, individual[k])} == {}
    assert cast(dict, pm.find_video_entry(path=path))[SUMMARY_SPACE_KEY] == "arena_local"


def test_a_marked_summary_is_reused_by_the_unified_report(
    barnes_round_project: dict[str, Any],
) -> None:
    """Once in the rule's space, the summary on disk is read as it is: no regeneration."""
    pm, path, reports = (
        barnes_round_project["pm"],
        barnes_round_project["path"],
        barnes_round_project["reports"],
    )
    reports.generate_parquet_summaries([cast(dict, pm.find_video_entry(path=path))])
    summary = Path(cast(dict, pm.find_video_entry(path=path))["parquet_files"]["summary"])
    kept = summary.with_suffix(".kept")
    shutil.copyfile(summary, kept)

    with patch.object(reports, "generate_parquet_summaries") as regenerate:
        reports.generate_unified_report([path], replace_existing=True)

    regenerate.assert_not_called()
    assert summary.read_bytes() == kept.read_bytes()
