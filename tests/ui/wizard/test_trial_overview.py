"""Tests for ui/wizard/trial_overview.py: what the wizard shows about trials (TASK-089 S2).

The lab's naming drives every case: ``GC<animal>-<trial>.mp4`` in ``VideosGC-Dia1`` (group GC,
day 1, animals x 3 trials). The pattern is searched on the FULL path, so it is
``-(\\d+)\\.\\w+$``; the end-anchored ``-(\\d+)$`` never matches a ``.mp4`` path.
"""

from __future__ import annotations

from pathlib import Path, PureWindowsPath
from typing import Any

import pytest

from zebtrack.ui.wizard.trial_overview import (
    build_trial_overview,
    format_duplicate_lines,
    format_missed_lines,
    format_trials_summary,
    format_unanchored_lines,
    format_undetected_lines,
    trial_pattern_of,
    trials_declared,
    with_trial_pattern,
)

TRIAL = r"-(\d+)\.\w+$"
BASE = "C:/lab/VideosGC-Dia1/"
PATTERNS = {"group_pattern": "GC", "trial_pattern": TRIAL}


def _video(name: str, folder: str = BASE) -> dict[str, Any]:
    return {"path": f"{folder}{name}"}


def _design(*names: str, folder: str = BASE) -> dict[str, Any]:
    """A detected design whose subject_mappings give GC / Day01 / S<animal> to each file."""
    mappings = {}
    for name in names:
        animal = int(name[2])
        mappings[f"{folder}{name}"] = [{"group": "GC", "day": "Day01", "subject": f"S{animal:02d}"}]
    return {"groups": ["GC"], "subject_mappings": mappings}


LAB = [f"GC{a}-{t}.mp4" for a in (1, 2) for t in (1, 2, 3)]


class TestTrialPatternOf:
    def test_a_stored_pattern_is_returned(self):
        assert trial_pattern_of({"trial_pattern": TRIAL}) == TRIAL

    @pytest.mark.parametrize("patterns", [None, {}, {"group_pattern": "GC"}, {"trial_pattern": ""}])
    def test_no_pattern_is_none(self, patterns):
        assert trial_pattern_of(patterns) is None

    def test_an_invalid_regex_reads_as_none(self):
        assert trial_pattern_of({"trial_pattern": "-("}) is None


class TestWithTrialPattern:
    def test_the_pattern_is_added_trimmed_without_touching_the_input(self):
        original = {"group_pattern": "GC"}

        result = with_trial_pattern(original, f"  {TRIAL} ")

        assert result == {"group_pattern": "GC", "trial_pattern": TRIAL}
        assert original == {"group_pattern": "GC"}

    @pytest.mark.parametrize("blank", [None, "", "   "])
    def test_a_blank_pattern_removes_the_key_instead_of_storing_none(self, blank):
        result = with_trial_pattern({"group_pattern": "GC", "trial_pattern": TRIAL}, blank)

        assert result == {"group_pattern": "GC"}
        assert "trial_pattern" not in result

    def test_none_patterns_give_a_fresh_dict(self):
        assert with_trial_pattern(None, TRIAL) == {"trial_pattern": TRIAL}
        assert with_trial_pattern(None, None) == {}


class TestTrialsDeclared:
    def test_a_trial_pattern_declares_trials(self):
        assert trials_declared({"custom_regex_patterns": {"trial_pattern": TRIAL}}) is True

    def test_trials_per_day_above_one_declares_trials(self):
        assert trials_declared({"trials_per_day": 3}) is True

    @pytest.mark.parametrize(
        "wizard_data",
        [
            None,
            {},
            {"trials_per_day": 1},
            {"custom_regex_patterns": None},
            {"custom_regex_patterns": {"group_pattern": "GC"}},
            {"custom_regex_patterns": {"trial_pattern": "-("}},
        ],
    )
    def test_everything_else_declares_none(self, wizard_data):
        assert trials_declared(wizard_data) is False


class TestBuildTrialOverview:
    def test_no_trial_pattern_means_no_overview(self):
        videos = [_video(n) for n in LAB]

        assert build_trial_overview(videos, _design(*LAB), {"group_pattern": "GC"}) is None
        assert build_trial_overview(videos, _design(*LAB), None) is None

    def test_the_lab_naming_gives_trials_1_to_3_to_every_animal(self):
        overview = build_trial_overview([_video(n) for n in LAB], _design(*LAB), PATTERNS)

        assert overview is not None
        assert [(r.subject, r.trial, r.effective_trial) for r in overview.rows] == [
            ("S01", 1, 1),
            ("S01", 2, 2),
            ("S01", 3, 3),
            ("S02", 1, 1),
            ("S02", 2, 2),
            ("S02", 3, 3),
        ]
        assert {(r.group, r.day) for r in overview.rows} == {("GC", "Day01")}
        assert overview.missed == ()
        assert overview.duplicates == {}
        assert overview.trial_counts == {1: 2, 2: 2, 3: 2}
        assert overview.video_count == 6
        assert not any(r.defaulted or r.duplicate for r in overview.rows)

    def test_the_end_anchored_pattern_misses_every_video(self):
        overview = build_trial_overview(
            [_video(n) for n in LAB], _design(*LAB), {"trial_pattern": r"-(\d+)$"}
        )

        assert overview is not None
        assert len(overview.missed) == 6
        assert {r.effective_trial for r in overview.rows} == {1}
        assert all(r.defaulted for r in overview.rows)
        # Six videos, all defaulted to trial 1, two animals: each animal holds three videos.
        assert sorted(len(p) for p in overview.duplicates.values()) == [3, 3]

    def test_a_video_the_pattern_misses_counts_as_trial_one_and_is_listed(self):
        names = [*LAB, "GC3.mp4"]
        overview = build_trial_overview([_video(n) for n in names], _design(*names), PATTERNS)

        assert overview is not None
        assert overview.missed == (f"{BASE}GC3.mp4",)
        missed_row = overview.rows[-1]
        assert (missed_row.trial, missed_row.effective_trial, missed_row.defaulted) == (
            None,
            1,
            True,
        )
        assert overview.trial_counts == {1: 3, 2: 2, 3: 2}

    def test_two_videos_in_one_cell_are_a_duplicate_and_keep_their_trial(self):
        other = "C:/lab/repeat/"
        videos = [*[_video(n) for n in LAB], _video("GC1-2.mp4", other)]
        design = _design(*LAB)
        design["subject_mappings"].update(_design("GC1-2.mp4", folder=other)["subject_mappings"])

        overview = build_trial_overview(videos, design, PATTERNS)

        assert overview is not None
        assert overview.duplicates == {
            ("GC", "Dia_1", "S01", 2): (f"{BASE}GC1-2.mp4", f"{other}GC1-2.mp4")
        }
        # The cell is keyed by the policy's normalised labels; the user sees their own.
        assert overview.duplicate_labels == {("GC", "Dia_1", "S01", 2): ("GC", "Day01", "S01")}
        flagged = [r for r in overview.rows if r.duplicate]
        assert [(r.path, r.effective_trial) for r in flagged] == [
            (f"{BASE}GC1-2.mp4", 2),
            (f"{other}GC1-2.mp4", 2),
        ]

    def test_a_multi_subject_file_keeps_the_first_group_and_day_and_no_subject(self):
        design = {
            "subject_mappings": {
                f"{BASE}GC1-1.mp4": [
                    {"group": "GC", "day": "Day01", "subject": "S01"},
                    {"group": "GC", "day": "Day01", "subject": "S02"},
                ]
            }
        }

        overview = build_trial_overview([_video("GC1-1.mp4")], design, PATTERNS)

        assert overview is not None
        row = overview.rows[0]
        assert (row.group, row.day, row.subject, row.trial) == ("GC", "Day01", "-", 1)

    def test_a_video_with_no_design_has_dashes_and_no_cell(self):
        overview = build_trial_overview([_video("GC1-1.mp4"), _video("GC1-1b.mp4")], None, PATTERNS)

        assert overview is not None
        assert [(r.group, r.day, r.subject) for r in overview.rows] == [("-", "-", "-")] * 2
        assert overview.duplicates == {}
        assert overview.trials_by_cell() == {}

    def test_mappings_keyed_with_other_separators_are_still_found(self):
        windows_key = str(PureWindowsPath("C:/lab/VideosGC-Dia1/GC1-1.mp4"))
        design = {
            "subject_mappings": {windows_key: [{"group": "GC", "day": "Day01", "subject": "S01"}]}
        }

        overview = build_trial_overview([_video("GC1-1.mp4")], design, PATTERNS)

        assert overview is not None
        assert overview.rows[0].group == "GC"

    def test_the_scanned_videos_are_never_modified(self):
        videos = [_video(n) for n in LAB]
        before = [dict(v) for v in videos]

        build_trial_overview(videos, _design(*LAB), PATTERNS)

        assert videos == before

    def test_no_videos_gives_an_empty_overview(self):
        overview = build_trial_overview([], None, PATTERNS)

        assert overview is not None
        assert overview.rows == ()
        assert overview.trial_counts == {}

    def test_the_row_displays_folder_and_name(self):
        overview = build_trial_overview([_video("GC1-1.mp4")], None, PATTERNS)

        assert overview is not None
        assert overview.rows[0].display_path == "VideosGC-Dia1/GC1-1.mp4"


class TestTrialsByCell:
    def test_trials_are_collected_per_subject_in_order(self):
        names = ["GC1-3.mp4", "GC1-1.mp4", "GC2-2.mp4"]
        overview = build_trial_overview([_video(n) for n in names], _design(*names), PATTERNS)

        assert overview is not None
        assert overview.trials_by_cell() == {("GC", "Day01"): {"S01": (1, 3), "S02": (2,)}}


class TestFormatting:
    def test_the_summary_names_the_pattern_the_counts_and_each_day(self):
        overview = build_trial_overview([_video(n) for n in LAB], _design(*LAB), PATTERNS)
        assert overview is not None

        assert format_trials_summary(overview) == [
            "  • Trial pattern: -(\\d+)\\.\\w+$",
            "  • Videos by trial — trial 1: 2, trial 2: 2, trial 3: 2",
            "  • GC · Day01: 2 subject(s), trials 1\u20133",
        ]

    def test_a_single_trial_is_not_shown_as_a_range(self):
        names = ["GC1-1.mp4", "GC2-1.mp4"]
        overview = build_trial_overview([_video(n) for n in names], _design(*names), PATTERNS)
        assert overview is not None

        assert format_trials_summary(overview)[-1] == "  • GC · Day01: 2 subject(s), trials 1"

    def test_a_subject_lacking_a_trial_the_others_have_is_named(self):
        names = [n for n in LAB if n != "GC2-2.mp4"]
        overview = build_trial_overview([_video(n) for n in names], _design(*names), PATTERNS)
        assert overview is not None

        lines = format_trials_summary(overview)

        assert lines[-2:] == [
            "  • GC · Day01: 2 subject(s), trials 1\u20133",
            "      ⚠ S02 has only trial(s) 1, 3",
        ]

    def test_no_missed_videos_means_no_warning(self):
        overview = build_trial_overview([_video(n) for n in LAB], _design(*LAB), PATTERNS)
        assert overview is not None

        assert format_missed_lines(overview) == []
        assert format_duplicate_lines(overview) == []

    def test_missed_videos_are_listed_by_name_and_long_lists_are_cut(self):
        names = [f"GC{n}.mp4" for n in range(1, 9)]
        overview = build_trial_overview([_video(n) for n in names], None, PATTERNS)
        assert overview is not None

        assert format_missed_lines(overview) == [
            "⚠ The trial pattern matched no trial in 8 video(s); they count as trial 1:",
            "    GC1.mp4, GC2.mp4, GC3.mp4, GC4.mp4, GC5.mp4, and 3 more",
        ]

    def test_a_duplicate_cell_is_named_with_its_videos_and_says_nothing_is_renumbered(self):
        other = "C:/lab/repeat/"
        design = _design(*LAB)
        design["subject_mappings"].update(_design("GC1-2.mp4", folder=other)["subject_mappings"])
        overview = build_trial_overview(
            [*[_video(n) for n in LAB], _video("GC1-2.mp4", other)], design, PATTERNS
        )
        assert overview is not None

        assert format_duplicate_lines(overview) == [
            "⚠ 1 cell(s) hold more than one video. Nothing is renumbered: "
            "fix the file names or the trial pattern.",
            "    • GC · Day01 · S01 · trial 2: GC1-2.mp4, GC1-2.mp4",
        ]


UNANCHORED = {"group_pattern": "GC", "trial_pattern": r"(\d+)"}


class TestUnanchoredPattern:
    """A pattern with no anchor takes the first digits anywhere in the path."""

    def _overview(self, patterns, names=tuple(LAB)):
        overview = build_trial_overview([_video(n) for n in names], _design(*names), patterns)
        assert overview is not None
        return overview

    def test_digits_that_repeat_the_subject_are_flagged(self):
        # ``GC1-2.mp4`` under ``C:/lab/...``: the first digits of the path are the animal.
        names = ["GC1-1.mp4", "GC2-1.mp4", "GC3-1.mp4"]
        overview = build_trial_overview(
            [_video(n, folder="C:/lab/") for n in names],
            _design(*names, folder="C:/lab/"),
            UNANCHORED,
        )
        assert overview is not None

        lines = format_unanchored_lines(overview)

        assert len(lines) == 1
        assert lines[0].startswith("⚠")
        assert "day or subject" in lines[0]

    def test_an_anchored_pattern_is_never_flagged(self):
        assert format_unanchored_lines(self._overview(PATTERNS)) == []

    def test_an_unanchored_pattern_that_finds_other_numbers_is_not_flagged(self):
        names = ["GC1-7.mp4", "GC2-8.mp4", "GC3-9.mp4"]
        overview = build_trial_overview(
            [_video(n) for n in names],
            _design(*names),
            {"group_pattern": "GC", "trial_pattern": r"-(\d+)"},
        )
        assert overview is not None

        assert format_unanchored_lines(overview) == []

    def test_a_single_coincidence_is_not_enough(self):
        names = ["GC1-1.mp4", "GC2-5.mp4", "GC3-6.mp4", "GC4-7.mp4"]
        overview = build_trial_overview(
            [_video(n) for n in names],
            _design(*names),
            {"group_pattern": "GC", "trial_pattern": r"-(\d+)"},
        )
        assert overview is not None

        assert format_unanchored_lines(overview) == []

    def test_the_day_digits_count_too(self):
        names = ["a.mp4", "b.mp4", "c.mp4"]
        videos = [_video(n, folder="C:/lab/Dia1/") for n in names]
        design = {
            "groups": ["GC"],
            "subject_mappings": {
                f"C:/lab/Dia1/{n}": [{"group": "GC", "day": "Day01", "subject": f"S{i + 7:02d}"}]
                for i, n in enumerate(names)
            },
        }
        overview = build_trial_overview(
            videos, design, {"group_pattern": "GC", "trial_pattern": r"Dia(\d+)"}
        )
        assert overview is not None

        assert len(format_unanchored_lines(overview)) == 1

    def test_one_coincidence_in_one_video_is_not_enough(self):
        overview = build_trial_overview(
            [_video("GC1-1.mp4")],
            _design("GC1-1.mp4"),
            {"group_pattern": "GC", "trial_pattern": r"GC(\d+)"},
        )
        assert overview is not None

        assert format_unanchored_lines(overview) == []

    def test_two_coincidences_among_many_matches_are_a_minority(self):
        names = ["GC1-1.mp4", "GC2-2.mp4", "GC3-7.mp4", "GC4-8.mp4", "GC5-9.mp4"]
        overview = build_trial_overview(
            [_video(n) for n in names],
            _design(*names),
            {"group_pattern": "GC", "trial_pattern": r"-(\d+)"},
        )
        assert overview is not None

        assert format_unanchored_lines(overview) == []

    def test_the_hint_reports_how_many_videos_coincide(self):
        names = ["GC1-1.mp4", "GC2-1.mp4", "GC3-1.mp4"]
        overview = build_trial_overview(
            [_video(n, folder="C:/lab/") for n in names],
            _design(*names, folder="C:/lab/"),
            UNANCHORED,
        )
        assert overview is not None

        (line,) = format_unanchored_lines(overview)

        assert "in 3 of 3 video(s)" in line


class TestUndetectedDesign:
    """A video without group, day AND subject has no cell: it is listed, never silent."""

    def _overview(self, names, design_names):
        overview = build_trial_overview(
            [_video(n) for n in names], _design(*design_names), PATTERNS
        )
        assert overview is not None
        return overview

    def test_a_fully_detected_design_lists_nothing(self):
        overview = self._overview(LAB, LAB)

        assert overview.undetected == ()
        assert format_undetected_lines(overview) == []

    def test_a_video_without_a_design_is_listed_in_scan_order(self):
        overview = self._overview([*LAB, "GC9-1.mp4", "GC9-2.mp4"], LAB)

        assert [Path(p).name for p in overview.undetected] == ["GC9-1.mp4", "GC9-2.mp4"]

    def test_a_multi_subject_file_has_no_subject_so_it_is_listed(self):
        design = {
            "subject_mappings": {
                f"{BASE}GC1-1.mp4": [
                    {"group": "GC", "day": "Day01", "subject": "S01"},
                    {"group": "GC", "day": "Day01", "subject": "S02"},
                ]
            }
        }

        overview = build_trial_overview([_video("GC1-1.mp4")], design, PATTERNS)

        assert overview is not None
        assert [Path(p).name for p in overview.undetected] == ["GC1-1.mp4"]

    def test_the_warning_says_what_it_costs(self):
        overview = self._overview([*LAB, "GC9-1.mp4"], LAB)

        lines = format_undetected_lines(overview)

        assert lines[0] == (
            "⚠ 1 video(s) have no group, day or subject detected, so their trials cannot be "
            "tied to an animal: they get no duplicate check and the report counts each as "
            "its own animal:"
        )
        assert lines[1] == "    GC9-1.mp4"

    def test_a_long_list_is_cut_like_the_other_warnings(self):
        names = [f"GC{n}-1.mp4" for n in range(10, 18)]
        overview = self._overview(names, [])

        (_, listing) = format_undetected_lines(overview)

        assert listing.endswith(", and 3 more")
