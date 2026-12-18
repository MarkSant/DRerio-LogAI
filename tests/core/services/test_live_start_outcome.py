"""``live_start_outcome``: a False live start is explained only by its own call (S5)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from zebtrack.core.services.live_start_outcome import (
    LiveStartOutcome,
    caller_must_report,
    live_start_was_explained,
    shown_or_silent,
)

EXPLAINED = (
    LiveStartOutcome.DEFERRED_ZONES,
    LiveStartOutcome.ARMED_TRIGGER,
    LiveStartOutcome.REFUSED_SHOWN,
    LiveStartOutcome.FAILED_SHOWN,
    LiveStartOutcome.CANCELLED,
    LiveStartOutcome.STARTED,
)


@pytest.mark.parametrize("outcome", EXPLAINED)
def test_an_outcome_the_call_showed_is_explained(outcome: LiveStartOutcome) -> None:
    coordinator = SimpleNamespace(last_start_outcome=outcome)
    assert live_start_was_explained(coordinator) is True
    assert caller_must_report(coordinator) is False


def test_a_silent_failure_must_be_reported() -> None:
    coordinator = SimpleNamespace(last_start_outcome=LiveStartOutcome.FAILED_SILENT)
    assert caller_must_report(coordinator) is True
    assert live_start_was_explained(coordinator) is False


def test_the_coordinators_current_state_is_not_an_explanation() -> None:
    # Round 1, item 4: a deferral left over from an EARLIER start (zones still
    # pending, a trigger still armed) must not hide this call's silent failure.
    coordinator = SimpleNamespace(
        last_start_outcome=LiveStartOutcome.FAILED_SILENT,
        live_calibration_coordinator=SimpleNamespace(pending_zone_confirmation=True),
        has_pending_external_trigger=lambda: True,
        last_start_refused=True,
    )
    assert caller_must_report(coordinator) is True


@pytest.mark.parametrize(
    "coordinator",
    [None, SimpleNamespace(), MagicMock(), SimpleNamespace(last_start_outcome="refused_shown")],
    ids=["none", "no_attribute", "mock", "plain_string"],
)
def test_anything_but_an_outcome_is_reported(coordinator: object) -> None:
    assert caller_must_report(coordinator) is True


@pytest.mark.parametrize(
    "outcome",
    [
        LiveStartOutcome.DEFERRED_ZONES,
        LiveStartOutcome.ARMED_TRIGGER,
        LiveStartOutcome.REFUSED_SHOWN,
        LiveStartOutcome.FAILED_SHOWN,
    ],
)
def test_without_an_event_bus_nothing_was_shown(outcome: LiveStartOutcome) -> None:
    assert shown_or_silent(outcome, None) is LiveStartOutcome.FAILED_SILENT
    assert shown_or_silent(outcome, object()) is outcome


@pytest.mark.parametrize("outcome", [LiveStartOutcome.STARTED, LiveStartOutcome.CANCELLED])
def test_started_and_cancelled_need_no_bus(outcome: LiveStartOutcome) -> None:
    assert shown_or_silent(outcome, None) is outcome
