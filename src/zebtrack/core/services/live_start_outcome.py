"""What the LAST live start did, and whether it already told the user (TASK-089 S5).

``LiveCameraSessionCoordinator.start_live_project_session`` (and the legacy
``RecordingSessionCoordinator.start_recording``) return ``False`` for very different
reasons. Each call sets its coordinator's ``last_start_outcome`` to one
:class:`LiveStartOutcome`, on EVERY return path, after resetting it at the top:

* ``STARTED`` -- recording;
* ``DEFERRED_ZONES`` -- waiting for the zones; the call published the pending banner;
* ``ARMED_TRIGGER`` -- armed for the external trigger; the call published the notice;
* ``REFUSED_SHOWN`` -- refused before recording (a complete trial cell, unreadable
  trials, an invalid trial); the call published its own error;
* ``FAILED_SHOWN`` -- failed, and the call published its own error;
* ``FAILED_SILENT`` -- failed, and NOTHING told the user why;
* ``CANCELLED`` -- the user cancelled the recording dialog: nothing to report.

"Shown" means the call itself published the message. Without an event bus nothing
can be shown, so those outcomes become ``FAILED_SILENT``.

A caller that shows a generic "Failed to start" does so ONLY on ``FAILED_SILENT``
(:func:`caller_must_report`). Asking the coordinator's CURRENT state instead
(``pending_zone_confirmation``, an armed trigger) was wrong both ways: a deferral left
over from an earlier start made a later genuine failure look explained, and an error
the call published itself got a second popup on top.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

__all__ = ["LiveStartOutcome", "caller_must_report", "live_start_was_explained", "shown_or_silent"]


class LiveStartOutcome(StrEnum):
    """The outcome of one live start call."""

    STARTED = "started"
    DEFERRED_ZONES = "deferred_zones"
    ARMED_TRIGGER = "armed_trigger"
    REFUSED_SHOWN = "refused_shown"
    FAILED_SHOWN = "failed_shown"
    FAILED_SILENT = "failed_silent"
    CANCELLED = "cancelled"


def shown_or_silent(outcome: LiveStartOutcome, event_bus: object) -> LiveStartOutcome:
    """``outcome`` when its message could be published, else ``FAILED_SILENT``."""
    if outcome in (LiveStartOutcome.STARTED, LiveStartOutcome.CANCELLED) or event_bus is not None:
        return outcome
    return LiveStartOutcome.FAILED_SILENT


def caller_must_report(coordinator: Any) -> bool:
    """True when the last ``False`` start told the user nothing: show the generic error.

    Anything that is not a :class:`LiveStartOutcome` (no coordinator, a test double, a
    build without the attribute) counts as silent: an error is never swallowed on a
    guess.
    """
    outcome = getattr(coordinator, "last_start_outcome", None)
    if not isinstance(outcome, LiveStartOutcome):
        return True
    return outcome is LiveStartOutcome.FAILED_SILENT


def live_start_was_explained(coordinator: Any) -> bool:
    """The negation of :func:`caller_must_report` (kept for the callers' wording)."""
    return not caller_must_report(coordinator)
