"""End to end: a LIVE PROJECT session, from the Progress grid's "record" to the reports.

The contract this guards
------------------------
A live project session belongs to a block (day x group) and a subject. Its
contract, opposite to the ad-hoc session's on the same code:

* the session folder is ``<project>/Grupo_X/Dia_YY/Sujeito_ZZ/live_<timestamp>/``
  — beside the subject's pre-recorded artefacts, never under
  ``live_analysis_sessions/`` or a user-chosen folder;
* it holds the session video ``<base>.mp4`` (projects always record), the
  trajectory ``3_CoordMovimento_<base>.parquet`` (immutable schema), the frame
  ledger ``6_FrameLedger_<base>.{csv,parquet}`` with EXACTLY one row per captured
  frame and its ``_anchor.json``, and the individual report;
* the PROJECT registers the session: after reloading ``project_config.json`` from
  disk there is one entry for the session's video, ``processed``, carrying the
  block's group/day/subject and its report — that is what the Progress grid and
  the Reports tab read.

What runs for real
------------------
``LiveCameraSessionCoordinator.start_live_project_session`` with a real ``live``
project on ``tmp_path``, the real ``LiveCameraService`` threads, ``Recorder``,
``FrameLedger``, "Encerrar e Salvar" and the post-analysis thread. Fakes, from
``tests/helpers/live_flow.py``: the camera (scripted frames), the model
(deterministic plugin) and the weight registry. No Arduino, no Tk.

With trials (TASK-089 S5, CONTRACTS §3.5/§4)
--------------------------------------------
The variant at the bottom records three trials of one animal on a project created
through ``ProjectWorkflowService`` with ``trials_per_day=3``, through BOTH live
start paths: the Progress grid (``start_live_project_session``, trial suggested),
the legacy picker (``RecordingSessionCoordinator.start_recording`` with
``details["trial"]``, resumed by the zone gate) and the grid armed for the
external trigger, fired by the Arduino's code 1 with the trial kept. Each session
lands in ``Sujeito_01/Tentativa_N/live_<ts>/``; the cell is complete only after
trial 3; a fourth start without a trial is refused.

Runs in CI's default job (no ``slow``/``gui`` marker).
"""

from __future__ import annotations

import itertools
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import cv2
import pandas as pd
import pytest

from tests.helpers.flow_e2e import build_processing_coordinator, flow_settings, make_zone
from tests.helpers.live_flow import (
    SCRIPTED_T0_PERF,
    LiveRig,
    build_live_rig,
    drive_live_session,
)
from tests.helpers.prerecorded_pipeline import ARENA_POLYGON, ROI_LEFT, TRAJECTORY_COLUMNS
from zebtrack.coordinators.recording_session_coordinator import RecordingSessionCoordinator
from zebtrack.core.project.project_manager import ProjectManager
from zebtrack.core.project.project_workflow_service import ProjectWorkflowService
from zebtrack.core.recording.frame_ledger import load_anchor
from zebtrack.core.services import trial_policy
from zebtrack.core.services.live_start_outcome import LiveStartOutcome, live_start_was_explained
from zebtrack.ui.dialogs.block_detail_dialog import BlockDetailDialog
from zebtrack.ui.event_bus_v2 import Event, UIEvents

pytestmark = pytest.mark.integration

FRAMES = 40
GROUP = "CTRL"
DAY = 1
SUBJECT = "1"
EXPERIMENT_ID = f"day{DAY}_{GROUP}_{SUBJECT}"


@pytest.fixture(scope="module")
def project_session(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("flow_live_project")
    weight = root / "scripted.pt"
    weight.write_bytes(b"not a real model")
    project_dir = root / "project"

    with pytest.MonkeyPatch.context() as monkeypatch:
        settings = flow_settings()
        pm = ProjectManager(settings_obj=settings)
        pm.create_new_project(
            project_dir,
            "live",
            group_names=[GROUP],
            num_groups=1,
            experiment_days=1,
            subjects_per_group=1,
            animals_per_aquarium=1,
            analysis_interval_frames=1,
            display_interval_frames=1,
            recording_duration_s=600,
        )
        # A live project has one camera and one arena: the zones are global.
        pm.save_zone_data(
            make_zone(
                [(int(x), int(y)) for x, y in ARENA_POLYGON],
                [(int(x), int(y)) for x, y in ROI_LEFT],
                "Esquerda",
            )
        )
        rig = build_live_rig(monkeypatch, pm, settings, frames=FRAMES, weight_file=weight)
        session_dir = drive_live_session(
            rig,
            lambda: rig.coordinator.start_live_project_session(
                day=DAY,
                group=GROUP,
                subject=SUBJECT,
                duration_s=600,
                camera_index_override=0,
                zones_validated=True,
            ),
        )

    return {
        "root": root,
        "project_dir": project_dir,
        "session": session_dir,
        "rig": rig,
        "subject_dir": project_dir / f"Grupo_{GROUP}" / f"Dia_{DAY:02d}" / "Sujeito_01",
    }


def _base(run: dict) -> str:
    return run["session"].name


def test_the_session_folder_sits_in_the_subject_folder(project_session: dict) -> None:
    session: Path = project_session["session"]
    assert session.parent == project_session["subject_dir"]
    assert session.name.startswith("live_")


def test_nothing_is_written_outside_the_project(project_session: dict) -> None:
    root: Path = project_session["root"]
    assert sorted(p.name for p in root.iterdir()) == ["project", "scripted.pt"]
    assert not (project_session["project_dir"] / "live_analysis_sessions").exists()


def test_the_session_folder_holds_video_trajectory_ledger_and_report(
    project_session: dict,
) -> None:
    session: Path = project_session["session"]
    base = _base(project_session)
    for name in (
        f"{base}.mp4",
        f"3_CoordMovimento_{base}.parquet",
        f"6_FrameLedger_{base}.csv",
        f"6_FrameLedger_{base}.parquet",
        f"6_FrameLedger_{base}_anchor.json",
        f"4_Relatorio_{EXPERIMENT_ID}.docx",
        f"4_Relatorio_{EXPERIMENT_ID}.xlsx",
    ):
        assert (session / name).is_file(), f"{name} missing; have {sorted(os.listdir(session))}"


def test_ledger_and_video_account_for_every_frame_fed(project_session: dict) -> None:
    base = _base(project_session)
    session: Path = project_session["session"]
    fed = project_session["rig"].script.delivered
    assert fed == FRAMES

    ledger = pd.read_parquet(session / f"6_FrameLedger_{base}.parquet")
    assert len(ledger) == fed
    assert sorted(ledger["pipeline_frame"].tolist()) == list(range(1, fed + 1))
    assert set(ledger["outcome"]) == {"written"}, ledger["outcome"].value_counts().to_dict()

    capture = cv2.VideoCapture(str(session / f"{base}.mp4"))
    try:
        assert int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) == fed
    finally:
        capture.release()


def test_trajectory_keeps_the_immutable_schema(project_session: dict) -> None:
    base = _base(project_session)
    df = pd.read_parquet(project_session["session"] / f"3_CoordMovimento_{base}.parquet")
    assert list(df.columns) == TRAJECTORY_COLUMNS
    assert sorted(df["frame"].tolist()) == list(range(1, FRAMES + 1))
    assert df["track_id"].nunique() == 1


def test_the_project_on_disk_registers_the_session(project_session: dict) -> None:
    """Reload from disk: what the Progress grid and the Reports tab will read."""
    reloaded = ProjectManager(settings_obj=flow_settings())
    reloaded.load_project(project_session["project_dir"])
    session: Path = project_session["session"]
    entries = [
        v
        for v in reloaded.get_all_videos()
        if Path(str(v.get("path", ""))).resolve().parent == session.resolve()
    ]
    assert len(entries) == 1, [v.get("path") for v in reloaded.get_all_videos()]
    entry = entries[0]
    assert Path(entry["path"]).name == f"{_base(project_session)}.mp4"
    assert entry.get("status") == "processed", entry.get("status")
    metadata = entry.get("metadata") or {}
    assert metadata.get("group") == GROUP, metadata
    assert metadata.get("subject_id") == SUBJECT, metadata
    assert metadata.get("day") == f"Dia_{DAY}", metadata
    assert metadata.get("experiment_id") == EXPERIMENT_ID, metadata
    assert metadata.get("is_live_session") is True, metadata
    files = entry.get("parquet_files") or {}
    assert (
        Path(files["report_docx"]).resolve()
        == (session / f"4_Relatorio_{EXPERIMENT_ID}.docx").resolve()
    )


def test_the_progress_grid_sees_the_block_as_recorded(project_session: dict) -> None:
    """``get_completed_sessions`` is what paints the block in the Progress grid."""
    reloaded = ProjectManager(settings_obj=flow_settings())
    reloaded.load_project(project_session["project_dir"])
    completed = reloaded.get_completed_sessions()
    assert any(day == DAY and group == GROUP for day, group, _subject in completed), completed


# --- with trials (TASK-089 S5, CONTRACTS §3.5, §4) ------------------------------------

TRIALS_PER_DAY = 3


def _rearm(rig: LiveRig) -> None:
    """A fresh scripted camera run for the next session of the same rig."""
    rig.script.delivered = 0
    rig.script.gate.clear()
    rig.script.done.clear()


def _legacy_coordinator(rig: LiveRig, pm: ProjectManager, settings: Any, details: dict) -> Any:
    """``RecordingSessionCoordinator`` wired like the DI does, on the rig's live service.

    Its picker answers ``details`` (``StartRecordingDialog.result``); its zone gate
    asks for confirmation, as on a first recording, so the session is resumed by
    ``ZONE_SAVE_ARENA`` and promoted to a live analysis session.
    """
    calibration = MagicMock(name="legacy_live_calibration")
    calibration.camera = None
    calibration.pending_zone_confirmation = False

    def _gate(**_kwargs: Any) -> bool:
        calibration.pending_zone_confirmation = True
        return False

    calibration.ensure_zones_before_recording.side_effect = _gate
    return RecordingSessionCoordinator(
        state_manager=rig.service.state_manager,
        recording_service=MagicMock(name="recording_service"),
        live_camera_service=rig.service,
        project_manager=pm,
        settings_obj=settings,
        live_calibration_coordinator=cast(Any, calibration),
        event_bus=rig.coordinator.event_bus,
        view=SimpleNamespace(ask_recording_details_unified=lambda: dict(details)),
    )


def _start_through_the_legacy_picker(rig: LiveRig, legacy: Any) -> bool:
    assert legacy.start_recording() is False  # waiting for the zone confirmation
    assert rig.coordinator.event_bus is not None
    rig.coordinator.event_bus.publish(Event(type=UIEvents.ZONE_SAVE_ARENA))
    return rig.service.current_output_dir is not None


@pytest.fixture(scope="module")
def trial_sessions(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("flow_live_trials")
    weight = root / "scripted.pt"
    weight.write_bytes(b"not a real model")
    project_dir = root / "project"
    sessions: dict[int, Path] = {}
    observed: dict[str, Any] = {}

    with pytest.MonkeyPatch.context() as monkeypatch:
        settings = flow_settings()
        pm = ProjectManager(settings_obj=settings)
        # The wizard's path: PROJECT_CREATE -> ProjectWorkflowService.
        created = ProjectWorkflowService(
            project_manager=pm,
            model_service=MagicMock(name="model_service"),
            state_manager=MagicMock(name="state_manager"),
            settings_obj=settings,
        ).create_project(
            project_path=str(project_dir),
            project_type="live",
            group_names=[GROUP],
            num_groups=1,
            experiment_days=1,
            subjects_per_group=1,
            trials_per_day=TRIALS_PER_DAY,
            animals_per_aquarium=1,
            analysis_interval_frames=1,
            display_interval_frames=1,
            recording_duration_s=600,
        )
        assert created["success"], created["error_message"]
        pm.save_zone_data(
            make_zone(
                [(int(x), int(y)) for x, y in ARENA_POLYGON],
                [(int(x), int(y)) for x, y in ROI_LEFT],
                "Esquerda",
            )
        )
        rig = build_live_rig(monkeypatch, pm, settings, frames=FRAMES, weight_file=weight)
        coordinator = rig.coordinator

        def _grid_start(**extra: Any) -> bool:
            return coordinator.start_live_project_session(
                day=DAY,
                group=GROUP,
                subject=SUBJECT,
                duration_s=600,
                camera_index_override=0,
                zones_validated=True,
                **extra,
            )

        # Trial 1: the Progress grid, no trial given -> the next missing one.
        sessions[1] = drive_live_session(rig, _grid_start)
        observed["after_1"] = (pm.get_completed_trials(), pm.get_completed_sessions())

        # Trial 2: the legacy picker (StartRecordingDialog's details["trial"]).
        _rearm(rig)
        legacy = _legacy_coordinator(
            rig, pm, settings, {"day": DAY, "group": GROUP, "cobaia": SUBJECT, "trial": 2}
        )
        sessions[2] = drive_live_session(rig, lambda: _start_through_the_legacy_picker(rig, legacy))
        observed["after_2"] = (pm.get_completed_trials(), pm.get_completed_sessions())

        # Trial 3: the grid armed for the external trigger, fired by the Arduino.
        _rearm(rig)
        pm.project_data["external_trigger_mode"] = True
        pm.project_data["use_arduino"] = True

        def _armed_then_fired() -> bool:
            assert _grid_start() is False
            assert coordinator._pending_trigger_context is not None
            assert coordinator.last_start_outcome is LiveStartOutcome.ARMED_TRIGGER
            observed["armed_context"] = dict(coordinator._pending_trigger_context or {})
            coordinator.on_arduino_event(1)
            return coordinator.is_live_session_active()

        sessions[3] = drive_live_session(rig, _armed_then_fired)
        pm.project_data["external_trigger_mode"] = False
        pm.project_data["use_arduino"] = False
        observed["after_3"] = (pm.get_completed_trials(), pm.get_completed_sessions())

        # A fourth start without a trial: every trial is recorded -> refused.
        errors: list[Any] = []
        assert coordinator.event_bus is not None
        coordinator.event_bus.subscribe(UIEvents.UI_SHOW_ERROR, errors.append)
        observed["fourth_start"] = _grid_start()
        observed["fourth_errors"] = errors
        observed["fourth_explained"] = live_start_was_explained(coordinator)

        # The reports the user generates next: the unified report of the three trials.
        reloaded = ProjectManager(settings_obj=settings)
        reloaded.load_project(project_dir)
        videos = [str(v["path"]) for v in reloaded.get_all_videos()]
        reports = build_processing_coordinator(reloaded, settings)._report_coordinator
        assert reports is not None
        reports.generate_unified_report(videos, replace_existing=True)

    subject_dir = project_dir / f"Grupo_{GROUP}" / f"Dia_{DAY:02d}" / "Sujeito_01"
    return {
        "root": root,
        "project_dir": project_dir,
        "subject_dir": subject_dir,
        "sessions": sessions,
        "observed": observed,
        "settings": settings,
    }


def _trial_experiment_id(trial: int) -> str:
    return f"{EXPERIMENT_ID}_t{trial}"


def _reloaded(run: dict) -> ProjectManager:
    pm = ProjectManager(settings_obj=run["settings"])
    pm.load_project(run["project_dir"])
    return pm


def test_trials_each_session_lands_in_its_trial_folder(trial_sessions: dict) -> None:
    subject_dir: Path = trial_sessions["subject_dir"]
    for trial, session in trial_sessions["sessions"].items():
        assert session.parent == subject_dir / f"Tentativa_{trial}", (trial, session)
        assert session.name.startswith("live_")
        base = session.name
        for name in (
            f"{base}.mp4",
            f"3_CoordMovimento_{base}.parquet",
            f"6_FrameLedger_{base}.parquet",
            f"4_Relatorio_{_trial_experiment_id(trial)}.docx",
            f"4_Relatorio_{_trial_experiment_id(trial)}.xlsx",
        ):
            assert (session / name).is_file(), f"trial {trial}: {name} missing"


def test_trials_the_subject_folder_holds_only_the_trial_folders(trial_sessions: dict) -> None:
    assert sorted(p.name for p in trial_sessions["subject_dir"].iterdir()) == [
        "Tentativa_1",
        "Tentativa_2",
        "Tentativa_3",
    ]


def test_trials_keep_the_immutable_trajectory_schema(trial_sessions: dict) -> None:
    for trial, session in trial_sessions["sessions"].items():
        df = pd.read_parquet(session / f"3_CoordMovimento_{session.name}.parquet")
        assert list(df.columns) == TRAJECTORY_COLUMNS, f"trial {trial}"
        assert len(df) > 0, f"trial {trial}"


def test_trials_each_session_is_dated_when_it_ran(trial_sessions: dict) -> None:
    """A re-armed rig restarts the scripted clock, so each trial has its own wall date.

    ``video_recency`` orders a cell's trials by the anchor's ``t0_wall``. The
    perf origin is the same scripted constant in every session: the reports
    only read offsets from it.
    """
    anchors = {
        trial: load_anchor(session, session.name)
        for trial, session in trial_sessions["sessions"].items()
    }
    assert {anchor["t0_perf"] for anchor in anchors.values()} == {SCRIPTED_T0_PERF}
    walls = [anchors[trial]["t0_wall"] for trial in sorted(anchors)]
    assert all(earlier < later for earlier, later in itertools.pairwise(walls)), walls


def test_trials_each_session_is_registered_with_its_trial(trial_sessions: dict) -> None:
    pm = _reloaded(trial_sessions)
    assert trial_policy.trials_per_day(pm.project_data) == TRIALS_PER_DAY
    by_session = {
        Path(str(v["path"])).resolve().parent: v
        for v in pm.get_all_videos()
        if Path(str(v.get("path", ""))).suffix == ".mp4"
    }
    for trial, session in trial_sessions["sessions"].items():
        entry = by_session.get(session.resolve())
        assert entry is not None, f"trial {trial} not registered: {sorted(by_session)}"
        assert trial_policy.trial_of_entry(entry) == trial
        assert entry.get("status") == "processed", entry.get("status")
        metadata = entry.get("metadata") or {}
        # The grid path stores ``subject_id``; the legacy picker's session ``subject``.
        assert metadata.get("subject_id", metadata.get("subject")) == SUBJECT, metadata
        assert metadata.get("group") == GROUP, metadata
    assert trial_policy.duplicate_cells(pm.get_all_videos(), pm.project_data) == {}


def test_trials_the_grid_session_takes_the_suggested_trial_and_its_experiment_id(
    trial_sessions: dict,
) -> None:
    pm = _reloaded(trial_sessions)
    session = trial_sessions["sessions"][1]
    entry = next(
        v
        for v in pm.get_all_videos()
        if Path(str(v.get("path", ""))).resolve().parent == session.resolve()
    )
    assert (entry.get("metadata") or {}).get("experiment_id") == _trial_experiment_id(1)


def test_trials_the_armed_session_keeps_its_trial_until_the_trigger(trial_sessions: dict) -> None:
    from zebtrack.core.services import live_trial

    context = trial_sessions["observed"]["armed_context"]
    assert live_trial.session_trial(context) == 3
    assert trial_sessions["sessions"][3].parent.name == "Tentativa_3"


def test_trials_the_cell_is_complete_only_after_the_last_trial(trial_sessions: dict) -> None:
    observed = trial_sessions["observed"]
    cell = (DAY, GROUP, SUBJECT)
    for step, recorded in (("after_1", {1}), ("after_2", {1, 2}), ("after_3", {1, 2, 3})):
        trials, completed = observed[step]
        assert {t for d, g, s, t in trials if (d, g, s) == cell} == recorded, step
        assert (cell in completed) == (recorded == {1, 2, 3}), (step, completed)


def test_trials_a_start_without_a_trial_on_a_complete_cell_is_refused(
    trial_sessions: dict,
) -> None:
    observed = trial_sessions["observed"]
    assert observed["fourth_start"] is False
    assert len(observed["fourth_errors"]) == 1
    # Its error is the coordinator's own: callers must not add "Failed to start".
    assert observed["fourth_explained"] is True
    sessions = list(trial_sessions["subject_dir"].rglob("live_*"))
    assert len([p for p in sessions if p.is_dir()]) == TRIALS_PER_DAY


def test_trials_each_summary_sits_in_its_trial_folder(trial_sessions: dict) -> None:
    """The unified report's per-session summary stays inside the trial's own folder.

    Its folder is the entry's stored ``results_dir`` (``resolve_entry_results_dir``):
    the session folder, ``Tentativa_N/live_<ts>/``, as ``Sujeito_ZZ/live_<ts>/``
    without trials.
    """
    for trial, session in trial_sessions["sessions"].items():
        summary = session / f"{session.name}_summary.parquet"
        assert summary.is_file(), f"trial {trial}: {sorted(os.listdir(session))}"
        assert summary.parent.parent.name == f"Tentativa_{trial}"
        assert list(pd.read_parquet(summary)[trial_policy.TRIAL_COLUMN]) == [trial]


def test_trials_the_unified_report_has_the_trial_column_and_the_levels(
    trial_sessions: dict,
) -> None:
    workbooks = sorted(
        (trial_sessions["project_dir"] / "unified_reports").rglob("unified_summary_*.xlsx")
    )
    assert len(workbooks) == 1, workbooks
    sheets = pd.read_excel(workbooks[0], sheet_name=None)
    assert {"animal_day", "group_day_trial", "group_day"} <= set(sheets)
    data = sheets["Data"]
    assert "Trial" in data.columns
    assert sorted(data["Trial"]) == [1, 2, 3]
    assert list(sheets["animal_day"]["n_trials"]) == [3]
    assert list(sheets["group_day"]["n_animals"]) == [1]


def test_trials_the_partial_report_reads_every_trial_session(
    trial_sessions: dict, tmp_path: Path
) -> None:
    """The block dialog's partial report, on the real live outputs (S4's reader)."""
    pm = _reloaded(trial_sessions)
    dialog = cast(Any, BlockDetailDialog.__new__(BlockDetailDialog))
    dialog.day_num = DAY
    dialog.day = f"Dia_{DAY}"
    dialog.group_name = GROUP
    dialog.subjects_per_group = 1
    dialog.project_manager = pm
    dialog.completed_sessions = set(pm.get_completed_sessions())
    dialog.completed_trials = set(pm.get_completed_trials())

    files = dialog._collect_partial_report_summary_files(
        dialog._get_completed_subjects_for_partial_report()
    )
    all_data, unified, _parsed = dialog._build_partial_report_dataset(files)
    out = tmp_path / "partial.xlsx"
    dialog._write_partial_report_excel(out, all_data, unified)

    with pd.ExcelFile(out) as workbook:
        per_animal_day = workbook.parse("animal_day")
    assert list(per_animal_day["n_trials"]) == [3]
