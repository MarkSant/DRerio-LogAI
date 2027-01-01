"""``analysis.summary_window``: the one rule for "was this summary measured under this window?".

A summary records the ``spec_hash`` of the window it was computed with, on its
video entry or aquarium output, and the unified report regenerates it when that
hash is not the current window's (ADR-011).
"""

from __future__ import annotations

from typing import Any

from zebtrack.analysis.analysis_window_service import WindowResolution
from zebtrack.analysis.summary_window import (
    SUMMARY_WINDOW_KEY,
    record_summary_window,
    summary_window_outdated,
)
from zebtrack.core.conditions import TimeReached, WindowSpec, spec_hash

OLD = WindowSpec(stop=TimeReached(clock="video", at_s=3.0))
NEW = WindowSpec(stop=TimeReached(clock="video", at_s=6.0))


def _resolution(spec: WindowSpec) -> WindowResolution:
    return WindowResolution(status="complete", spec_hash=spec_hash(spec))


def test_the_key_is_a_persistence_contract() -> None:
    assert SUMMARY_WINDOW_KEY == "summary_window"


def test_a_summary_with_a_window_records_its_hash() -> None:
    entry: dict[str, Any] = {"path": "v.mp4"}

    record_summary_window(entry, _resolution(OLD))

    assert entry == {"path": "v.mp4", SUMMARY_WINDOW_KEY: spec_hash(OLD)}


def test_a_new_window_replaces_the_recorded_hash() -> None:
    entry: dict[str, Any] = {SUMMARY_WINDOW_KEY: spec_hash(OLD)}

    record_summary_window(entry, _resolution(NEW))

    assert entry[SUMMARY_WINDOW_KEY] == spec_hash(NEW)


def test_a_summary_without_a_window_carries_no_key() -> None:
    """No window, ever: the entry is left exactly as it was."""
    entry: dict[str, Any] = {"path": "v.mp4", "parquet_files": {}}

    record_summary_window(entry, None)

    assert entry == {"path": "v.mp4", "parquet_files": {}}


def test_a_removed_window_clears_the_mark() -> None:
    entry: dict[str, Any] = {SUMMARY_WINDOW_KEY: spec_hash(OLD)}

    record_summary_window(entry, None)

    assert SUMMARY_WINDOW_KEY not in entry


def test_the_same_window_is_current() -> None:
    assert summary_window_outdated({SUMMARY_WINDOW_KEY: spec_hash(OLD)}, OLD) is False


def test_another_window_is_outdated() -> None:
    assert summary_window_outdated({SUMMARY_WINDOW_KEY: spec_hash(OLD)}, NEW) is True


def test_a_removed_window_is_outdated() -> None:
    assert summary_window_outdated({SUMMARY_WINDOW_KEY: spec_hash(OLD)}, None) is True


def test_an_unmarked_summary_of_a_windowed_project_is_outdated() -> None:
    """Written before the rule, or by a writer that does not mark: regenerated once."""
    assert summary_window_outdated({"path": "v.mp4"}, OLD) is True


def test_a_project_that_never_had_a_window_is_never_outdated() -> None:
    assert summary_window_outdated({"path": "v.mp4"}, None) is False


def test_the_hash_is_of_the_spec_not_of_its_spelling() -> None:
    """The spec stored as JSON and the model give the same hash (``spec_hash`` is canonical)."""
    reloaded = WindowSpec.model_validate(OLD.model_dump(mode="json", by_alias=True))

    assert summary_window_outdated({SUMMARY_WINDOW_KEY: spec_hash(OLD)}, reloaded) is False


def test_something_that_is_not_an_entry_is_read_as_unmarked() -> None:
    assert summary_window_outdated(None, OLD) is True
    assert summary_window_outdated(None, None) is False
