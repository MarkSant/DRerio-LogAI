"""End to end: the wizard with the lab's trial naming, down to a created project (TASK-089 S2).

The lab films each animal three times on a day: ``VideosGC-Dia1/GC<animal>-<trial>.mp4``
(group ``GC``, day from the folder, animal and trial from the file name). This drives the
wizard's real detection and confirmation steps with that naming and creates the project through
``ProjectWorkflowService.create_project`` (the path ``PROJECT_CREATE`` takes), with a real
``ProjectManager`` on ``tmp_path``. Only the boundaries a headless test cannot cross are
replaced: the model service and the state manager are doubles.

It asserts the project's contract, not the wizard's widgets:

* every video entry carries its trial (1..3), and the trial pattern is stored;
* each trial resolves to its own ``Grupo_GC/Dia_01/Sujeito_S0N/Tentativa_T/`` folder (the
  design detector names the subjects ``S01``, ``S02``: a text subject, so ``Sujeito_S01``);
* the report aggregation choices reach ``project_data`` through the policy;
* a project WITHOUT a trial pattern gets no ``report_aggregation`` key and no trial on any
  entry, and its folders stay ``Grupo_GC/Dia_01/Sujeito_S0N/`` (no regression).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from tests.helpers.flow_e2e import flow_settings
from zebtrack.analysis.aggregation_policy import AGGREGATION_KEY, resolve_report_aggregation
from zebtrack.core.project.project_manager import ProjectManager
from zebtrack.core.project.project_workflow_service import ProjectWorkflowService
from zebtrack.core.services import trial_policy
from zebtrack.ui.wizard.confirmation_step import ConfirmationStep
from zebtrack.ui.wizard.detection_step import DetectionStep

pytestmark = pytest.mark.gui

LAB_PATTERNS = {
    "group_pattern": "GC",
    "day_pattern": r"Dia(\d+)",
    "subject_pattern": r"GC(\d+)-",
    "trial_pattern": r"-(\d+)\.\w+$",
}
ANIMALS = (1, 2)
TRIALS = (1, 2, 3)


def _lab_folder(root: Path) -> Path:
    folder = root / "VideosGC-Dia1"
    folder.mkdir(parents=True)
    for animal in ANIMALS:
        for trial in TRIALS:
            (folder / f"GC{animal}-{trial}.mp4").touch()
    return folder


def _run_wizard(root: Any, folder: Path, patterns: dict, location: Path) -> dict[str, Any]:
    """Detection step, then confirmation step: what the wizard hands to project creation."""
    detection = DetectionStep(
        root,
        {
            "video_paths": [str(folder)],
            "project_type": "experimental",
            "custom_regex_patterns": patterns,
            "auto_confirm_design": True,
        },
    )
    detection.build_ui()
    detection.on_show()
    wizard_data = {"project_type": "experimental", **detection.get_data()}

    confirmation = ConfirmationStep(root, wizard_data)
    confirmation.build_ui()
    confirmation.project_location_var.set(str(location))
    confirmation.project_name_var.set("Lab_GC")
    confirmation.on_show()
    valid, message = confirmation.validate()
    assert valid, message
    return confirmation.get_data()


def _create(project_dir_parent: Path, data: dict[str, Any]) -> ProjectManager:
    settings = flow_settings()
    pm = ProjectManager(settings_obj=settings)
    service = ProjectWorkflowService(
        project_manager=pm,
        model_service=MagicMock(name="model_service"),
        state_manager=MagicMock(name="state_manager"),
        settings_obj=settings,
    )
    result = service.create_project(**data)
    assert result["success"], result["error_message"]
    assert Path(str(pm.project_path)) == project_dir_parent / "Lab_GC"
    return pm


def _entries(pm: ProjectManager) -> list[dict[str, Any]]:
    """Every video entry of the project, whatever batch it landed in."""
    return [video for batch in pm.project_data["batches"] for video in batch["videos"]]


def _entry(pm: ProjectManager, name: str) -> dict[str, Any]:
    return next(v for v in _entries(pm) if Path(v["path"]).name == name)


class TestLabProjectWithTrials:
    @pytest.fixture
    def project(self, tkinter_root, tmp_path: Path) -> ProjectManager:
        folder = _lab_folder(tmp_path / "lab")
        location = tmp_path / "projects"
        location.mkdir()
        data = _run_wizard(tkinter_root, folder, dict(LAB_PATTERNS), location)
        return _create(location, data)

    def test_every_video_carries_its_trial(self, project: ProjectManager):
        for animal in ANIMALS:
            for trial in TRIALS:
                entry = _entry(project, f"GC{animal}-{trial}.mp4")
                assert trial_policy.trial_of_entry(entry) == trial, entry

    def test_the_trial_pattern_is_stored_and_trials_are_enabled(self, project: ProjectManager):
        assert trial_policy.trials_enabled(project.project_data)
        assert trial_policy.trial_pattern(project.project_data) == LAB_PATTERNS["trial_pattern"]

    def test_each_trial_resolves_to_its_own_folder(self, project: ProjectManager):
        for animal in ANIMALS:
            for trial in TRIALS:
                entry = _entry(project, f"GC{animal}-{trial}.mp4")
                folder = project.resolve_results_directory(
                    entry.get("experiment_id") or f"GC{animal}-{trial}",
                    metadata=entry.get("metadata"),
                    video_path=entry["path"],
                )
                assert Path(folder).relative_to(Path(str(project.project_path))).parts[-4:] == (
                    "Grupo_GC",
                    "Dia_01",
                    f"Sujeito_S{animal:02d}",
                    f"Tentativa_{trial}",
                ), folder

    def test_no_cell_holds_two_videos(self, project: ProjectManager):
        assert trial_policy.duplicate_cells(_entries(project), project.project_data) == {}

    def test_the_default_aggregation_choices_are_stored_everything_on(
        self, project: ProjectManager
    ):
        stored = project.project_data[AGGREGATION_KEY]
        resolved = resolve_report_aggregation(project.project_data)

        assert stored["version"] == 1
        assert resolved.enabled is True
        assert resolved.levels >= {"raw", "per_animal_day", "group_day_trial", "wide"}
        assert resolved.per_animal_statistic == "mean"


class TestAggregationChoicesReachTheProject:
    def test_what_the_user_unticked_is_what_the_project_keeps(self, tkinter_root, tmp_path: Path):
        folder = _lab_folder(tmp_path / "lab")
        location = tmp_path / "projects"
        location.mkdir()
        detection = DetectionStep(
            tkinter_root,
            {
                "video_paths": [str(folder)],
                "project_type": "experimental",
                "custom_regex_patterns": dict(LAB_PATTERNS),
                "auto_confirm_design": True,
            },
        )
        detection.build_ui()
        detection.on_show()
        confirmation = ConfirmationStep(
            tkinter_root, {"project_type": "experimental", **detection.get_data()}
        )
        confirmation.build_ui()
        confirmation.project_location_var.set(str(location))
        confirmation.project_name_var.set("Lab_GC")
        confirmation.on_show()
        frame = confirmation.aggregation_frame
        assert frame is not None
        frame.level_vars["wide"].set(False)
        frame.animal_statistic_var.set("Best trial")
        frame.delta_var.set(False)

        pm = _create(location, confirmation.get_data())

        resolved = resolve_report_aggregation(pm.project_data)
        assert "wide" not in resolved.levels
        assert resolved.per_animal_statistic == "best"
        assert resolved.delta_last_first is False


class TestLabProjectWithoutTrials:
    """No trial pattern: nothing about trials is stored (the no-regression contract)."""

    @pytest.fixture
    def project(self, tkinter_root, tmp_path: Path) -> ProjectManager:
        folder = _lab_folder(tmp_path / "lab")
        location = tmp_path / "projects"
        location.mkdir()
        patterns = {k: v for k, v in LAB_PATTERNS.items() if k != "trial_pattern"}
        data = _run_wizard(tkinter_root, folder, patterns, location)
        return _create(location, data)

    def test_no_aggregation_key_and_trials_are_off(self, project: ProjectManager):
        assert AGGREGATION_KEY not in project.project_data
        assert not trial_policy.trials_enabled(project.project_data)

    def test_no_entry_carries_a_trial(self, project: ProjectManager):
        for entry in _entries(project):
            assert trial_policy.trial_of_entry(entry) is None, entry

    def test_the_folders_have_no_tentativa_level(self, project: ProjectManager):
        entry = _entry(project, "GC1-1.mp4")
        folder = project.resolve_results_directory(
            entry.get("experiment_id") or "GC1-1",
            metadata=entry.get("metadata"),
            video_path=entry["path"],
        )

        parts = Path(folder).relative_to(Path(str(project.project_path))).parts
        assert "Tentativa_1" not in parts
        assert parts[-3:] == ("Grupo_GC", "Dia_01", "Sujeito_S01")


def _folder_design_folder(root: Path) -> Path:
    """Folders name the group, file names the day, subject and trial; one file is stray.

    ``Control/`` and ``Treatment/`` each hold ``Day1_Subject{1,2}-{1,2}.mp4``, plus a
    ``Control/Day1_Subject1.mp4`` the trial pattern does not match.
    """
    folder = root / "exp"
    for group in ("Control", "Treatment"):
        (folder / group).mkdir(parents=True)
        for subject in (1, 2):
            for trial in (1, 2):
                (folder / group / f"Day1_Subject{subject}-{trial}.mp4").touch()
    (folder / "Control" / "Day1_Subject1.mp4").touch()
    return folder


class TestThePreviewIsWhatTheProjectStores:
    """The preview and the created project run the same enrichment (no hand copy of it)."""

    @pytest.mark.parametrize("patterns", [{"trial_pattern": r"-(\d+)\.\w+$"}, dict(LAB_PATTERNS)])
    def test_every_row_matches_the_stored_entry(
        self, tkinter_root, tmp_path: Path, patterns: dict[str, str]
    ):
        folder = (
            _folder_design_folder(tmp_path)
            if "group_pattern" not in patterns
            else _lab_folder(tmp_path / "lab")
        )
        location = tmp_path / "projects"
        location.mkdir()
        detection = DetectionStep(
            tkinter_root,
            {
                "video_paths": [str(folder)],
                "project_type": "experimental",
                "custom_regex_patterns": dict(patterns),
                "auto_confirm_design": True,
            },
        )
        detection.build_ui()
        detection.on_show()
        overview = detection.trial_overview
        assert overview is not None
        confirmation = ConfirmationStep(
            tkinter_root, {"project_type": "experimental", **detection.get_data()}
        )
        confirmation.build_ui()
        confirmation.project_location_var.set(str(location))
        confirmation.project_name_var.set("Lab_GC")
        confirmation.on_show()

        pm = _create(location, confirmation.get_data())

        stored = {Path(e["path"]).as_posix(): e for e in _entries(pm)}
        assert len(stored) == len(overview.rows)
        for row in overview.rows:
            entry = stored[Path(row.path).as_posix()]
            metadata = entry.get("metadata") or {}
            assert (row.group, row.day, row.subject) == (
                str(metadata.get("group") or "-"),
                str(metadata.get("day") or "-"),
                str(metadata.get("subject") or "-"),
            ), row.path
            assert row.effective_trial == trial_policy.resolve_entry_trial(
                entry, pm.project_data
            ), row.path
        project_duplicates = trial_policy.duplicate_cells(_entries(pm), pm.project_data)
        if "group_pattern" not in patterns:
            # The folder design names no subject, so no video has a cell: no duplicate check,
            # and every video is listed instead of passing silently.
            assert overview.duplicates == {}
            assert project_duplicates == {}
            assert len(overview.undetected) == len(overview.rows) == 9
        assert {
            cell: sorted(Path(p).as_posix() for p in paths)
            for cell, paths in overview.duplicates.items()
        } == {
            cell: sorted(Path(p).as_posix() for p in paths)
            for cell, paths in project_duplicates.items()
        }
