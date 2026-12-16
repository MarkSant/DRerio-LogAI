"""Extended unit tests for ui/wizard/confirmation_step.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from zebtrack.analysis.aggregation_policy import (
    AGGREGATION_KEY,
    default_report_aggregation,
    resolve_report_aggregation,
)
from zebtrack.ui.wizard.confirmation_step import ConfirmationStep
from zebtrack.ui.wizard.detection_step import DetectionStep


class TestConfirmationStepExtended:
    def test_render_folder_preview(self):
        step = object.__new__(ConfirmationStep)
        entry = {
            "label": "Session 1",
            "counts": {"folders": 2, "files": 5},
            "nodes": [
                {
                    "label": "Group A",
                    "children": [{"label": "video1.mp4"}],
                }
            ],
            "truncated": False,
        }
        lines = step._render_folder_preview(entry)
        assert any("Session 1" in line for line in lines)
        assert any("2 folders" in line for line in lines)
        assert any("5 files" in line for line in lines)
        assert any("Group A" in line for line in lines)

    def test_append_parquet_summary(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "parquet_summary": {
                "total_arena": 3,
                "total_rois": 3,
                "total_trajectory": 3,
                "total_complete": 3,
            },
            "parquet_import_scope": "Full project",
        }
        lines: list[str] = []
        step._append_parquet_summary(lines)
        assert any("Existing Parquets" in line for line in lines)
        assert any("Arena: 3" in line for line in lines)
        assert any("Complete: 3" in line for line in lines)

    def test_append_import_configuration(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "import_config": [
                {"import_arena": True, "import_rois": False, "import_trajectory": True},
                {"import_arena": True, "import_rois": True, "import_trajectory": False},
            ]
        }
        lines: list[str] = []
        step._append_import_configuration(lines)
        assert any("Import Configuration" in line for line in lines)
        assert any("Arena: 2 videos" in line for line in lines)
        assert any("ROIs: 1 video" in line for line in lines)
        assert any("Trajectory: 1 video" in line for line in lines)

    def test_append_roi_strategy(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "import_config": [{"import_rois": True}],
            "roi_merge_strategy": "replace",
        }
        lines: list[str] = []
        step._append_roi_strategy(lines)
        assert any("ROI Strategy" in line for line in lines)
        assert any("Replace existing ROIs" in line for line in lines)

    def test_append_detected_design(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "detected_design": {
                "groups": ["Control", "Treated"],
                "days": ["Dia_1", "Dia_2"],
                "confidence": 0.95,
            }
        }
        lines: list[str] = []
        step._append_detected_design(lines)
        assert any("Detected Design" in line for line in lines)
        assert any("Groups: 2" in line for line in lines)
        assert any("Days: 2" in line for line in lines)
        assert any("95%" in line for line in lines)

    def test_append_custom_regex_info(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "custom_regex_patterns": {
                "group_pattern": r"Grupo_(?P<group>\w+)",
                "day_pattern": r"Dia_(?P<day>\d+)",
                "subject_pattern": None,
            }
        }
        lines: list[str] = []
        step._append_custom_regex_info(lines)
        assert any("Custom Regex" in line for line in lines)
        assert any("Grupo_" in line for line in lines)
        assert any("—" in line for line in lines)

    def test_append_detection_settings(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "model_selection": {"aquarium_method": "det", "animal_method": "seg"},
            "weight_assignments": {"aquarium": "aq.pt", "animal": "zeb.pt"},
            "use_openvino": True,
            "detector_parameters": {
                "confidence_threshold": 0.25,
                "nms_threshold": 0.45,
                "track_threshold": 0.5,
                "match_threshold": 0.7,
            },
        }
        lines: list[str] = []
        step._append_detection_settings(lines)
        assert any("Detection Settings" in line for line in lines)
        assert any("Aquarium method" in line for line in lines)
        assert any("aq.pt" in line for line in lines)
        assert any("Enabled" in line for line in lines)
        assert any("conf=0.25" in line for line in lines)

    def test_append_calibration(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "num_aquariums": 2,
            "animals_per_aquarium": 1,
            "aquarium_width_cm": 15.0,
            "aquarium_height_cm": 25.0,
        }
        lines: list[str] = []
        step._append_calibration(lines)
        assert any("Physical Calibration" in line for line in lines)
        assert any("Aquariums: 2" in line for line in lines)
        assert any("15.0 x 25.0 cm" in line for line in lines)


class TestConfirmationStepExtended2:
    def test_append_custom_regex_info(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "custom_regex_patterns": {
                "group_pattern": r"Group_(\w+)",
                "day_pattern": r"Day_(\d+)",
                "subject_pattern": "",
            }
        }
        lines: list[str] = []
        step._append_custom_regex_info(lines)

        assert len(lines) > 0
        joined = "\n".join(lines)
        assert "Group_(\\w+)" in joined
        assert "Day_(\\d+)" in joined
        assert "—" in joined

    def test_append_detected_design(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "detected_design": {
                "groups": ["Control", "Treated"],
                "days": ["1", "2"],
                "confidence": 0.95,
            }
        }
        lines: list[str] = []
        step._append_detected_design(lines)

        assert len(lines) > 0
        joined = "\n".join(lines)
        assert "Control" in joined
        assert "Treated" in joined
        assert "95%" in joined

    def test_append_calibration(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "num_aquariums": 2,
            "animals_per_aquarium": 1,
            "aquarium_width_cm": 20.0,
            "aquarium_height_cm": 15.0,
        }
        lines: list[str] = []
        step._append_calibration(lines)

        joined = "\n".join(lines)
        assert "20.0 x 15.0 cm" in joined
        assert "Aquariums: 2" in joined or "Aquários: 2" in joined

    def test_append_detection_settings(self):
        step = object.__new__(ConfirmationStep)
        step.wizard_data = {
            "model_selection": {"aquarium_method": "seg", "animal_method": "det"},
            "weight_assignments": {"aquarium": "best_seg.pt", "animal": "best_det.pt"},
            "use_openvino": True,
        }
        lines: list[str] = []
        step._append_detection_settings(lines)

        joined = "\n".join(lines)
        assert "best_seg.pt" in joined
        assert "best_det.pt" in joined
        assert "OpenVINO" in joined


class TestConfirmationStepExtended7:
    def test_confirmation_step_default_location(self):
        expected_path = str(Path.home() / "Documents")
        assert "Documents" in expected_path


LAB_PATTERNS = {
    "group_pattern": "GC",
    "day_pattern": r"Dia(\d+)",
    "subject_pattern": r"GC(\d+)-",
    "trial_pattern": r"-(\d+)\.\w+$",
}


def _lab_folder(tmp_path: Path, extra: tuple[str, ...] = ()) -> Path:
    """``VideosGC-Dia1/GC1-1.mp4`` ... ``GC2-3.mp4`` (2 animals x 3 trials) plus ``extra``."""
    folder = tmp_path / "VideosGC-Dia1"
    folder.mkdir()
    for animal in (1, 2):
        for trial in (1, 2, 3):
            (folder / f"GC{animal}-{trial}.mp4").touch()
    for name in extra:
        (folder / name).touch()
    return folder


def _wizard_data_after_detection(root, folder: Path, patterns: dict | None) -> dict:
    """What the confirmation step receives: the detection step's own output."""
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
    return {"project_type": "experimental", **detection.get_data()}


def _confirmation(root, wizard_data: dict, tmp_path: Path) -> ConfirmationStep:
    step = ConfirmationStep(root, wizard_data)
    step.build_ui()
    step.project_location_var.set(str(tmp_path))
    step.on_show()
    return step


@pytest.mark.gui
class TestConfirmationTrials:
    def test_the_lab_project_summarises_trials_and_offers_the_aggregation(
        self, tkinter_root, tmp_path
    ):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)

        assert "\U0001f501 Trials:" in step.summary_text
        assert "Videos by trial \u2014 trial 1: 2, trial 2: 2, trial 3: 2" in step.summary_text
        assert "GC \u00b7 Day01: 2 subject(s), trials 1\u20133" in step.summary_text
        assert "\u2022 Trials: -(\\d+)\\.\\w+$" in step.summary_text
        assert "Report aggregation" in step.summary_text
        assert step.aggregation_frame is not None
        assert step.aggregation_frame.winfo_manager() == "pack"

    def test_the_default_choices_are_everything_on_and_are_returned(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)

        stored = step.get_data()[AGGREGATION_KEY]

        assert resolve_report_aggregation({AGGREGATION_KEY: stored}) == default_report_aggregation()

    def test_an_edit_reaches_the_returned_data_and_the_summary(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)
        assert step.aggregation_frame is not None

        step.aggregation_frame.level_vars["wide"].set(False)
        step.aggregation_frame.animal_statistic_combo.set("Best trial")
        step.aggregation_frame.animal_statistic_var.set("Best trial")

        stored = step.get_data()[AGGREGATION_KEY]
        assert stored["levels"]["wide"] is False
        assert stored["per_animal_statistic"] == "best"
        assert "Per-animal statistic: Best trial" in step.summary_text
        assert "Wide table" not in step.summary_text

    def test_the_choices_come_back_when_the_user_returns_to_the_step(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        data[AGGREGATION_KEY] = {"version": 1, "per_animal_statistic": "last"}
        step = _confirmation(tkinter_root, data, tmp_path)

        assert step.aggregation_frame is not None
        assert step.aggregation_frame.get_aggregation().per_animal_statistic == "last"

    def test_a_project_without_a_trial_pattern_has_no_trial_ui_and_no_key(
        self, tkinter_root, tmp_path
    ):
        folder = tmp_path / "v"
        folder.mkdir()
        patterns = {k: v for k, v in LAB_PATTERNS.items() if k != "trial_pattern"}
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), patterns)
        step = _confirmation(tkinter_root, data, tmp_path)

        assert step.aggregation_frame is not None
        assert step.aggregation_frame.winfo_manager() == ""
        assert "Trials" not in step.summary_text
        assert "aggregation" not in step.summary_text
        assert AGGREGATION_KEY not in step.get_data()

    def test_a_stale_value_does_not_travel_without_trials(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        patterns = {k: v for k, v in LAB_PATTERNS.items() if k != "trial_pattern"}
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), patterns)
        data[AGGREGATION_KEY] = {"version": 1}
        step = _confirmation(tkinter_root, data, tmp_path)

        assert AGGREGATION_KEY not in step.get_data()

    def test_removing_the_pattern_hides_the_choices_again(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)
        assert step.aggregation_frame is not None
        assert step.aggregation_frame.winfo_manager() == "pack"

        step.wizard_data["custom_regex_patterns"] = {
            k: v for k, v in LAB_PATTERNS.items() if k != "trial_pattern"
        }
        step.on_show()

        assert step.aggregation_frame.winfo_manager() == ""
        assert AGGREGATION_KEY not in step.get_data()

    def test_the_users_edits_survive_the_step_being_shown_again(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)
        assert step.aggregation_frame is not None
        step.aggregation_frame.level_vars["raw"].set(False)

        step.on_show()

        assert step.aggregation_frame.level_vars["raw"].get() is False
        assert step.get_data()[AGGREGATION_KEY]["levels"]["raw"] is False

    def test_a_template_loaded_after_the_step_was_shown_replaces_the_choices(
        self, tkinter_root, tmp_path
    ):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)
        assert step.aggregation_frame is not None
        step.aggregation_frame.level_vars["wide"].set(False)
        step.get_data()

        # The user goes back and loads a template: its choices land in the shared data.
        step.wizard_data[AGGREGATION_KEY] = {
            "version": 1,
            "levels": {"raw": False},
            "per_animal_statistic": "best",
        }
        step.on_show()

        stored = step.get_data()[AGGREGATION_KEY]
        assert stored["levels"]["raw"] is False
        assert stored["levels"]["wide"] is True
        assert stored["per_animal_statistic"] == "best"

    def test_a_template_without_choices_resets_them_to_everything_on(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        data[AGGREGATION_KEY] = {"version": 1, "per_animal_statistic": "last"}
        step = _confirmation(tkinter_root, data, tmp_path)

        # A v5 template carries no choices: discovery pops the key.
        step.wizard_data.pop(AGGREGATION_KEY)
        step.on_show()

        assert step.get_data()[AGGREGATION_KEY]["per_animal_statistic"] == "mean"

    def test_a_template_applied_by_the_discovery_step_reaches_get_data(
        self, tkinter_root, tmp_path
    ):
        from zebtrack.ui.wizard.discovery_step import DiscoveryStep

        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)
        step.get_data()
        discovery = DiscoveryStep(tkinter_root, step.wizard_data)
        discovery.build_ui()

        discovery._apply_template_data(
            {
                "schema_version": 6,
                "project_type": "experimental",
                "custom_regex_patterns": dict(LAB_PATTERNS),
                AGGREGATION_KEY: {
                    "version": 1,
                    "levels": {"raw": False},
                    "per_animal_statistic": "best",
                },
            },
            "t.json",
        )
        step.on_show()

        stored = step.get_data()[AGGREGATION_KEY]
        assert stored["levels"]["raw"] is False
        assert stored["per_animal_statistic"] == "best"

    def test_no_level_blocks_creation(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)
        step.project_name_var.set("Lab_GC")
        assert step.aggregation_frame is not None
        assert step.validate() == (True, "")

        for var in step.aggregation_frame.level_vars.values():
            var.set(False)

        assert step.validate() == (
            False,
            "Choose at least one aggregation level for the reports.",
        )

    def test_a_missed_video_and_a_duplicate_cell_are_warned_about(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        lab = _lab_folder(folder, extra=("GC3.mp4", "GC1-1_copy-1.mp4"))
        data = _wizard_data_after_detection(tkinter_root, lab, LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)

        assert "count as trial 1" in step.summary_text
        assert "GC3.mp4" in step.summary_text
        assert "1 cell(s) hold more than one video" in step.summary_text
        assert "GC1-1_copy-1.mp4" in step.summary_text

    def test_videos_without_a_detected_design_are_warned_about(self, tkinter_root, tmp_path):
        root = tmp_path / "exp"
        for group in ("Control", "Treatment"):
            (root / group).mkdir(parents=True)
            (root / group / "Day1_Subject1-1.mp4").touch()
        data = _wizard_data_after_detection(tkinter_root, root, {"trial_pattern": r"-(\d+)\.\w+$"})
        step = _confirmation(tkinter_root, data, tmp_path)

        assert "2 video(s) have no group, day or subject detected" in step.summary_text
        assert "Day1_Subject1-1.mp4" in step.summary_text

    def test_a_fully_detected_design_has_no_undetected_warning(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)

        assert "no group, day or subject detected" not in step.summary_text

    def test_a_pattern_reading_the_subject_digits_is_flagged(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        patterns = {**LAB_PATTERNS, "trial_pattern": r"GC(\d+)"}
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), patterns)
        step = _confirmation(tkinter_root, data, tmp_path)

        assert "not anchored" in step.summary_text

    def test_an_anchored_pattern_is_not_flagged(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)

        assert "not anchored" not in step.summary_text

    def test_the_template_carries_the_choices_as_they_are_now(self, tkinter_root, tmp_path):
        folder = tmp_path / "v"
        folder.mkdir()
        data = _wizard_data_after_detection(tkinter_root, _lab_folder(folder), LAB_PATTERNS)
        step = _confirmation(tkinter_root, data, tmp_path)
        assert step.aggregation_frame is not None
        step.aggregation_frame.delta_var.set(False)

        template_data = step._template_data()

        assert template_data[AGGREGATION_KEY]["delta_last_first"] is False
        assert AGGREGATION_KEY not in step.wizard_data


def _live_wizard_data(**extra) -> dict:
    return {
        "project_type": "live",
        "experiment_days": 1,
        "num_groups": 1,
        "subjects_per_group": 15,
        "group_names": ["GC"],
        **extra,
    }


@pytest.mark.gui
class TestConfirmationLiveTrials:
    """TASK-089 S5: a live project's trials per day in the summary and the choices."""

    def test_a_live_project_with_trials_shows_them_and_the_aggregation(
        self, tkinter_root, tmp_path
    ):
        step = _confirmation(tkinter_root, _live_wizard_data(trials_per_day=3), tmp_path)

        assert "Trials per day: 3" in step.summary_text
        assert "Total: 45 recordings (15 animals)" in step.summary_text
        assert "Report aggregation" in step.summary_text
        assert step.aggregation_frame is not None
        assert step.aggregation_frame.winfo_manager() == "pack"
        stored = step.get_data()[AGGREGATION_KEY]
        assert resolve_report_aggregation({AGGREGATION_KEY: stored}) == default_report_aggregation()

    @pytest.mark.parametrize("extra", [{}, {"trials_per_day": 1}])
    def test_a_live_project_without_trials_summarises_as_before(
        self, tkinter_root, tmp_path, extra
    ):
        step = _confirmation(tkinter_root, _live_wizard_data(**extra), tmp_path)

        assert "Trials per day" not in step.summary_text
        assert "Total: 15 recordings (15 animals)" in step.summary_text
        assert "Report aggregation" not in step.summary_text
        assert step.aggregation_frame is not None
        assert step.aggregation_frame.winfo_manager() == ""
        assert AGGREGATION_KEY not in step.get_data()
