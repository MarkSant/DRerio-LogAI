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

import copy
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
from zebtrack.analysis.summary_zones import SUMMARY_ZONES_KEY
from zebtrack.coordinators.report_generation_coordinator import ReportGenerationCoordinator
from zebtrack.core.conditions import TimeReached, WindowSpec, spec_hash
from zebtrack.core.detection import AquariumData, MultiAquariumZoneData, ZoneData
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


# --- Zones redrawn after the summary -----------------------------------------
#
# The same defect with another input: the arena or the ROIs of a video were redrawn,
# and the unified report went on reading the summary measured on the old drawing.


def _widen(polygon: list[Any]) -> list[tuple[int, int]]:
    """The same arena, twice as wide: every horizontal distance in cm halves."""
    left = min(x for x, _y in polygon)
    return [(int(left + 2 * (x - left)), int(y)) for x, y in polygon]


def _reopen(pm: ProjectManager) -> tuple[ProjectManager, ReportGenerationCoordinator]:
    settings = load_pristine_settings()
    reopened = ProjectManager(settings_obj=settings)
    reopened.load_project(cast(Path, pm.project_path))
    return reopened, ReportGenerationCoordinator(
        state_manager=StateManager(),
        project_manager=reopened,
        settings_obj=settings,
        settings_baseline=settings,
        analysis_service=AnalysisService(settings_obj=settings),
    )


def _entry_as_json(pm: ProjectManager, path: str) -> str:
    return json.dumps(_entry(pm, path), sort_keys=True, default=str)


def _regenerated(reports: ReportGenerationCoordinator, path: str) -> bool:
    """Whether the unified report finds the summary on disk outdated."""
    with patch.object(reports, "generate_parquet_summaries") as regenerate:
        reports.generate_unified_report([path], replace_existing=True)
    return bool(regenerate.called)


def test_a_redrawn_arena_reaches_the_unified_report(windowed_project: dict[str, Any]) -> None:
    """Twice the width, same tank: the distance in cm is half, also after a restart."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    before = _summary_row(pm, path)["total_distance_cm"]

    zones = pm.get_zone_data(path)
    zones.polygon = _widen(zones.polygon)
    pm.save_zone_data(zones, path)
    reopened, reopened_reports = _reopen(pm)
    reopened_reports.generate_unified_report([path], replace_existing=True)

    assert _unified_row(reopened)["total_distance_cm"] == pytest.approx(before / 2, rel=0.01)
    # The new summary belongs to the new arena: the next report reuses it.
    assert not _regenerated(reopened_reports, path)


def test_redrawn_rois_reach_the_unified_report(windowed_project: dict[str, Any]) -> None:
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)

    zones = pm.get_zone_data(path)
    zones.roi_names = ["Topo", *zones.roi_names[1:]]
    pm.save_zone_data(zones, path)
    reports.generate_unified_report([path], replace_existing=True)

    columns = list(_unified_row(pm).index)
    assert any("Topo" in column for column in columns)
    assert not any(ROI_NAMES[0] in column for column in columns)


def test_a_save_that_changes_no_measure_keeps_the_summary(
    windowed_project: dict[str, Any],
) -> None:
    """Same drawing, another colour: the entry and the summary stay as they were."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    before = _entry_as_json(pm, path)

    zones = pm.get_zone_data(path)
    zones.roi_colors = [(1, 2, 3), (4, 5, 6)]
    zones.polygon = [(float(x), float(y)) for x, y in zones.polygon]
    pm.save_zone_data(zones, path)

    assert _entry_as_json(pm, path) == before
    assert not _regenerated(reports, path)


def test_an_arena_put_back_keeps_the_summary(windowed_project: dict[str, Any]) -> None:
    """Redrawn and undone (a refused Barnes layout does it): nothing to recompute."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    before = _entry_as_json(pm, path)

    original = pm.get_zone_data(path)
    redrawn = pm.get_zone_data(path)
    redrawn.polygon = _widen(redrawn.polygon)
    pm.save_zone_data(redrawn, path)
    pm.save_zone_data(original, path)

    assert _entry_as_json(pm, path) == before
    assert not _regenerated(reports, path)


def test_a_layout_rolled_back_by_its_caller_keeps_the_summary(
    windowed_project: dict[str, Any],
) -> None:
    """A refused Barnes layout puts ``zones_by_video`` back without a save."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)

    snapshot = copy.deepcopy(pm.project_data["zones_by_video"])
    zones = pm.get_zone_data(path)
    zones.polygon = _widen(zones.polygon)
    pm.save_zone_data(zones, path, persist=False)
    pm.project_data["zones_by_video"] = snapshot

    assert not _regenerated(reports, path)


def test_a_summary_the_project_lost_track_of_is_outdated_too(
    windowed_project: dict[str, Any],
) -> None:
    """The unified report finds such a file in the results folder and reads it."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    del _entry(pm, path)["parquet_files"]["summary"]

    zones = pm.get_zone_data(path)
    zones.polygon = _widen(zones.polygon)
    pm.save_zone_data(zones, path)

    assert _regenerated(reports, path)


def test_zones_drawn_before_the_summary_leave_no_mark(windowed_project: dict[str, Any]) -> None:
    """Zones, processing, summary: the normal order writes nothing new on the entry."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    before = _entry_as_json(pm, path)
    zones = pm.get_zone_data(path)
    zones.polygon = _widen(zones.polygon)
    pm.save_zone_data(zones, path)
    assert _entry_as_json(pm, path) == before

    _summarize(reports, pm, path)

    assert SUMMARY_ZONES_KEY not in _entry(pm, path)


def test_zones_that_could_not_be_written_to_disk_are_still_recomputed(
    windowed_project: dict[str, Any],
) -> None:
    """A failed project save keeps the new arena in memory, so the mark stays with it.

    Undoing the mark alone would leave the new arena beside a summary of the old one.
    """
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)

    zones = pm.get_zone_data(path)
    zones.polygon = _widen(zones.polygon)
    with (
        patch.object(pm.project_service, "save_project_config", side_effect=OSError("disk full")),
        pytest.raises(Exception, match="disk full"),
    ):
        pm.save_zone_data(zones, path)

    assert _regenerated(reports, path)


@pytest.mark.parametrize("clear", ["clear_zone_data_for_video", "clear_multi_aquarium_zone_data"])
def test_zones_cleared_and_drawn_again_reach_the_unified_report(
    windowed_project: dict[str, Any], clear: str
) -> None:
    """ "Redefine" clears first and saves later: the first drawing is the one to beat."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    before = _summary_row(pm, path)["total_distance_cm"]
    zones = pm.get_zone_data(path)
    zones.polygon = _widen(zones.polygon)

    getattr(pm, clear)(path)
    pm.save_zone_data(zones, path)
    reports.generate_unified_report([path], replace_existing=True)

    assert _unified_row(pm)["total_distance_cm"] == pytest.approx(before / 2, rel=0.01)


def test_the_zones_of_another_video_change_nothing(windowed_project: dict[str, Any]) -> None:
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    before = _entry_as_json(pm, path)

    zones = pm.get_zone_data(path)
    zones.polygon = _widen(zones.polygon)
    pm.save_zone_data(zones, str(Path(path).with_name("OTHER.mp4")))

    assert _entry_as_json(pm, path) == before


def _forget_own_zones(pm: ProjectManager, path: str) -> None:
    """Leave the video as a live recording is: its zones only in its own folder."""
    key, _stored = pm.zone_manager.resolve_zone_entry(pm.project_data, path)
    del pm.project_data["zones_by_video"][key]
    pm.set_active_zone_video(None)


def test_a_new_global_arena_never_reaches_a_recorded_session(
    windowed_project: dict[str, Any],
) -> None:
    """A live session is measured on the zones saved in its folder, never on the global.

    The arena drawn for tomorrow's recordings must not recompute today's.
    """
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    pm.project_data["project_type"] = "live"
    zones = pm.get_zone_data(path)
    _forget_own_zones(pm, path)
    _summarize(reports, pm, path)
    before = _summary_row(pm, path)["total_distance_cm"]
    entry = _entry_as_json(pm, path)

    zones.polygon = _widen(zones.polygon)
    pm.save_zone_data(zones, None)

    assert _entry_as_json(pm, path) == entry
    _summarize(reports, pm, path)
    assert _summary_row(pm, path)["total_distance_cm"] == pytest.approx(before)


def test_the_first_drawing_on_a_recorded_session_is_a_change(
    windowed_project: dict[str, Any],
) -> None:
    """Its zones were in its folder: importing them is no change, redrawing them is."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    pm.project_data["project_type"] = "live"
    _summarize(reports, pm, path)
    # The post-analysis of a session writes its summary and adds no zones to the project.
    _forget_own_zones(pm, path)
    before = _summary_row(pm, path)["total_distance_cm"]
    entry = _entry_as_json(pm, path)

    assert pm.import_zone_data_from_video_parquets(path)
    assert _entry_as_json(pm, path) == entry

    zones = pm.get_zone_data(path)
    zones.polygon = _widen(zones.polygon)
    pm.save_zone_data(zones, path)
    reports.generate_unified_report([path], replace_existing=True)

    assert _unified_row(pm)["total_distance_cm"] == pytest.approx(before / 2, rel=0.01)


def test_zones_cleared_and_put_back_keep_the_summary(windowed_project: dict[str, Any]) -> None:
    """Also with no zone files in the results folder to compare with in between."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    folder = Path(_entry(pm, path)["results_dir"])
    for recorded in [*folder.glob("1_Processing*"), *folder.glob("2_Areas*")]:
        recorded.unlink()
    zones = pm.get_zone_data(path)

    pm.clear_zone_data_for_video(path)
    assert SUMMARY_ZONES_KEY in _entry(pm, path)
    pm.save_zone_data(zones, path)

    assert SUMMARY_ZONES_KEY not in _entry(pm, path)
    assert not _regenerated(reports, path)


def test_the_first_zones_of_a_video_that_had_none_are_a_change(
    windowed_project: dict[str, Any],
) -> None:
    """Measured with no zones at all, neither its own nor in its folder."""
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    zones = pm.get_zone_data(path)
    _summarize(reports, pm, path)
    _forget_own_zones(pm, path)
    folder = Path(_entry(pm, path)["results_dir"])
    for recorded in [*folder.glob("1_Processing*"), *folder.glob("2_Areas*")]:
        recorded.unlink()

    pm.save_zone_data(zones, path)

    assert _regenerated(reports, path)


def _two_aquariums(pm: ProjectManager, path: str) -> MultiAquariumZoneData:
    """Turn the fixture's video into a processed two-aquarium video."""
    zones = pm.get_zone_data(path)
    data = MultiAquariumZoneData(
        aquariums=[
            AquariumData(
                id=index,
                polygon=list(zones.polygon),
                roi_polygons=[list(p) for p in zones.roi_polygons],
                roi_names=list(zones.roi_names),
                roi_colors=list(zones.roi_colors),
                group="A",
                subject_id=str(index + 1),
                day=1,
            )
            for index in (0, 1)
        ],
        video_width=640,
        video_height=480,
    )
    pm.save_multi_aquarium_zone_data(path, data)
    entry = _entry(pm, path)
    outputs = {}
    for index in (0, 1):
        folder = Path(entry["results_dir"]) / f"aquarium_{index + 1}"
        folder.mkdir()
        trajectory = folder / f"3_CoordMovimento_{STEM}_aquarium_{index + 1}.parquet"
        _trajectory().to_parquet(trajectory)
        outputs[str(index)] = {
            "results_dir": str(folder),
            "parquet_files": {"trajectory": str(trajectory)},
            "group": "A",
            "subject_id": str(index + 1),
            "day": 1,
        }
    entry["multi_aquarium_outputs"] = outputs
    pm.save_project()
    return data


def _aquarium_distances(pm: ProjectManager) -> list[float]:
    root = Path(cast(Path, pm.project_path)) / "unified_reports" / "total"
    unified = pd.read_parquet(sorted(root.glob("unified_summary_*.parquet"))[-1])
    return list(unified.sort_values("aquarium_id")["total_distance_cm"])


def test_only_the_redrawn_aquarium_is_outdated(windowed_project: dict[str, Any]) -> None:
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _two_aquariums(pm, path)
    _summarize(reports, pm, path)
    reports.generate_unified_report([path], replace_existing=True)
    first, second = _aquarium_distances(pm)
    before = _entry_as_json(pm, path)

    data = pm.get_multi_aquarium_zone_data(path)
    assert data is not None
    data.aquariums[1].group = "B"
    pm.save_multi_aquarium_zone_data(path, data)
    assert _entry_as_json(pm, path) == before

    data.aquariums[1].polygon = _widen(data.aquariums[1].polygon)
    pm.save_multi_aquarium_zone_data(path, data)
    entry = _entry(pm, path)
    assert SUMMARY_ZONES_KEY not in entry
    assert SUMMARY_ZONES_KEY not in entry["multi_aquarium_outputs"]["0"]
    assert SUMMARY_ZONES_KEY in entry["multi_aquarium_outputs"]["1"]

    reports.generate_unified_report([path], replace_existing=True)

    assert _aquarium_distances(pm) == [
        pytest.approx(first),
        pytest.approx(second / 2, rel=0.01),
    ]
    assert SUMMARY_ZONES_KEY not in entry["multi_aquarium_outputs"]["1"]


def test_clearing_both_aquariums_outdates_only_the_one_with_a_summary(
    windowed_project: dict[str, Any],
) -> None:
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _two_aquariums(pm, path)
    _summarize(reports, pm, path)
    outputs = _entry(pm, path)["multi_aquarium_outputs"]
    Path(outputs["0"]["parquet_files"].pop("summary")).unlink()
    # Still on disk, only out of the register: the unified report finds and reads it.
    del outputs["1"]["parquet_files"]["summary"]

    pm.clear_multi_aquarium_zone_data(path)

    assert SUMMARY_ZONES_KEY not in outputs["0"]
    assert SUMMARY_ZONES_KEY in outputs["1"]


def test_an_aquarium_that_never_had_results_is_left_alone(
    windowed_project: dict[str, Any],
) -> None:
    pm, path = windowed_project["pm"], windowed_project["path"]
    _two_aquariums(pm, path)
    _entry(pm, path)["multi_aquarium_outputs"] = {"0": {"group": "A"}, "1": {"group": "A"}}

    pm.clear_multi_aquarium_zone_data(path)

    assert _entry(pm, path)["multi_aquarium_outputs"] == {"0": {"group": "A"}, "1": {"group": "A"}}


def test_a_summary_of_old_zones_that_was_not_recomputed_is_named(
    windowed_project: dict[str, Any],
) -> None:
    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    zones = pm.get_zone_data(path)
    zones.polygon = _widen(zones.polygon)
    pm.save_zone_data(zones, path)

    with (
        patch.object(reports, "generate_parquet_summaries"),
        patch.object(reports, "_publish_event") as publish,
    ):
        reports.generate_unified_report([path], replace_existing=True)

    assert STEM in _warnings(publish)[_OLD_VALUES]


def test_a_metric_empty_in_every_video_keeps_the_word_document(
    windowed_project: dict[str, Any],
) -> None:
    """A straight path has no angular velocity: its boxplot cost the whole .docx."""
    from docx import Document

    pm, path, reports = (
        windowed_project["pm"],
        windowed_project["path"],
        windowed_project["reports"],
    )
    _summarize(reports, pm, path)
    assert pd.isna(_summary_row(pm, path)["mean_angular_velocity_deg_s"])

    reports.generate_unified_report([path], replace_existing=True)

    root = Path(cast(Path, pm.project_path)) / "unified_reports" / "total"
    (document,) = [Document(str(p)) for p in root.glob("*.docx")]
    lines = [paragraph.text for paragraph in document.paragraphs]
    title = next(i for i, x in enumerate(lines) if x.startswith("Comparison of Mean Angular"))
    assert lines[title + 1] == "No video has a value for this metric."
