"""Extended unit tests for ui/wizard/detection_step.py."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock

import pytest

from zebtrack.ui.wizard.detection_step import DetectionStep, _method_labels


class TestDetectionStepExtended:
    def test_method_labels(self):
        labels = _method_labels()
        assert "seg" in labels
        assert "det" in labels
        assert "Segmentation" in labels["seg"]
        assert "Detection" in labels["det"]

    def test_ensure_group_display_names(self):
        step = object.__new__(DetectionStep)
        step.detected_design = {
            "groups": ["Control", "Treated"],
            "group_display_names": {"Control": "Control Group"},
        }
        step._ensure_group_display_names()
        assert step.detected_design["group_display_names"]["Control"] == "Control Group"
        assert step.detected_design["group_display_names"]["Treated"] == "Treated"

    def test_pattern_groups_as_folders(self):
        step = object.__new__(DetectionStep)
        paths = [
            Path("/root/Control/video1.mp4"),
            Path("/root/Control/video2.mp4"),
            Path("/root/Treated/video1.mp4"),
            Path("/root/Treated/video2.mp4"),
        ]
        result = step._pattern_groups_as_folders(paths)
        assert result is not None
        assert "Control" in result["groups"]
        assert "Treated" in result["groups"]
        assert result["confidence"] > 0.5
        assert result["pattern_used"] == "groups_as_folders"

    def test_pattern_filename_based(self):
        step = object.__new__(DetectionStep)
        paths = [
            Path("/videos/Control_D1_S1.mp4"),
            Path("/videos/Control_D1_S2.mp4"),
            Path("/videos/Treated_D1_S1.mp4"),
            Path("/videos/Treated_D1_S2.mp4"),
        ]
        result = step._pattern_filename_based(paths)
        if result is not None:
            assert "groups" in result
            assert result["confidence"] > 0.0


class TestDetectionStepExtended2:
    def test_run_detection_empty_video_paths(self):
        step = object.__new__(DetectionStep)
        step.custom_regex_patterns = None
        step.status_var = MagicMock()
        step.wizard_data = {"video_paths": []}
        step.scanned_videos = []
        step.detected_design = None
        step.results_text = MagicMock()

        # Running detection with empty paths sets error status
        step._run_detection()
        step.status_var.set.assert_called_with("Error!")
        step.results_text.delete.assert_called_once_with("1.0", "end")

    def test_pattern_custom_regex_no_group_pattern(self):
        step = object.__new__(DetectionStep)
        res = step._pattern_custom_regex([Path("test.mp4")], {})
        assert res is None

    def test_extract_match_data(self):
        step = object.__new__(DetectionStep)
        d = {"group": "Control", "day": "2", "subject": "S1"}
        extracted = step._extract_match_data(d)
        assert extracted["group"] == "Control"
        assert extracted["day"] == "Day02"
        assert extracted["subject"] == "S1"

    def test_update_detected_sets(self):
        step = object.__new__(DetectionStep)
        groups: set[str] = set()
        days: set[str] = set()
        subjects: dict[str, set[str]] = {}

        data = {"group": "Treated", "day": "Day03", "subject": "S5"}
        step._update_detected_sets(data, groups, days, subjects)

        assert "Treated" in groups
        assert "Day03" in days
        assert "S5" in subjects["Treated"]


class TestIndividualPatternsFollowTheImportRule:
    """F2-UI-003 / F2-UI-009: same case and same value rule as the project import."""

    PATTERNS: ClassVar[dict[str, str]] = {
        "group_pattern": r"(Controle|Tratamento)",
        "day_pattern": r"Dia_(\d+)|D(\d+)",
        "subject_pattern": r"CECT_(\d+)",
    }

    def _run(self, name: str):
        step = object.__new__(DetectionStep)
        groups: set[str] = set()
        days: set[str] = set()
        subjects: dict[str, set[str]] = {}
        results = step._process_path_with_individual_patterns(
            name, self.PATTERNS, groups, days, subjects
        )
        return results, groups, days, subjects

    def test_a_name_in_another_case_is_detected(self):
        results, groups, days, subjects = self._run("controle_cect_4_dia_2.mp4")

        assert results == [{"group": "controle", "day": "Day02", "subject": "S04"}]
        assert groups == {"controle"}
        assert days == {"Day02"}
        assert subjects == {"controle": {"S04"}}

    def test_an_alternation_of_groups_uses_the_group_that_matched(self):
        results, _groups, days, _subjects = self._run("Tratamento_CECT_7_D3.mp4")

        assert results == [{"group": "Tratamento", "day": "Day03", "subject": "S07"}]
        assert days == {"Day03"}

    def test_every_subject_of_a_multi_subject_name_is_listed_whatever_its_case(self):
        results, _groups, _days, subjects = self._run("Controle_Dia_1_CECT_1--cect_2.mp4")

        assert [r["subject"] for r in results or []] == ["S01", "S02"]
        assert subjects == {"Controle": {"S01", "S02"}}

    def test_a_name_without_a_day_keeps_the_group_with_an_empty_day(self):
        results, groups, days, _subjects = self._run("Controle_CECT_4.mp4")

        assert results == [{"group": "Controle", "day": "", "subject": "S04"}]
        assert groups == {"Controle"}
        assert days == set()

    def test_a_name_without_the_group_is_not_recognised(self):
        results, groups, days, subjects = self._run("video_Dia_2.mp4")

        assert results is None
        assert (groups, days, subjects) == (set(), set(), {})


# --------------------------------------------------------------------------
# Trials (TASK-089, S2): the lab's naming, GC<animal>-<trial>.mp4 in VideosGC-Dia1
# --------------------------------------------------------------------------

LAB_PATTERNS = {
    "group_pattern": "GC",
    "day_pattern": r"Dia(\d+)",
    "subject_pattern": r"GC(\d+)-",
    "trial_pattern": r"-(\d+)\.\w+$",
}


def _lab_folder(tmp_path: Path, extra: tuple[str, ...] = ()) -> Path:
    """``VideosGC-Dia1/GC1-1.mp4`` … ``GC2-3.mp4`` (2 animals x 3 trials) plus ``extra``."""
    folder = tmp_path / "VideosGC-Dia1"
    folder.mkdir()
    for animal in (1, 2):
        for trial in (1, 2, 3):
            (folder / f"GC{animal}-{trial}.mp4").touch()
    for name in extra:
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    return folder


def _folder_design_folder(tmp_path: Path) -> Path:
    """Folders name the group; no subject can be told from the file names (no cell)."""
    folder = tmp_path / "exp"
    for group in ("Control", "Treatment"):
        (folder / group).mkdir(parents=True)
        for subject in (1, 2):
            for trial in (1, 2):
                (folder / group / f"Day1_Subject{subject}-{trial}.mp4").touch()
    (folder / "Control" / "Day1_Subject1.mp4").touch()
    return folder


def _detect(root, folder: Path, patterns: dict | None) -> DetectionStep:
    wizard_data = {
        "video_paths": [str(folder)],
        "project_type": "experimental",
        "custom_regex_patterns": patterns,
        "auto_confirm_design": True,
    }
    step = DetectionStep(root, wizard_data)
    step.build_ui()
    step.on_show()
    return step


def _table(step: DetectionStep) -> list[tuple[str, ...]]:
    tree = step.trial_tree
    return [tuple(str(v) for v in tree.item(i, "values")) for i in tree.get_children()]


def _results(step: DetectionStep) -> str:
    return step.results_text.get("1.0", "end")


@pytest.mark.gui
class TestDetectionTrials:
    def test_the_lab_naming_gives_each_file_its_trial(self, tkinter_root, tmp_path):
        step = _detect(tkinter_root, _lab_folder(tmp_path), LAB_PATTERNS)

        overview = step.trial_overview
        assert overview is not None
        assert overview.pattern == r"-(\d+)\.\w+$"
        by_name = {Path(r.path).name: r for r in overview.rows}
        assert {name: row.trial for name, row in by_name.items()} == {
            "GC1-1.mp4": 1,
            "GC1-2.mp4": 2,
            "GC1-3.mp4": 3,
            "GC2-1.mp4": 1,
            "GC2-2.mp4": 2,
            "GC2-3.mp4": 3,
        }
        assert by_name["GC2-3.mp4"].group == "GC"
        assert by_name["GC2-3.mp4"].day == "Day01"
        assert by_name["GC2-3.mp4"].subject == "S02"
        assert overview.missed == ()
        assert overview.duplicates == {}

    def test_the_table_lists_a_trial_per_file_and_is_shown(self, tkinter_root, tmp_path):
        step = _detect(tkinter_root, _lab_folder(tmp_path), LAB_PATTERNS)

        rows = sorted(_table(step))
        assert len(rows) == 6
        assert rows[0][1:] == ("GC", "Day01", "S01", "1")
        assert rows[-1][1:] == ("GC", "Day01", "S02", "3")
        assert step.trial_frame.winfo_manager() == "pack"

    def test_the_results_summarise_trials_per_day(self, tkinter_root, tmp_path):
        step = _detect(tkinter_root, _lab_folder(tmp_path), LAB_PATTERNS)

        text = _results(step)
        assert "🔁 Trials:" in text
        assert r"Trial pattern: -(\d+)\.\w+$" in text
        assert "Videos by trial — trial 1: 2, trial 2: 2, trial 3: 2" in text
        assert "GC · Day01: 2 subject(s), trials 1\u20133" in text
        assert "more than one video" not in text
        assert "count as trial 1" not in text

    def test_a_video_the_pattern_missed_is_listed_and_counts_as_trial_one(
        self, tkinter_root, tmp_path
    ):
        step = _detect(tkinter_root, _lab_folder(tmp_path, extra=("GC3.mp4",)), LAB_PATTERNS)

        overview = step.trial_overview
        assert overview is not None
        assert [Path(p).name for p in overview.missed] == ["GC3.mp4"]
        assert "count as trial 1" in _results(step)
        assert "GC3.mp4" in _results(step)
        defaulted = [row for row in _table(step) if row[0].endswith("GC3.mp4")]
        assert [row[4] for row in defaulted] == ["1 (default)"]
        tree = step.trial_tree
        tagged = [i for i in tree.get_children() if "defaulted" in tree.item(i, "tags")]
        assert len(tagged) == 1

    def test_two_videos_in_one_cell_are_warned_about_and_never_renumbered(
        self, tkinter_root, tmp_path
    ):
        folder = _lab_folder(tmp_path, extra=("repeat/GC1-2.mp4",))
        step = _detect(tkinter_root, folder, LAB_PATTERNS)

        overview = step.trial_overview
        assert overview is not None
        assert list(overview.duplicates) == [("GC", "Dia_1", "S01", 2)]
        assert len(overview.duplicates[("GC", "Dia_1", "S01", 2)]) == 2
        text = _results(step)
        assert "1 cell(s) hold more than one video" in text
        assert "GC · Day01 · S01 · trial 2" in text
        tree = step.trial_tree
        flagged = [i for i in tree.get_children() if "duplicate" in tree.item(i, "tags")]
        assert len(flagged) == 2
        # Never renumbered: both keep trial 2.
        assert {tree.set(i, "trial") for i in flagged} == {"2"}

    def test_a_pattern_reading_the_subject_digits_is_flagged_and_an_anchored_one_is_not(
        self, tkinter_root, tmp_path
    ):
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        flagged = _detect(
            tkinter_root,
            _lab_folder(tmp_path / "a"),
            {**LAB_PATTERNS, "trial_pattern": r"GC(\d+)"},
        )
        anchored = _detect(tkinter_root, _lab_folder(tmp_path / "b"), LAB_PATTERNS)

        assert "not anchored" in _results(flagged)
        assert "not anchored" not in _results(anchored)

    def test_videos_without_a_detected_design_are_listed_with_what_it_costs(
        self, tkinter_root, tmp_path
    ):
        step = _detect(
            tkinter_root, _folder_design_folder(tmp_path), {"trial_pattern": r"-(\d+)\.\w+$"}
        )

        overview = step.trial_overview
        assert overview is not None
        assert len(overview.undetected) == 9
        text = _results(step)
        assert "9 video(s) have no group, day or subject detected" in text
        assert "the report counts each as its own animal" in text
        assert "Day1_Subject1.mp4" in text

    def test_a_fully_detected_design_has_no_undetected_warning(self, tkinter_root, tmp_path):
        step = _detect(tkinter_root, _lab_folder(tmp_path), LAB_PATTERNS)

        assert "no group, day or subject detected" not in _results(step)

    def test_the_end_anchored_pattern_misses_every_video_and_says_so(self, tkinter_root, tmp_path):
        patterns = {**LAB_PATTERNS, "trial_pattern": r"-(\d+)$"}
        step = _detect(tkinter_root, _lab_folder(tmp_path), patterns)

        overview = step.trial_overview
        assert overview is not None
        assert len(overview.missed) == 6
        assert "count as trial 1" in _results(step)

    def test_without_a_trial_pattern_nothing_about_trials_appears(self, tkinter_root, tmp_path):
        no_trial = {k: v for k, v in LAB_PATTERNS.items() if k != "trial_pattern"}
        step = _detect(tkinter_root, _lab_folder(tmp_path), no_trial)

        assert step.trial_overview is None
        assert _table(step) == []
        assert step.trial_frame.winfo_manager() == ""
        text = _results(step)
        assert "Trials" not in text
        assert "trial" not in text.lower()

    def test_clearing_the_trial_pattern_hides_the_table_again(self, tkinter_root, tmp_path):
        step = _detect(tkinter_root, _lab_folder(tmp_path), LAB_PATTERNS)
        assert step.trial_frame.winfo_manager() == "pack"

        step._set_custom_regex_patterns(
            {k: v for k, v in LAB_PATTERNS.items() if k != "trial_pattern"}, source="test"
        )
        step._run_detection()

        assert step.trial_overview is None
        assert step.trial_frame.winfo_manager() == ""
        assert _table(step) == []

    def test_the_trial_pattern_is_listed_with_the_other_patterns_in_use(
        self, tkinter_root, tmp_path
    ):
        step = _detect(tkinter_root, _lab_folder(tmp_path), LAB_PATTERNS)

        assert r"• Trials: -(\d+)\.\w+$" in _results(step)

    def test_get_data_carries_the_trial_pattern_to_the_next_steps(self, tkinter_root, tmp_path):
        step = _detect(tkinter_root, _lab_folder(tmp_path), LAB_PATTERNS)

        assert step.get_data()["custom_regex_patterns"] == LAB_PATTERNS

    def test_the_design_is_the_same_with_and_without_the_trial_pattern(
        self, tkinter_root, tmp_path
    ):
        folder = _lab_folder(tmp_path)
        with_trial = _detect(tkinter_root, folder, LAB_PATTERNS)
        no_trial = {k: v for k, v in LAB_PATTERNS.items() if k != "trial_pattern"}
        without = _detect(tkinter_root, folder, no_trial)

        assert with_trial.detected_design is not None
        assert with_trial.detected_design == without.detected_design
