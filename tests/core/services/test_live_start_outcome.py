"""``live_start_outcome``: which ``False`` live starts the user already sees explained."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from zebtrack.core.services.live_start_outcome import live_start_was_explained


def _coordinator(*, zones: bool = False, trigger: bool = False, refused: bool = False):
    return SimpleNamespace(
        live_calibration_coordinator=SimpleNamespace(pending_zone_confirmation=zones),
        has_pending_external_trigger=lambda: trigger,
        last_start_refused=refused,
    )


def test_a_genuine_failure_is_not_explained():
    assert live_start_was_explained(_coordinator()) is False


@pytest.mark.parametrize(
    "state",
    [{"zones": True}, {"trigger": True}, {"refused": True}],
    ids=["waiting_for_zones", "armed_for_trigger", "complete_trial_cell"],
)
def test_each_deferral_or_refusal_is_explained(state):
    assert live_start_was_explained(_coordinator(**state)) is True


def test_no_coordinator_is_not_explained():
    assert live_start_was_explained(None) is False


def test_a_coordinator_without_the_probes_is_not_explained():
    assert live_start_was_explained(SimpleNamespace()) is False


def test_a_mock_coordinator_never_swallows_an_error():
    """Truthy mocks are not ``True``: a mock must not pass as "already explained"."""
    assert live_start_was_explained(MagicMock()) is False
