"""What the project views say about trials (TASK-089, stage S4)."""

from __future__ import annotations

from zebtrack.core.services import trial_view

PATTERN = r"-(\d+)\.\w+$"
PRERECORDED = {"_wizard_metadata": {"custom_regex_patterns": {"trial_pattern": PATTERN}}}
LIVE = {"trials_per_day": 3}


def _video(name: str, *, subject: str = "1", trial: int | None = None) -> dict:
    entry: dict = {
        "path": f"C:/lab/{name}",
        "metadata": {"group": "GC", "day": 1, "subject": subject},
    }
    if trial is not None:
        entry["metadata"]["trial"] = trial
        entry["trial"] = trial
    return entry


class TestDefaultedTrialPaths:
    def test_a_video_the_pattern_reads_is_not_defaulted(self):
        videos = [_video("GC1-1.mp4"), _video("GC1-2.mp4")]

        assert trial_view.defaulted_trial_paths(videos, PRERECORDED) == ()

    def test_a_video_the_pattern_misses_is_listed(self):
        videos = [_video("GC1-1.mp4"), _video("GC1_final.mp4")]

        assert trial_view.defaulted_trial_paths(videos, PRERECORDED) == ("C:/lab/GC1_final.mp4",)

    def test_a_stored_trial_is_never_defaulted_even_if_the_pattern_misses_the_path(self):
        videos = [_video("GC1_final.mp4", trial=2)]

        assert trial_view.defaulted_trial_paths(videos, PRERECORDED) == ()

    def test_a_live_video_without_a_stored_trial_is_defaulted(self):
        # trials_per_day has no pattern: nothing but the stored trial can say which one it is.
        videos = [_video("live_a.mp4"), _video("live_b.mp4", trial=2)]

        assert trial_view.defaulted_trial_paths(videos, LIVE) == ("C:/lab/live_a.mp4",)

    def test_a_project_without_trials_has_no_defaulted_video(self):
        assert trial_view.defaulted_trial_paths([_video("GC1.mp4")], {}) == ()
        assert trial_view.defaulted_trial_paths([_video("GC1.mp4")], None) == ()

    def test_an_entry_without_a_path_is_skipped_and_a_repeated_path_is_listed_once(self):
        videos = [{"metadata": {}}, _video("x.mp4"), _video("x.mp4")]

        assert trial_view.defaulted_trial_paths(videos, PRERECORDED) == ("C:/lab/x.mp4",)

    def test_order_is_the_order_given(self):
        videos = [_video("b.mp4"), _video("a.mp4")]

        assert trial_view.defaulted_trial_paths(videos, PRERECORDED) == (
            "C:/lab/b.mp4",
            "C:/lab/a.mp4",
        )


class TestCollectTrialWarnings:
    def test_without_trials_there_is_nothing_to_warn_about(self):
        warnings = trial_view.collect_trial_warnings([_video("a.mp4"), _video("b.mp4")], {})

        assert not warnings
        assert warnings.defaulted == () and warnings.duplicates == ()
        assert warnings.defaulted_paths == frozenset()
        assert warnings.duplicate_paths == frozenset()

    def test_two_videos_in_one_cell_are_a_duplicate_and_are_not_renumbered(self):
        videos = [_video("GC1-2.mp4"), _video("GC1-2_again.mp4"), _video("GC1-1.mp4")]
        videos[1]["metadata"]["trial"] = 2

        warnings = trial_view.collect_trial_warnings(videos, PRERECORDED)

        assert len(warnings.duplicates) == 1
        cell = warnings.duplicates[0]
        assert (cell.group, cell.day, cell.subject, cell.trial) == ("GC", "Dia_1", "1", 2)
        assert cell.paths == ("C:/lab/GC1-2.mp4", "C:/lab/GC1-2_again.mp4")
        assert warnings.duplicate_paths == frozenset(cell.paths)
        # Nothing was renumbered: the entries still say what they said.
        assert videos[0]["metadata"].get("trial") is None
        assert videos[1]["metadata"]["trial"] == 2

    def test_the_same_trial_of_two_subjects_is_not_a_duplicate(self):
        videos = [_video("GC1-1.mp4", subject="1"), _video("GC2-1.mp4", subject="2")]

        assert not trial_view.collect_trial_warnings(videos, PRERECORDED).duplicates

    def test_defaulted_and_duplicates_are_reported_together(self):
        videos = [_video("a_1.mp4"), _video("b_1.mp4")]  # neither matches: both default to 1

        warnings = trial_view.collect_trial_warnings(videos, PRERECORDED)

        assert warnings.defaulted == ("C:/lab/a_1.mp4", "C:/lab/b_1.mp4")
        assert [cell.trial for cell in warnings.duplicates] == [1]
        assert bool(warnings)

    def test_duplicates_are_ordered_by_group_day_subject_trial(self):
        videos = [
            _video("GC2-1.mp4", subject="2"),
            _video("GC2-1b.mp4", subject="2", trial=1),
            _video("GC1-1.mp4", subject="1"),
            _video("GC1-1b.mp4", subject="1", trial=1),
        ]

        warnings = trial_view.collect_trial_warnings(videos, PRERECORDED)

        assert [cell.subject for cell in warnings.duplicates] == ["1", "2"]

    def test_non_mapping_entries_are_ignored(self):
        warnings = trial_view.collect_trial_warnings([None, "x", _video("GC1-1.mp4")], PRERECORDED)  # type: ignore[list-item]

        assert not warnings


class TestPlannedTrialCount:
    def test_the_declared_count_wins_over_what_was_recorded_so_far(self):
        assert trial_view.planned_trial_count(LIVE, [1]) == 3

    def test_without_a_declaration_it_is_what_the_videos_carry(self):
        assert trial_view.planned_trial_count(PRERECORDED, [1, 2, 2, 3]) == 3

    def test_a_trial_beyond_the_plan_still_counts(self):
        assert trial_view.planned_trial_count(LIVE, [1, 5]) == 5

    def test_a_lone_high_trial_is_the_number_not_the_count(self):
        assert trial_view.planned_trial_count(PRERECORDED, [4]) == 4

    def test_nothing_seen_and_nothing_declared_is_zero(self):
        assert trial_view.planned_trial_count(None, []) == 0


class TestLabels:
    def test_trial_title_names_the_number(self):
        assert trial_view.trial_title(2) == "Trial 2"

    def test_trials_recorded_label_shows_done_over_total(self):
        assert trial_view.trials_recorded_label(2, 3) == "Trials: 2/3"
