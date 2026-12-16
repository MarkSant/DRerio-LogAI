"""``live_trial``: the trial rule both live start paths share (TASK-089 S5, CONTRACTS §4)."""

from __future__ import annotations

from typing import Any

import pytest

from zebtrack.core.services import live_trial

TRIALS = {"trials_per_day": 3}


def _resolve(
    project_data: dict[str, Any] | None,
    completed: set[tuple[Any, Any, Any, Any]],
    *,
    explicit: object = None,
    day: object = 1,
    group: object = "GC",
    subject: object = "1",
) -> live_trial.LiveTrialChoice:
    return live_trial.resolve_live_trial(
        project_data, completed, day=day, group=group, subject=subject, explicit=explicit
    )


class TestResolveLiveTrial:
    def test_a_project_without_trials_has_no_trial_even_with_an_explicit_one(self) -> None:
        assert _resolve({}, set(), explicit=2) == live_trial.LiveTrialChoice(trial=None)
        assert _resolve(None, set()) == live_trial.LiveTrialChoice(trial=None)
        assert _resolve({"trials_per_day": 1}, set()) == live_trial.LiveTrialChoice(trial=None)

    def test_the_first_trial_of_an_empty_cell_is_suggested(self) -> None:
        choice = _resolve(TRIALS, set())
        assert choice == live_trial.LiveTrialChoice(trial=1, suggested=True)

    def test_the_next_missing_trial_is_suggested(self) -> None:
        done = {(1, "GC", "1", 1), (1, "GC", "1", 3)}
        assert _resolve(TRIALS, done) == live_trial.LiveTrialChoice(trial=2, suggested=True)

    def test_an_explicit_trial_wins_even_when_already_recorded(self) -> None:
        done = {(1, "GC", "1", 1), (1, "GC", "1", 2), (1, "GC", "1", 3)}
        assert _resolve(TRIALS, done, explicit=2) == live_trial.LiveTrialChoice(trial=2)

    def test_an_explicit_trial_is_parsed(self) -> None:
        assert _resolve(TRIALS, set(), explicit="Tentativa_3").trial == 3

    def test_an_invalid_explicit_trial_falls_back_to_the_suggestion(self) -> None:
        choice = _resolve(TRIALS, {(1, "GC", "1", 1)}, explicit=0)
        assert choice == live_trial.LiveTrialChoice(trial=2, suggested=True)

    def test_a_complete_cell_without_an_explicit_trial_is_refused(self) -> None:
        done = {(1, "GC", "1", trial) for trial in (1, 2, 3)}
        choice = _resolve(TRIALS, done)
        assert choice == live_trial.LiveTrialChoice(trial=None, cell_complete=True)

    def test_other_cells_never_count(self) -> None:
        done = {
            (2, "GC", "1", 1),  # another day
            (1, "GT", "1", 1),  # another group
            (1, "GC", "2", 1),  # another subject
        }
        assert _resolve(TRIALS, done).trial == 1

    @pytest.mark.parametrize(
        ("day", "group", "subject"),
        [(1, "GC", "01"), ("Dia_1", "GC", 1), ("1", " GC ", "1"), (1.0, "GC", 1.0)],
    )
    def test_the_cell_is_matched_by_key_not_by_spelling(
        self, day: object, group: object, subject: object
    ) -> None:
        done = {(1, "GC", "1", 1)}
        assert _resolve(TRIALS, done, day=day, group=group, subject=subject).trial == 2


class TestDoneTrialsOfCell:
    def test_only_the_cell_and_parseable_trials(self) -> None:
        done = {(1, "GC", "1", 1), (1, "GC", "01", "2"), (1, "GC", "1", "x"), (1, "GC", "2", 3)}
        assert live_trial.done_trials_of_cell(done, day=1, group="GC", subject="1") == {1, 2}


class TestExperimentId:
    def test_without_a_trial_the_id_is_unchanged(self) -> None:
        assert live_trial.live_experiment_id(1, "CTRL", "1", None) == "day1_CTRL_1"

    def test_a_trial_adds_its_suffix(self) -> None:
        assert live_trial.live_experiment_id(2, "GC", "15", 3) == "day2_GC_15_t3"


class TestSessionMetadata:
    def test_no_trial_leaves_the_metadata_untouched(self) -> None:
        metadata = {"group": "GC", "subject_id": "1"}
        live_trial.stamp_session_trial(metadata, None)
        assert metadata == {"group": "GC", "subject_id": "1"}
        assert live_trial.session_trial(metadata) is None

    def test_a_trial_is_stored_flat_and_read_back(self) -> None:
        metadata: dict[str, Any] = {"group": "GC"}
        live_trial.stamp_session_trial(metadata, 2)
        assert metadata == {"group": "GC", "trial": 2}
        assert live_trial.session_trial(metadata) == 2

    def test_an_invalid_trial_is_a_developer_error(self) -> None:
        with pytest.raises(ValueError):
            live_trial.stamp_session_trial({}, 0)

    def test_session_trial_of_a_non_mapping_is_none(self) -> None:
        assert live_trial.session_trial(None) is None


class _Manager:
    def __init__(self, result: object = None, error: Exception | None = None) -> None:
        self.calls = 0
        self._result = result if result is not None else set()
        self._error = error

    def get_completed_trials(self) -> object:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._result


class TestCompletedTrialsFor:
    def test_a_project_without_trials_never_scans(self) -> None:
        manager = _Manager({(1, "GC", "1", 1)})
        assert live_trial.completed_trials_for(manager, {}) == set()
        assert manager.calls == 0

    def test_a_trials_project_asks_the_manager(self) -> None:
        manager = _Manager([(1, "GC", "1", 1)])
        assert live_trial.completed_trials_for(manager, TRIALS) == {(1, "GC", "1", 1)}
        assert manager.calls == 1

    def test_an_unreadable_project_degrades_to_nothing_recorded(self) -> None:
        manager = _Manager(error=PermissionError("locked"))
        assert live_trial.completed_trials_for(manager, TRIALS) == set()

    def test_a_manager_without_the_scan_answers_nothing(self) -> None:
        assert live_trial.completed_trials_for(object(), TRIALS) == set()


def test_the_refusal_message_names_the_cell() -> None:
    message = live_trial.cell_complete_message(1, "GC", "7")
    assert "7" in message and "GC" in message and "1" in message
