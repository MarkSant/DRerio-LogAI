"""``live_trial``: the trial rule both live start paths share (TASK-089 S5, CONTRACTS §4)."""

from __future__ import annotations

from typing import Any

import pytest

from zebtrack.core.services import live_trial

TRIALS = {"trials_per_day": 3}


def _resolve(
    project_data: dict[str, Any] | None,
    completed: Any,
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

    @pytest.mark.parametrize("explicit", [0, -1, "x", 4, "Tentativa_5"])
    def test_an_invalid_explicit_trial_is_refused_never_replaced(self, explicit: object) -> None:
        # Round 1, item 5: 4 in a 3-trial project would write Tentativa_4, counted
        # by nothing; the suggestion (2) would silently record another trial.
        choice = _resolve(TRIALS, {(1, "GC", "1", 1)}, explicit=explicit)
        assert choice == live_trial.LiveTrialChoice(
            trial=None, refusal=live_trial.TrialRefusal.INVALID_TRIAL
        )

    def test_the_last_trial_is_a_valid_explicit_trial(self) -> None:
        assert _resolve(TRIALS, set(), explicit=3) == live_trial.LiveTrialChoice(trial=3)

    def test_a_complete_cell_without_an_explicit_trial_is_refused(self) -> None:
        done = {(1, "GC", "1", trial) for trial in (1, 2, 3)}
        choice = _resolve(TRIALS, done)
        assert choice == live_trial.LiveTrialChoice(
            trial=None, refusal=live_trial.TrialRefusal.CELL_COMPLETE
        )

    def test_an_unreadable_scan_refuses_an_automatic_start(self) -> None:
        # Round 1, item 1: "unreadable" must never become "nothing recorded" -> 1.
        scan = live_trial.TrialScan(frozenset({(1, "GC", "1", 2)}), readable=False)
        choice = _resolve(TRIALS, scan)
        assert choice == live_trial.LiveTrialChoice(
            trial=None, refusal=live_trial.TrialRefusal.UNREADABLE
        )

    def test_an_unreadable_scan_does_not_stop_an_explicit_trial(self) -> None:
        scan = live_trial.TrialScan(frozenset(), readable=False)
        assert _resolve(TRIALS, scan, explicit=2) == live_trial.LiveTrialChoice(trial=2)

    def test_an_explicit_trial_never_runs_the_scan(self) -> None:
        # Round 1, item 8: the folder walk is skipped when the trial is given.
        calls: list[int] = []

        def scan() -> live_trial.TrialScan:
            calls.append(1)
            return live_trial.TrialScan(frozenset())

        live_trial.resolve_live_trial(TRIALS, scan, day=1, group="GC", subject="1", explicit=2)
        assert calls == []
        choice = live_trial.resolve_live_trial(TRIALS, scan, day=1, group="GC", subject="1")
        assert calls == [1]
        assert choice.trial == 1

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
    def __init__(
        self,
        result: object = None,
        error: Exception | None = None,
        *,
        readable: bool = True,
        project_path: str = "",
    ) -> None:
        self.calls = 0
        self._result: Any = result if result is not None else set()
        self._error = error
        self._readable = readable
        self.project_path = project_path
        self.unknown: frozenset[tuple[Any, ...]] = frozenset()

    def scan_completed_trials(self) -> live_trial.TrialScan:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return live_trial.TrialScan(
            frozenset(self._result), readable=self._readable, unknown_cells=self.unknown
        )


class _LegacyManager:
    """A manager that only has the set-valued ``get_completed_trials``."""

    def get_completed_trials(self) -> set[tuple[Any, ...]]:
        return {(1, "GC", "1", 1)}


class TestCompletedTrialsFor:
    def test_a_project_without_trials_never_scans(self) -> None:
        manager = _Manager({(1, "GC", "1", 1)})
        assert live_trial.completed_trials_for(manager, {}) == live_trial.TrialScan(frozenset())
        assert manager.calls == 0

    def test_a_trials_project_asks_the_manager(self) -> None:
        manager = _Manager([(1, "GC", "1", 1)])
        scan = live_trial.completed_trials_for(manager, TRIALS)
        assert scan == live_trial.TrialScan(frozenset({(1, "GC", "1", 1)}), readable=True)
        assert manager.calls == 1

    def test_an_unreadable_folder_is_reported_not_hidden(self) -> None:
        manager = _Manager({(1, "GC", "1", 1)}, readable=False)
        scan = live_trial.completed_trials_for(manager, TRIALS)
        assert scan.readable is False
        assert scan.done == frozenset({(1, "GC", "1", 1)})

    def test_a_scan_that_raises_is_unreadable(self) -> None:
        manager = _Manager(error=PermissionError("locked"))
        assert live_trial.completed_trials_for(manager, TRIALS) == live_trial.TrialScan(
            frozenset(), readable=False
        )

    def test_a_manager_with_only_the_plain_scan_still_answers(self) -> None:
        scan = live_trial.completed_trials_for(_LegacyManager(), TRIALS)
        assert scan == live_trial.TrialScan(frozenset({(1, "GC", "1", 1)}))

    def test_a_manager_without_the_scan_answers_nothing(self) -> None:
        assert live_trial.completed_trials_for(object(), TRIALS) == live_trial.TrialScan(
            frozenset()
        )


class TestTrialsStartedThisRun:
    """Round 1, item 10: a trial recording counts before its first flush."""

    def test_a_started_trial_counts_while_its_folder_exists(self, tmp_path) -> None:
        manager = _Manager(project_path=str(tmp_path))
        session = tmp_path / "live_1"
        session.mkdir()
        live_trial.note_trial_started(
            manager, day=1, group="GC", subject="1", trial=1, session_folder=session
        )
        scan = live_trial.completed_trials_for(manager, TRIALS)
        assert (1, "GC", "1", 1) in scan.done
        assert _resolve(TRIALS, scan).trial == 2

    def test_a_missing_or_cancelled_session_frees_its_trial(self, tmp_path) -> None:
        manager = _Manager(project_path=str(tmp_path))
        live_trial.note_trial_started(
            manager, day=1, group="GC", subject="1", trial=1, session_folder=tmp_path / "gone"
        )
        cancelled = tmp_path / "live_2"
        cancelled.mkdir()
        (cancelled / ".cancelled").touch()
        live_trial.note_trial_started(
            manager, day=1, group="GC", subject="1", trial=2, session_folder=cancelled
        )
        assert live_trial.completed_trials_for(manager, TRIALS).done == frozenset()

    def test_no_trial_or_no_folder_records_nothing(self, tmp_path) -> None:
        manager = _Manager(project_path=str(tmp_path))
        live_trial.note_trial_started(
            manager, day=1, group="GC", subject="1", trial=None, session_folder=tmp_path
        )
        live_trial.note_trial_started(
            manager, day=1, group="GC", subject="1", trial=1, session_folder=None
        )
        assert live_trial.completed_trials_for(manager, TRIALS).done == frozenset()

    def test_another_project_never_sees_the_trial(self, tmp_path) -> None:
        manager = _Manager(project_path=str(tmp_path / "a"))
        session = tmp_path / "live_1"
        session.mkdir()
        live_trial.note_trial_started(
            manager, day=1, group="GC", subject="1", trial=1, session_folder=session
        )
        manager.project_path = str(tmp_path / "b")
        assert live_trial.completed_trials_for(manager, TRIALS).done == frozenset()


class TestUnknownCells:
    """S5 review round 2, item 1: an unreadable folder hides only its own cells."""

    @staticmethod
    def _scan(*prefixes: tuple[Any, ...]) -> live_trial.TrialScan:
        return live_trial.TrialScan(
            frozenset({(1, "GC", "1", 1)}), readable=False, unknown_cells=frozenset(prefixes)
        )

    @pytest.mark.parametrize(
        ("prefix", "known"),
        [
            ((), False),
            (("GC",), False),
            (("B",), True),
            (("GC", 1), False),
            (("GC", 2), True),
            (("GC", "Dia_01"), False),
            (("GC", 1, "01"), False),
            (("GC", 1, "2"), True),
        ],
    )
    def test_a_cell_is_unknown_only_under_or_at_an_unreadable_folder(
        self, prefix: tuple[Any, ...], known: bool
    ) -> None:
        assert self._scan(prefix).knows_cell(day=1, group="GC", subject="1") is known

    def test_unreadable_without_a_location_hides_every_cell(self) -> None:
        scan = live_trial.TrialScan(frozenset(), readable=False)
        assert scan.knows_cell(day=1, group="GC", subject="1") is False

    def test_a_readable_scan_knows_every_cell(self) -> None:
        scan = live_trial.TrialScan(frozenset(), unknown_cells=frozenset({()}))
        assert scan.knows_cell(day=1, group="GC", subject="1") is True

    def test_another_groups_lock_keeps_the_automatic_start(self) -> None:
        choice = _resolve(TRIALS, self._scan(("B", 1)))
        assert choice == live_trial.LiveTrialChoice(trial=2, suggested=True)

    def test_the_cells_own_lock_refuses_it(self) -> None:
        choice = _resolve(TRIALS, self._scan(("GC", 1, "1")))
        assert choice.refusal is live_trial.TrialRefusal.UNREADABLE

    def test_an_unrecorded_trial_elsewhere_asks_nothing(self) -> None:
        manager = _Manager({(1, "GC", "7", 2)}, readable=False)
        manager.unknown = frozenset({("B", 1)})
        assert (
            live_trial.replace_confirmation(
                manager, TRIALS, day=1, group="GC", subject="7", trial=3
            )
            is None
        )
        assert (
            live_trial.trial_recorded_state(
                self._scan(("B",)), day=1, group="GC", subject="1", trial=2
            )
            is False
        )

    def test_the_in_progress_merge_keeps_the_unknown_cells(self, tmp_path) -> None:
        manager = _Manager(project_path=str(tmp_path), readable=False)
        manager.unknown = frozenset({("B", 1)})
        session = tmp_path / "live_1"
        session.mkdir()
        live_trial.note_trial_started(
            manager, day=1, group="GC", subject="1", trial=1, session_folder=session
        )
        scan = live_trial.completed_trials_for(manager, TRIALS)
        assert scan.unknown_cells == frozenset({("B", 1)})
        assert (1, "GC", "1", 1) in scan.done


class TestForgetStartedTrials:
    """Round 2, item 6: a stopped session's trial counts only through its trajectory."""

    def test_a_stopped_session_no_longer_counts(self, tmp_path) -> None:
        manager = _Manager(project_path=str(tmp_path))
        session = tmp_path / "live_1"
        session.mkdir()
        live_trial.note_trial_started(
            manager, day=1, group="GC", subject="1", trial=3, session_folder=session
        )
        assert _resolve(TRIALS, live_trial.completed_trials_for(manager, TRIALS)).trial == 1

        live_trial.forget_started_trials(manager)

        scan = live_trial.completed_trials_for(manager, TRIALS)
        assert scan.done == frozenset()

    def test_forgetting_touches_only_its_project(self, tmp_path) -> None:
        manager = _Manager(project_path=str(tmp_path / "a"))
        session = tmp_path / "live_1"
        session.mkdir()
        live_trial.note_trial_started(
            manager, day=1, group="GC", subject="1", trial=1, session_folder=session
        )
        manager.project_path = str(tmp_path / "b")
        live_trial.forget_started_trials(manager)
        manager.project_path = str(tmp_path / "a")
        assert (1, "GC", "1", 1) in live_trial.completed_trials_for(manager, TRIALS).done

    def test_forgetting_without_a_registry_is_harmless(self) -> None:
        live_trial.forget_started_trials(object())


class TestReplaceConfirmation:
    """Round 1, item 2: an explicit recorded trial is never recorded again silently."""

    def _ask(self, manager: object, trial: int | None, data: dict[str, Any] = TRIALS) -> object:
        return live_trial.replace_confirmation(
            manager, data, day=1, group="GC", subject="7", trial=trial
        )

    def test_a_recorded_trial_asks(self) -> None:
        question = self._ask(_Manager({(1, "GC", "7", 2)}), 2)
        assert question == live_trial.replace_trial_question("7", 2)
        assert "7" in str(question) and "2" in str(question)

    def test_a_trial_not_recorded_just_starts(self) -> None:
        assert self._ask(_Manager({(1, "GC", "7", 2)}), 3) is None

    def test_an_unreadable_scan_asks_without_claiming(self) -> None:
        question = self._ask(_Manager(readable=False), 2)
        assert question == live_trial.replace_trial_question("7", 2, recorded=None)
        assert question != live_trial.replace_trial_question("7", 2)

    def test_no_trial_or_no_trials_never_asks(self) -> None:
        manager = _Manager({(1, "GC", "7", 2)})
        assert self._ask(manager, None) is None
        assert self._ask(manager, 2, {}) is None

    def test_trial_recorded_state(self) -> None:
        scan = live_trial.TrialScan(frozenset({(1, "GC", "7", 2)}), readable=False)
        assert live_trial.trial_recorded_state(scan, day=1, group="GC", subject="7", trial=2)
        assert (
            live_trial.trial_recorded_state(scan, day=1, group="GC", subject="7", trial=1) is None
        )
        readable = live_trial.TrialScan(scan.done)
        assert (
            live_trial.trial_recorded_state(readable, day=1, group="GC", subject="7", trial=1)
            is False
        )

    def test_the_list_marks_recorded_trials(self) -> None:
        assert live_trial.recorded_trials_label(2, False) == "2"
        marked = live_trial.recorded_trials_label(2, True)
        assert marked.startswith("2 ") and marked != "2"


class TestTrialsDeclarationLost:
    """Round 1, item 11: a corrupt trials_per_day next to Tentativa_N/ folders."""

    def test_corrupt_with_trial_folders_is_lost(self) -> None:
        manager = _Manager({(1, "GC", "1", 1)})
        assert live_trial.trials_declaration_lost(manager, {"trials_per_day": "abc"}) is True

    def test_corrupt_without_trial_folders_is_not(self) -> None:
        assert live_trial.trials_declaration_lost(_Manager(), {"trials_per_day": 0}) is False

    def test_a_valid_or_absent_declaration_never_scans(self) -> None:
        manager = _Manager({(1, "GC", "1", 1)})
        for data in ({}, {"trials_per_day": 1}, {"trials_per_day": 3}):
            assert live_trial.trials_declaration_lost(manager, data) is False
        assert manager.calls == 0

    def test_a_scan_that_raises_or_is_missing_is_not_lost(self) -> None:
        corrupt = {"trials_per_day": "abc"}
        assert live_trial.trials_declaration_lost(_Manager(error=OSError()), corrupt) is False
        assert live_trial.trials_declaration_lost(object(), corrupt) is False


class TestRefusalTexts:
    def test_each_refusal_has_its_own_text(self) -> None:
        kwargs: dict[str, Any] = {"day": 1, "group": "GC", "subject": "7", "explicit": 5}
        texts = {
            refusal: live_trial.refusal_message(refusal, trials_per_day=3, **kwargs)
            for refusal in live_trial.TrialRefusal
        }
        assert len(set(texts.values())) == 3
        assert texts[live_trial.TrialRefusal.CELL_COMPLETE] == live_trial.cell_complete_message(
            1, "GC", "7"
        )
        assert "5" in texts[live_trial.TrialRefusal.INVALID_TRIAL]
        assert "3" in texts[live_trial.TrialRefusal.INVALID_TRIAL]
        assert "7" in texts[live_trial.TrialRefusal.UNREADABLE]
        titles = {live_trial.refusal_title(refusal) for refusal in live_trial.TrialRefusal}
        assert len(titles) == 3

    def test_the_status_and_folder_texts_name_the_trial(self) -> None:
        assert "2" in live_trial.recording_trial_status(2)
        message = live_trial.trial_folder_unavailable_message("7", 2, "disk full")
        assert "disk full" in message and "7" in message


def test_the_refusal_message_names_the_cell() -> None:
    message = live_trial.cell_complete_message(1, "GC", "7")
    assert "7" in message and "GC" in message and "1" in message
