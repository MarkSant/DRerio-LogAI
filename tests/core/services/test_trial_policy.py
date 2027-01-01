"""Contract tests of ``core/services/trial_policy.py`` (TASK-089, CONTRACTS §2).

The module is the only reader and writer of the Trial dimension. These tests pin
the public API of CONTRACTS §2.2: the forms a trial is parsed from, where it is
stored, the precedence of §2.3 (explicit > stored > pattern > 1), that nothing
answers a trial for a project that declares none, and that reading never writes.
"""

from __future__ import annotations

import copy
import logging
from pathlib import Path, PureWindowsPath
from typing import Any

import numpy as np
import pytest
import structlog.testing

from zebtrack.core.services import trial_policy as tp

LAB_PATTERN = r"-(\d+)\.\w+$"


def _project(*, pattern: Any = None, per_day: Any = None) -> dict[str, Any]:
    data: dict[str, Any] = {"project_type": "pre-recorded"}
    if pattern is not None:
        data["_wizard_metadata"] = {"custom_regex_patterns": {"trial_pattern": pattern}}
    if per_day is not None:
        data["trials_per_day"] = per_day
    return data


# --- constants ------------------------------------------------------------------


def test_persistence_tokens_are_the_contract_values() -> None:
    assert tp.TRIAL_KEY == "trial"
    assert tp.TRIALS_PER_DAY_KEY == "trials_per_day"
    assert tp.TRIAL_PATTERN_KEY == "trial_pattern"
    assert tp.TRIAL_COLUMN == "trial"
    assert tp.TRIAL_DIR_PREFIX == "Tentativa_"


# --- parse_trial ----------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        1,
        "1",
        "01",
        1.0,
        "T1",
        "t1",
        "Trial 1",
        "trial_1",
        "Tentativa_1",
        "tentativa 01",
        " 1 ",
        np.int64(1),
        np.float64(1.0),
        "1.0",
        "T-1",
    ],
)
def test_parse_trial_reads_every_form_of_trial_one(value: object) -> None:
    assert tp.parse_trial(value) == 1


@pytest.mark.parametrize(
    ("value", "expected"), [(3, 3), ("Tentativa_12", 12), ("T007", 7), (2.0, 2), ("10", 10)]
)
def test_parse_trial_keeps_the_number(value: object, expected: int) -> None:
    assert tp.parse_trial(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        0,
        "0",
        -1,
        "-1",
        1.5,
        "1.5",
        "",
        "abc",
        "Trial",
        None,
        [1],
        {"t": 1},
        float("nan"),
        float("inf"),
        "Tentativa_0",
        np.bool_(True),
    ],
)
def test_parse_trial_rejects_everything_else_without_raising(value: object) -> None:
    assert tp.parse_trial(value) is None


# --- project keys -----------------------------------------------------------------


@pytest.mark.parametrize("value", [2, "3", 4.0])
def test_trials_per_day_reads_a_declared_count(value: object) -> None:
    assert tp.trials_per_day(_project(per_day=value)) == int(float(value))  # type: ignore[arg-type]


@pytest.mark.parametrize("project", [None, {}, _project(per_day=1), {"trials_per_day": None}])
def test_trials_per_day_absent_or_one_is_no_trials(project: Any) -> None:
    assert tp.trials_per_day(project) is None


@pytest.mark.parametrize("value", ["abc", 0, -2, True, 2.5, [3]])
def test_trials_per_day_corrupt_degrades_with_a_warning(value: object) -> None:
    with structlog.testing.capture_logs() as logs:
        assert tp.trials_per_day(_project(per_day=value)) is None
    assert [e["event"] for e in logs] == ["trial_policy.trials_per_day.invalid"]
    assert logs[0]["log_level"] == "warning"


@pytest.mark.parametrize("value", ["abc", 0, -2, True, 2.5, [3]])
def test_a_corrupt_count_is_corrupt_and_declares_nothing(value: object) -> None:
    """Round 1, items 11/12: corrupt is told apart from "no trials"."""
    project = _project(per_day=value)
    assert tp.trials_per_day_is_corrupt(project) is True
    assert tp.declared_trials_per_day(project) is None


@pytest.mark.parametrize("project", [None, {}, {"trials_per_day": None}, _project(per_day=1)])
def test_no_trials_is_never_corrupt(project: Any) -> None:
    assert tp.trials_per_day_is_corrupt(project) is False


@pytest.mark.parametrize(("value", "declared"), [(1, 1), (3, 3), ("4", 4), (15, 15), (10.0, 10)])
def test_the_declared_count_is_read_as_written(value: object, declared: int) -> None:
    project = _project(per_day=value)
    assert tp.declared_trials_per_day(project) == declared
    assert tp.trials_per_day_is_corrupt(project) is False


def test_the_declared_count_of_nothing_is_none() -> None:
    assert tp.declared_trials_per_day(None) is None
    assert tp.declared_trials_per_day({}) is None
    assert tp.MAX_TRIALS_PER_DAY == 10


def test_trial_pattern_is_read_from_the_wizard_patterns() -> None:
    assert tp.trial_pattern(_project(pattern=LAB_PATTERN)) == LAB_PATTERN


@pytest.mark.parametrize(
    "project",
    [
        None,
        {},
        _project(pattern=""),
        _project(pattern="   "),
        {"_wizard_metadata": None},
        {"_wizard_metadata": {"custom_regex_patterns": None}},
        {"_wizard_metadata": {"custom_regex_patterns": {"group_pattern": "G"}}},
        {"_wizard_metadata": "corrupt"},
        {"trial_pattern": LAB_PATTERN},  # top level is not where it lives
    ],
)
def test_trial_pattern_absent_or_blank_is_none(project: Any) -> None:
    assert tp.trial_pattern(project) is None


def test_trial_pattern_that_is_not_text_degrades_with_one_warning() -> None:
    """Re-review #4: once per value, like an invalid regex, not once per call."""
    tp._warn_non_text_pattern.cache_clear()
    with structlog.testing.capture_logs() as logs:
        for _ in range(5):
            assert tp.trial_pattern(_project(pattern=3)) is None
        assert tp.trial_pattern(_project(pattern=["x"])) is None
    assert [(e["event"], e["value"]) for e in logs] == [
        ("trial_policy.trial_pattern.invalid", "3"),
        ("trial_policy.trial_pattern.invalid", "['x']"),
    ]


@pytest.mark.parametrize("bad", ["(", "GC(\\d+", "[z-a]"])
def test_an_invalid_trial_pattern_is_no_pattern_with_one_warning(bad: str) -> None:
    """Hub review #4: an invalid regex must not turn trials on, and is reported once,
    not once per video."""
    tp._compiles.cache_clear()
    project = _project(pattern=bad)
    with structlog.testing.capture_logs() as logs:
        assert tp.trial_pattern(project) is None
        assert tp.trials_enabled(project) is False
        assert tp.resolve_entry_trial({"path": "C:/lab/GC1-2.mp4"}, project) is None
        assert tp.duplicate_cells([{"path": "a"}, {"path": "b"}], project) == {}
    assert [(e["event"], e["log_level"], e["pattern"]) for e in logs] == [
        ("trial_policy.trial_pattern.invalid", "warning", bad)
    ]


def test_an_invalid_pattern_beside_trials_per_day_still_leaves_trials_on() -> None:
    tp._compiles.cache_clear()
    project = _project(pattern="(", per_day=3)
    assert tp.trial_pattern(project) is None
    assert tp.resolve_entry_trial({"path": "live.mp4"}, project) == 1


@pytest.mark.parametrize(
    ("project", "enabled"),
    [
        (None, False),
        ({}, False),
        (_project(per_day=1), False),
        (_project(pattern=""), False),
        (_project(per_day=2), True),
        (_project(pattern=LAB_PATTERN), True),
        (_project(pattern=LAB_PATTERN, per_day=1), True),
        (_project(pattern="", per_day=3), True),
    ],
)
def test_trials_enabled_needs_more_than_one_trial_or_a_pattern(project: Any, enabled: bool) -> None:
    assert tp.trials_enabled(project) is enabled


# --- extract_trial --------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("C:/lab/VideosGC-Dia1/GC1-1.mp4", 1),
        ("C:/lab/VideosGC-Dia1/GC15-3.mp4", 3),
        (Path("videos") / "GC2-2.MP4", 2),
        (PureWindowsPath(r"C:\lab\VideosGC-Dia1\GC7-2.avi"), 2),
        ("C:/lab/VideosGC-Dia1/GC1.mp4", None),
    ],
)
def test_extract_trial_searches_the_full_path_anchored_on_the_extension(
    path: Any, expected: int | None
) -> None:
    assert tp.extract_trial(path, LAB_PATTERN) == expected


def test_the_plans_unanchored_pattern_never_matches_a_video_path() -> None:
    """``-(\\d+)$`` is searched on the full path, which ends in ``.mp4`` (C§2.5)."""
    assert tp.extract_trial("C:/lab/GC1-1.mp4", r"-(\d+)$") is None


def test_extract_trial_uses_the_first_participating_group() -> None:
    assert tp.extract_trial("C:/lab/A_T3.mp4", r"Trial(\d+)|_T(\d+)") == 3


def test_extract_trial_is_case_insensitive_like_every_user_pattern() -> None:
    assert tp.extract_trial("C:/lab/rat_TRIAL2.mp4", r"trial(\d+)") == 2


def test_extract_trial_parses_a_labelled_value() -> None:
    assert tp.extract_trial("C:/lab/Tentativa_02/rat.mp4", r"(Tentativa_\d+)") == 2


def test_extract_trial_with_an_invalid_regex_degrades_with_a_warning() -> None:
    with structlog.testing.capture_logs() as logs:
        assert tp.extract_trial("C:/lab/GC1-1.mp4", "(") is None
    assert [e["event"] for e in logs] == ["trial_policy.trial_pattern.invalid"]


def test_extract_trial_of_a_zero_trial_is_none() -> None:
    assert tp.extract_trial("C:/lab/GC1-0.mp4", LAB_PATTERN) is None


# --- stored trial ----------------------------------------------------------------


def test_trial_of_entry_reads_metadata_first() -> None:
    assert tp.trial_of_entry({"metadata": {"trial": 2}, "trial": 3}) == 2


def test_trial_of_entry_falls_back_to_the_top_level() -> None:
    assert tp.trial_of_entry({"metadata": {"group": "GC"}, "trial": 3}) == 3
    assert tp.trial_of_entry({"trial": "Tentativa_4"}) == 4


@pytest.mark.parametrize(
    "entry", [None, {}, {"metadata": {}}, {"metadata": None}, {"trial": None}, "corrupt"]
)
def test_trial_of_entry_without_a_trial_is_undeclared(entry: Any) -> None:
    assert tp.trial_of_entry(entry) is None


def test_a_corrupt_stored_trial_is_skipped_with_a_warning() -> None:
    entry = {"path": "a.mp4", "metadata": {"trial": "zero"}, "trial": 2}
    with structlog.testing.capture_logs() as logs:
        assert tp.trial_of_entry(entry) == 2
    assert [e["event"] for e in logs] == ["trial_policy.entry_trial.invalid"]
    assert logs[0]["path"] == "a.mp4"


def test_set_trial_writes_both_places_as_an_integer() -> None:
    entry: dict[str, Any] = {"path": "GC1-2.mp4", "metadata": {"group": "GC"}}
    tp.set_trial(entry, 2)
    assert entry == {"path": "GC1-2.mp4", "metadata": {"group": "GC", "trial": 2}, "trial": 2}


def test_set_trial_creates_the_metadata_dict() -> None:
    entry: dict[str, Any] = {"path": "a.mp4", "metadata": None}
    tp.set_trial(entry, 1)
    assert entry["metadata"] == {"trial": 1}
    entry2: dict[str, Any] = {"path": "b.mp4"}
    tp.set_trial(entry2, 5)
    assert entry2 == {"path": "b.mp4", "metadata": {"trial": 5}, "trial": 5}


def test_set_trial_none_removes_both_keys_and_nothing_else() -> None:
    entry: dict[str, Any] = {"path": "a.mp4", "metadata": {"group": "GC", "trial": 2}, "trial": 2}
    tp.set_trial(entry, None)
    assert entry == {"path": "a.mp4", "metadata": {"group": "GC"}}
    bare: dict[str, Any] = {"path": "b.mp4"}
    tp.set_trial(bare, None)
    assert bare == {"path": "b.mp4"}


@pytest.mark.parametrize("trial", [0, -1, True, 1.0, "1", 2.5])
def test_set_trial_rejects_an_invalid_trial(trial: Any) -> None:
    entry: dict[str, Any] = {"metadata": {}}
    with pytest.raises(ValueError, match="int >= 1"):
        tp.set_trial(entry, trial)
    assert entry == {"metadata": {}}


def test_set_trial_refuses_a_metadata_that_is_not_a_mapping() -> None:
    entry: dict[str, Any] = {"metadata": ["x"]}
    with pytest.raises(ValueError, match="not a mapping"):
        tp.set_trial(entry, 1)
    assert "trial" not in entry


# --- resolve_entry_trial ------------------------------------------------------------


def test_resolve_is_none_for_a_project_without_trials_whatever_is_stored() -> None:
    entry = {"path": "C:/lab/GC1-2.mp4", "metadata": {"trial": 2}}
    for project in (None, {}, _project(per_day=1), _project(pattern="")):
        assert tp.resolve_entry_trial(entry, project, explicit=3) is None


def test_resolve_precedence_explicit_stored_pattern_default() -> None:
    project = _project(pattern=LAB_PATTERN)
    entry = {"path": "C:/lab/GC1-2.mp4", "metadata": {"trial": 3}}
    assert tp.resolve_entry_trial(entry, project, explicit=1) == 1
    assert tp.resolve_entry_trial(entry, project) == 3
    assert tp.resolve_entry_trial({"path": "C:/lab/GC1-2.mp4"}, project) == 2
    assert tp.resolve_entry_trial({"path": "C:/lab/GC1.mp4"}, project) == 1
    assert tp.resolve_entry_trial(None, project) == 1


def test_resolve_live_project_defaults_to_trial_one() -> None:
    project = _project(per_day=3)
    assert tp.resolve_entry_trial({"path": "live_x.mp4"}, project) == 1
    assert tp.resolve_entry_trial({"path": "live_x.mp4"}, project, explicit=2) == 2


def test_resolve_skips_an_invalid_explicit_trial_with_a_warning() -> None:
    project = _project(pattern=LAB_PATTERN)
    with structlog.testing.capture_logs() as logs:
        assert tp.resolve_entry_trial({"path": "C:/lab/GC1-3.mp4"}, project, explicit=0) == 3
    assert [e["event"] for e in logs] == ["trial_policy.explicit_trial.invalid"]


@pytest.mark.parametrize(
    ("entry", "project", "reason"),
    [
        ({"path": "C:/lab/GC1.mp4"}, _project(pattern=LAB_PATTERN), "pattern_missed"),
        ({"path": "live_x.mp4"}, _project(per_day=3), "no_pattern"),
        (None, _project(pattern=LAB_PATTERN), "pattern_missed"),
    ],
)
def test_a_defaulted_trial_is_a_warning_that_names_the_video(entry, project, reason) -> None:
    """Hub review #3: the default 1 is never silent; the views list it."""
    tp._warn_defaulted.cache_clear()
    with structlog.testing.capture_logs() as logs:
        assert tp.resolve_entry_trial(entry, project) == 1
    assert logs == [
        {
            "event": "trial_policy.trial.defaulted",
            "log_level": "warning",
            "path": (entry or {}).get("path"),
            "reason": reason,
        }
    ]


def test_a_defaulted_trial_is_warned_once_per_video_and_reason() -> None:
    """Re-review #1: one missed video is resolved from many places (zone loading,
    the stamp, folders, registration, every report-tree rebuild); one warning."""
    tp._warn_defaulted.cache_clear()
    pattern_project = _project(pattern=LAB_PATTERN)
    with structlog.testing.capture_logs() as logs:
        for _ in range(10):
            assert tp.resolve_entry_trial({"path": "C:/lab/GC1.mp4"}, pattern_project) == 1
        assert tp.resolve_entry_trial({"path": "C:/lab/GC2.mp4"}, pattern_project) == 1
        assert tp.resolve_entry_trial({"path": "C:/lab/GC1.mp4"}, _project(per_day=3)) == 1
    assert [(e["path"], e["reason"]) for e in logs] == [
        ("C:/lab/GC1.mp4", "pattern_missed"),
        ("C:/lab/GC2.mp4", "pattern_missed"),
        ("C:/lab/GC1.mp4", "no_pattern"),
    ]


def test_a_resolved_trial_logs_nothing() -> None:
    project = _project(pattern=LAB_PATTERN)
    with structlog.testing.capture_logs() as logs:
        assert tp.resolve_entry_trial({"path": "C:/lab/GC1-2.mp4"}, project) == 2
        assert tp.resolve_entry_trial({"path": "x.mp4", "trial": 3}, project) == 3
        assert tp.resolve_entry_trial({"path": "x.mp4"}, project, explicit=2) == 2
    assert logs == []


def test_resolve_never_writes() -> None:
    project = _project(pattern=LAB_PATTERN)
    entry = {"path": "C:/lab/GC1-2.mp4", "metadata": {"group": "GC"}}
    project_before, entry_before = copy.deepcopy(project), copy.deepcopy(entry)
    tp.resolve_entry_trial(entry, project)
    tp.resolve_entry_trial(entry, project, explicit=1)
    tp.duplicate_cells([entry], project)
    assert (project, entry) == (project_before, entry_before)


# --- folders -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("trial", "name"), [(1, "Tentativa_1"), (3, "Tentativa_3"), (12, "Tentativa_12")]
)
def test_trial_dirname_is_unpadded(trial: int, name: str) -> None:
    assert tp.trial_dirname(trial) == name


@pytest.mark.parametrize("trial", [0, -1, True, 1.0, "1"])
def test_trial_dirname_rejects_an_invalid_trial(trial: Any) -> None:
    with pytest.raises(ValueError):
        tp.trial_dirname(trial)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Tentativa_1", 1),
        ("Tentativa_03", 3),
        ("Tentativa_12", 12),
        ("Tentativa_0", None),
        ("Tentativa_", None),
        ("Tentativa_1a", None),
        ("tentativa_1", None),
        ("xTentativa_1", None),
        ("Sujeito_01", None),
        ("live_20261215_101010", None),
    ],
)
def test_parse_trial_dirname(name: str, expected: int | None) -> None:
    assert tp.parse_trial_dirname(name) == expected


def test_trial_dirname_round_trips() -> None:
    assert all(tp.parse_trial_dirname(tp.trial_dirname(t)) == t for t in range(1, 30))


# --- next_trial ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("done", "per_day", "expected"),
    [
        ([], 3, 1),
        ([1], 3, 2),
        ([2], 3, 1),
        ([1, 3], 3, 2),
        ([1, 2, 3], 3, None),
        ([1, 2, 3, 4], 3, None),
        ([1], None, None),
        ([], 1, None),
        ([], 0, None),
        ({2, 1}, 2, None),
    ],
)
def test_next_trial_suggests_the_smallest_missing(done: Any, per_day: Any, expected: Any) -> None:
    assert tp.next_trial(done, per_day) == expected


def test_next_trial_reads_a_one_shot_iterator() -> None:
    # Built here, not in a parametrize list: a list entry is ONE object shared by
    # every repetition, so under the nightly's `--count 3` the first run drained
    # it and the second saw an empty iterator (#758).
    assert tp.next_trial(iter([1]), 2) == 2


# --- duplicate_cells -------------------------------------------------------------


def _video(path: str, group: Any, day: Any, subject: Any, **extra: Any) -> dict[str, Any]:
    return {"path": path, "metadata": {"group": group, "day": day, "subject": subject, **extra}}


def test_duplicate_cells_lists_only_cells_with_more_than_one_video() -> None:
    project = _project(pattern=LAB_PATTERN)
    entries = [
        _video("C:/lab/GC1-1.mp4", "GC", 1, 1),
        _video("C:/lab/GC1-2.mp4", "GC", 1, 1),
        _video("C:/lab/GC1-1-retake.mp4", "GC", "Dia_01", "01", trial=1),
        _video("C:/lab/GC2-1.mp4", "GC", 1, 2),
    ]
    assert tp.duplicate_cells(entries, project) == {
        ("GC", "Dia_1", "1", 1): ["C:/lab/GC1-1.mp4", "C:/lab/GC1-1-retake.mp4"]
    }


def test_duplicate_cells_reads_the_top_level_design_too() -> None:
    project = _project(per_day=2)
    entries = [
        {"path": "a.mp4", "group": "CTRL", "day": "1", "subject": 3.0},
        {"path": "b.mp4", "group": "CTRL", "day": 1, "subject": "3"},
    ]
    assert tp.duplicate_cells(entries, project) == {("CTRL", "Dia_1", "3", 1): ["a.mp4", "b.mp4"]}


def test_duplicate_cells_ignores_design_less_entries_and_junk() -> None:
    project = _project(pattern=LAB_PATTERN)
    entries: list[Any] = [{"path": "C:/a/x-1.mp4"}, {"path": "C:/b/x-1.mp4"}, "junk"]
    assert tp.duplicate_cells(entries, project) == {}


def test_duplicate_cells_is_empty_without_trials() -> None:
    entries = [_video("a.mp4", "GC", 1, 1), _video("b.mp4", "GC", 1, 1)]
    assert tp.duplicate_cells(entries, {}) == {}
    assert tp.duplicate_cells(entries, None) == {}


@pytest.mark.parametrize("day", [1, 1.0, "1", "01", "D1", "Dia_01", "Day01", "Day 1", "day_1"])
def test_day_key_is_one_key_per_day(day: Any) -> None:
    assert tp.day_key(day) == "Dia_1"


def test_day_key_keeps_a_label_that_is_not_a_day_number() -> None:
    assert tp.day_key("Pre test") == "Pre test"


def test_duplicate_cells_sees_a_wizard_day_and_a_live_day_as_one_day() -> None:
    """``Day01`` (wizard) and ``Dia_1`` (live session): one day, one cell."""
    project = _project(per_day=2)
    entries = [
        _video("a.mp4", "GC", "Day01", 1, trial=1),
        _video("b.mp4", "GC", "Dia_1", 1, trial=1),
    ]
    assert tp.duplicate_cells(entries, project) == {("GC", "Dia_1", "1", 1): ["a.mp4", "b.mp4"]}


def test_duplicate_cells_keys_the_group_like_the_subject() -> None:
    """Group ``"01"``, ``1`` and ``" 1 "`` are one group, as the report counts them."""
    project = _project(per_day=2)
    entries = [
        _video("a.mp4", "01", 1, 1, trial=1),
        _video("b.mp4", 1, 1, 1, trial=1),
        _video("c.mp4", " 1 ", 1, 1, trial=1),
    ]
    assert tp.duplicate_cells(entries, project) == {
        ("1", "Dia_1", "1", 1): ["a.mp4", "b.mp4", "c.mp4"]
    }
    assert tp.group_key(" CTRL ") == "CTRL"


@pytest.mark.parametrize(
    "missing", [{"group": None}, {"day": None}, {"subject": None}, {"group": "", "subject": ""}]
)
def test_a_video_without_its_full_identity_has_no_cell(missing: dict[str, Any]) -> None:
    """Two videos missing a group, day or subject are not known to be one animal's trial."""
    project = _project(per_day=2)
    design = {"group": "GC", "day": 1, "subject": 1, **missing}
    entries = [
        {"path": "a.mp4", "metadata": {**design, "trial": 1}},
        {"path": "b.mp4", "metadata": {**design, "trial": 1}},
    ]
    clock = _clock({"a.mp4": 1.0, "b.mp4": 2.0})
    assert tp.duplicate_cells(entries, project) == {}
    assert tp.latest_per_cell(entries, project, recorded_at=clock) == (entries, [])


# --- latest_per_cell --------------------------------------------------------------


def _clock(times: dict[str, float | None]) -> Any:
    def recorded_at(path: str) -> Any:
        at = times.get(path)
        return None if at is None else tp.Recency(at=at, source="file_time")

    return recorded_at


def test_the_most_recent_video_of_a_cell_replaces_the_earlier_one() -> None:
    project = _project(per_day=2)
    old = _video("old.mp4", "GC", 1, 1, trial=1)
    new = _video("new.mp4", "GC", "Dia_1", "01", trial=1)
    other = _video("t2.mp4", "GC", 1, 1, trial=2)
    kept, superseded = tp.latest_per_cell(
        [old, new, other], project, recorded_at=_clock({"old.mp4": 10.0, "new.mp4": 20.0})
    )
    assert kept == [new, other]
    assert [(s.path, s.kept_path, s.cell) for s in superseded] == [
        ("old.mp4", "new.mp4", ("GC", "Dia_1", "1", 1))
    ]
    assert superseded[0].kept_source == "file_time"


def test_the_order_of_the_entries_never_decides() -> None:
    project = _project(per_day=2)
    old = _video("old.mp4", "GC", 1, 1, trial=1)
    new = _video("new.mp4", "GC", 1, 1, trial=1)
    clock = _clock({"old.mp4": 10.0, "new.mp4": 20.0})
    assert tp.latest_per_cell([new, old], project, recorded_at=clock)[0] == [new]


def test_a_tie_is_broken_by_the_path_never_by_the_row_order() -> None:
    project = _project(per_day=2)
    a = _video("C:/lab/a.mp4", "GC", 1, 1, trial=1)
    b = _video("C:/lab/b.mp4", "GC", 1, 1, trial=1)
    clock = _clock({"C:/lab/a.mp4": 5.0, "C:/lab/b.mp4": 5.0})
    assert tp.latest_per_cell([a, b], project, recorded_at=clock)[0] == [b]
    assert tp.latest_per_cell([b, a], project, recorded_at=clock)[0] == [b]


def test_a_video_with_no_known_time_is_the_oldest() -> None:
    project = _project(per_day=2)
    dated = _video("z.mp4", "GC", 1, 1, trial=1)
    undated = _video("zz.mp4", "GC", 1, 1, trial=1)
    kept, superseded = tp.latest_per_cell(
        [dated, undated], project, recorded_at=_clock({"z.mp4": 1.0})
    )
    assert kept == [dated]
    assert superseded[0].recorded_at is None


def test_latest_per_cell_keeps_everything_without_trials_or_without_a_cell() -> None:
    entries = [_video("a.mp4", "GC", 1, 1), _video("b.mp4", "GC", 1, 1)]
    clock = _clock({"a.mp4": 1.0, "b.mp4": 2.0})
    assert tp.latest_per_cell(entries, {}, recorded_at=clock) == (entries, [])
    designless = [{"path": "C:/a/x-1.mp4"}, {"path": "C:/b/x-1.mp4"}]
    project = _project(pattern=LAB_PATTERN)
    assert tp.latest_per_cell(designless, project, recorded_at=clock) == (designless, [])


def test_latest_per_cell_reads_the_disk_by_default(tmp_path: Path) -> None:
    """No clock given: the video's own recording time (here, its file time)."""
    import os

    older, newer = tmp_path / "GC1-1.mp4", tmp_path / "GC1-1-retake.mp4"
    for path, when in ((older, 1_700_000_000), (newer, 1_800_000_000)):
        path.write_bytes(b"")
        os.utime(path, (when, when))
    project = _project(pattern=LAB_PATTERN)
    entries = [
        _video(str(newer), "GC", 1, 1, trial=1),
        _video(str(older), "GC", 1, 1),
    ]
    kept, superseded = tp.latest_per_cell(entries, project)
    assert [e["path"] for e in kept] == [str(newer)]
    assert superseded[0].path == str(older)


def test_no_warning_is_logged_for_a_project_without_trials(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with structlog.testing.capture_logs() as logs, caplog.at_level(logging.WARNING):
        tp.trials_enabled({"project_type": "pre-recorded"})
        tp.resolve_entry_trial({"path": "a.mp4"}, {})
    assert logs == []


# --- set_trials_per_day (TASK-089 S5: the only writer of the live count) -----------------


@pytest.mark.parametrize("count", [2, 3, 10])
def test_set_trials_per_day_writes_a_count_above_one_as_an_integer(count: int) -> None:
    project: dict[str, Any] = {"num_groups": 1}
    tp.set_trials_per_day(project, count)
    assert project == {"num_groups": 1, "trials_per_day": count}
    assert tp.trials_per_day(project) == count


@pytest.mark.parametrize("count", [None, 1])
def test_set_trials_per_day_one_or_none_removes_the_key(count: int | None) -> None:
    project: dict[str, Any] = {"num_groups": 1, "trials_per_day": 3}
    tp.set_trials_per_day(project, count)
    assert project == {"num_groups": 1}


def test_set_trials_per_day_never_adds_a_key_to_a_project_without_trials() -> None:
    project: dict[str, Any] = {"num_groups": 1}
    tp.set_trials_per_day(project, 1)
    assert project == {"num_groups": 1}


@pytest.mark.parametrize("count", [0, -2, True, 2.0, "3"])
def test_set_trials_per_day_rejects_an_invalid_count(count: Any) -> None:
    project: dict[str, Any] = {"trials_per_day": 3}
    with pytest.raises(ValueError):
        tp.set_trials_per_day(project, count)
    assert project == {"trials_per_day": 3}
