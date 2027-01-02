"""A summary measured under another analysis window is never reused (ADR-011).

The defect
----------
The unified report ("Unified Report (All)") reads every per-video
``*_summary.parquet`` already on disk and regenerates only a summary that is
missing, in pixels now calibrated, or in another space. Nothing compared the
window a summary was computed with against the project's window. After a
researcher saved a new window (the Barnes preset re-applied with the thresholds
of PR #757, say), the status bar said "Analysis window saved." and the unified
report went on aggregating metrics restricted by the OLD window.

These tests drive the real chain: a project on disk, the real
``ReportGenerationCoordinator``, and the window stored exactly as
``AnalysisWindowPanel.save`` stores it (``store_window_spec``: the spec's JSON
form under ``project_data["analysis_window"]``).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from tests.helpers.prerecorded_pipeline import (
    ARENA_POLYGON,
    FPS,
    ROI_LEFT,
    ROI_NAMES,
    ROI_RIGHT,
    load_pristine_settings,
    write_golden_video,
)
from zebtrack.analysis.analysis_service import AnalysisService
from zebtrack.analysis.summary_window import SUMMARY_WINDOW_KEY
from zebtrack.coordinators.report_generation_coordinator import ReportGenerationCoordinator
from zebtrack.core.conditions import TimeReached, WindowSpec, spec_hash
from zebtrack.core.detection import ZoneData
from zebtrack.core.project.project_manager import ProjectManager
from zebtrack.core.state_manager import StateManager
from zebtrack.ui.builders.analysis_widgets import AnalysisWidgetsBuilder
from zebtrack.ui.event_bus_v2 import UIEvents

pytestmark = pytest.mark.integration

STEM = "WINDOW_STALE"
TANK_CM = 30.0
#: The recording lasts 12 s; both windows stop well inside it.
OLD_STOP_S = 3.0
NEW_STOP_S = 6.0


def _window(stop_s: float) -> WindowSpec:
    return WindowSpec(stop=TimeReached(clock="video", at_s=stop_s))


def _store(pm: ProjectManager, spec: WindowSpec | None) -> None:
    """What ``AnalysisWindowPanel.save`` does to the project (``store_window_spec``)."""
    pm.project_data["analysis_window"] = (
        None if spec is None else spec.model_dump(mode="json", by_alias=True)
    )
    pm.save_project()


def _trajectory() -> pd.DataFrame:
    """One animal crossing the arena at a constant speed for 12 s."""
    frames = np.arange(12 * FPS)
    xs = 80.0 + 4.0 * frames
    ys = np.full(frames.shape, 240.0)
    return pd.DataFrame(
        {
            "timestamp": frames / float(FPS),
            "frame": frames,
            "track_id": 1,
            "x1": xs - 10.0,
            "y1": ys - 10.0,
            "x2": xs + 10.0,
            "y2": ys + 10.0,
            "confidence": 0.9,
        }
    )


@pytest.fixture
def windowed_project(tmp_path: Path) -> dict[str, Any]:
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
    entry = cast(dict, pm.find_video_entry(path=str(video)))
    path = str(entry["path"])
    pm.save_zone_data(
        ZoneData(
            polygon=[(int(x), int(y)) for x, y in ARENA_POLYGON],
            roi_polygons=[
                [(int(x), int(y)) for x, y in ROI_LEFT],
                [(int(x), int(y)) for x, y in ROI_RIGHT],
            ],
            roi_names=list(ROI_NAMES),
            roi_colors=[(255, 0, 0), (0, 0, 255)],
            metadata={},
        ),
        path,
    )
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
    return {"pm": pm, "path": path, "reports": reports}


def _entry(pm: ProjectManager, path: str) -> dict[str, Any]:
    return cast(dict, pm.find_video_entry(path=path))


def _summary_row(pm: ProjectManager, path: str) -> pd.Series:
    return pd.read_parquet(_entry(pm, path)["parquet_files"]["summary"]).iloc[0]


def _unified_row(pm: ProjectManager) -> pd.Series:
    root = Path(cast(Path, pm.project_path)) / "unified_reports" / "total"
    return pd.read_parquet(sorted(root.glob("unified_summary_*.parquet"))[-1]).iloc[0]


def _summarize(reports: ReportGenerationCoordinator, pm: ProjectManager, path: str) -> None:
    reports.generate_parquet_summaries([_entry(pm, path)])


def test_the_unified_report_regenerates_a_summary_of_the_previous_window(
    windowed_project: dict[str, Any],
) -> None:
    """The reported defect: save a new window, then generate the unified report."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _store(pm, _window(OLD_STOP_S))
    _summarize(reports, pm, path)
    assert _summary_row(pm, path)["window_stop_s"] == pytest.approx(OLD_STOP_S, abs=0.2)

    _store(pm, _window(NEW_STOP_S))
    reports.generate_unified_report([path], replace_existing=True)

    unified = _unified_row(pm)
    assert unified["window_stop_s"] == pytest.approx(NEW_STOP_S, abs=0.2)
    assert _summary_row(pm, path)["window_stop_s"] == pytest.approx(NEW_STOP_S, abs=0.2)
    assert _entry(pm, path)[SUMMARY_WINDOW_KEY] == spec_hash(_window(NEW_STOP_S))


def test_the_mark_survives_reopening_the_project(windowed_project: dict[str, Any]) -> None:
    """The window is often changed in a later session: the mark is read from disk."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _store(pm, _window(OLD_STOP_S))
    _summarize(reports, pm, path)

    settings = load_pristine_settings()
    reopened = ProjectManager(settings_obj=settings)
    reopened.load_project(cast(Path, pm.project_path))
    assert _entry(reopened, path)[SUMMARY_WINDOW_KEY] == spec_hash(_window(OLD_STOP_S))

    _store(reopened, _window(NEW_STOP_S))
    ReportGenerationCoordinator(
        state_manager=StateManager(),
        project_manager=reopened,
        settings_obj=settings,
        settings_baseline=settings,
        analysis_service=AnalysisService(settings_obj=settings),
    ).generate_unified_report([path], replace_existing=True)

    assert _unified_row(reopened)["window_stop_s"] == pytest.approx(NEW_STOP_S, abs=0.2)


def test_a_summary_of_a_removed_window_is_regenerated(windowed_project: dict[str, Any]) -> None:
    """Removing the window is a change too: the report must measure the whole recording."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _store(pm, _window(OLD_STOP_S))
    _summarize(reports, pm, path)

    _store(pm, None)
    reports.generate_unified_report([path], replace_existing=True)

    assert pd.isna(_unified_row(pm)["window_stop_s"])
    assert SUMMARY_WINDOW_KEY not in _entry(pm, path)


def test_a_summary_of_the_current_window_is_reused(windowed_project: dict[str, Any]) -> None:
    """Same window, same summary: the unified report reads the file on disk as it is."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _store(pm, _window(OLD_STOP_S))
    _summarize(reports, pm, path)
    summary = Path(_entry(pm, path)["parquet_files"]["summary"])
    kept = summary.with_suffix(".kept")
    shutil.copyfile(summary, kept)

    with patch.object(reports, "generate_parquet_summaries") as regenerate:
        reports.generate_unified_report([path], replace_existing=True)

    regenerate.assert_not_called()
    assert summary.read_bytes() == kept.read_bytes()


def test_a_project_without_a_window_is_unchanged(windowed_project: dict[str, Any]) -> None:
    """No window, ever: no mark on the entry and the summary on disk is reused."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    assert SUMMARY_WINDOW_KEY not in _entry(pm, path)

    with patch.object(reports, "generate_parquet_summaries") as regenerate:
        reports.generate_unified_report([path], replace_existing=True)

    regenerate.assert_not_called()


@pytest.mark.parametrize("window", [None, _window(OLD_STOP_S)])
def test_a_declined_barnes_ceiling_still_regenerates_the_summaries(
    windowed_project: dict[str, Any], window: WindowSpec | None
) -> None:
    """The ceiling changed and the window did not: its hash cannot tell, the mark does.

    Saved through the Advanced Settings builder on the real project, then reopened from
    disk; the unified report recomputes the summary once and the real mark comes back.
    """
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    pm.project_data["behavioral_config"] = {"animal_model": "rodent", "protocol": "barnes"}
    _store(pm, window)
    _summarize(reports, pm, path)
    settings = load_pristine_settings()
    gui = MagicMock()
    gui._extract_setting.side_effect = lambda _obj, _path, default: default
    gui.controller.project_manager = pm
    builder = AnalysisWidgetsBuilder(gui, MagicMock(), settings_obj=settings)

    builder._update_current_project_settings(settings.model_copy(deep=True), 180.0)

    stored = json.loads(
        next(Path(cast(Path, pm.project_path)).glob("project_config.json")).read_text("utf-8")
    )
    assert stored["behavioral_config"]["protocol_params"] == {"barnes": {"max_trial_s": 180.0}}
    assert SUMMARY_WINDOW_KEY in stored["batches"][0]["videos"][0]
    with patch.object(
        reports, "generate_parquet_summaries", wraps=reports.generate_parquet_summaries
    ) as regenerate:
        reports.generate_unified_report([path], replace_existing=True)
        reports.generate_unified_report([path], replace_existing=True)

    regenerate.assert_called_once()
    expected = None if window is None else spec_hash(window)
    assert _entry(pm, path).get(SUMMARY_WINDOW_KEY) == expected


def test_a_new_roi_rule_reaches_the_unified_report(windowed_project: dict[str, Any]) -> None:
    """A metric setting changed in Advanced Settings: the old summary is not reused."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    old = _summary_row(pm, path)
    settings = load_pristine_settings()
    gui = MagicMock()
    gui._extract_setting.side_effect = lambda _obj, _path, default: default
    gui.controller.project_manager = pm
    edited = settings.model_copy(deep=True)
    edited.roi_inclusion_rule = "centroid_in"

    AnalysisWidgetsBuilder(
        gui, MagicMock(), settings_obj=settings
    )._update_current_project_settings(edited)
    reports.generate_unified_report([path], replace_existing=True)

    new = _unified_row(pm)
    changed = [c for c in old.index if c in new.index and ROI_NAMES[0] in c and old[c] != new[c]]
    assert changed, "no ROI metric followed the new rule"
    assert SUMMARY_WINDOW_KEY not in _entry(pm, path)


def _individual_row(pm: ProjectManager) -> pd.Series:
    root = Path(cast(Path, pm.project_path))
    return pd.read_excel(next(root.rglob(f"4_Relatorio_{STEM}.xlsx")), sheet_name=0).iloc[0]


def test_the_projects_rule_reaches_its_individual_report(windowed_project: dict[str, Any]) -> None:
    """The report service reads the session, which no longer takes a project's rule."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    reports.generate_project_reports([path])
    old = _individual_row(pm)
    session = reports.settings.model_dump()

    pm.project_data["roi_settings"] = {"roi_inclusion_rule": "centroid_in"}
    reports.generate_project_reports([path])

    new = _individual_row(pm)
    changed = [c for c in old.index if ROI_NAMES[0] in c and old[c] != new[c]]
    assert changed, "the individual report still measures with the session's rule"
    assert reports.settings.model_dump() == session


def _warnings(publish: MagicMock) -> dict[str, str]:
    """Title -> text of every warning the user is shown."""
    shown = [c.args[1] for c in publish.call_args_list if c.args[0] is UIEvents.UI_SHOW_WARNING]
    return {warning.title: warning.message for warning in shown}


_OLD_VALUES = "Summaries with old values"


def test_a_summary_that_could_not_be_recomputed_is_named_to_the_user(
    windowed_project: dict[str, Any],
) -> None:
    """The old values stay in the report: the log alone told nobody."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _store(pm, _window(OLD_STOP_S))
    _summarize(reports, pm, path)
    _store(pm, _window(NEW_STOP_S))

    with (
        patch.object(reports, "generate_parquet_summaries"),
        patch.object(reports, "_publish_event") as publish,
    ):
        reports.generate_unified_report([path], replace_existing=True)

    assert _unified_row(pm)["window_stop_s"] == pytest.approx(OLD_STOP_S, abs=0.2)
    assert path in _warnings(publish)[_OLD_VALUES]

    with patch.object(reports, "_publish_event") as publish:
        reports.generate_unified_report([path], replace_existing=True)

    assert _OLD_VALUES not in _warnings(publish)


def test_an_outdated_summary_that_is_not_in_the_report_is_not_called_old(
    windowed_project: dict[str, Any],
) -> None:
    """Unreadable and not recomputed: it is missing, and only that is said."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _store(pm, _window(OLD_STOP_S))
    _summarize(reports, pm, path)
    current = Path(path).with_name("CURRENT.mp4")
    summary = Path(_entry(pm, path)["parquet_files"]["summary"])
    copied = summary.with_name("CURRENT_summary.parquet")
    shutil.copyfile(summary, copied)
    pm.project_data["batches"][0]["videos"].append(
        {
            "path": str(current),
            "experiment_id": "CURRENT",
            "metadata": {"group": "A", "day": 1, "subject": 2},
            "parquet_files": {"summary": str(copied)},
            SUMMARY_WINDOW_KEY: spec_hash(_window(NEW_STOP_S)),
        }
    )
    _store(pm, _window(NEW_STOP_S))
    summary.write_bytes(b"cut")

    with (
        patch.object(reports, "generate_parquet_summaries"),
        patch.object(reports, "_publish_event") as publish,
    ):
        reports.generate_unified_report([path, str(current)], replace_existing=True)

    shown = _warnings(publish)
    assert path in shown["Videos left out of the report"]
    assert _OLD_VALUES not in shown
