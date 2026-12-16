"""Was a ``False`` from ``start_live_project_session`` already explained to the user?

``LiveCameraSessionCoordinator.start_live_project_session`` returns ``False`` in four
situations, and only one of them is a failure the caller must report:

* a genuine failure (camera missing, wrong project type, ...) -> the caller shows it;
* waiting for zone confirmation -> the zone tab already shows the pending banner;
* armed, waiting for the external trigger -> the "waiting for external signal" notice
  is already on screen;
* refused because every trial of the cell is recorded (TASK-089) -> the coordinator
  already published its own error, which names "Redo trial…".

A caller that showed its generic "Failed to start" after any of the last three would
put a second, wrong popup on top of the right message. This module is the one rule
every such caller asks; never re-derive the three probes at a call site.

Every probe compares with ``is True``: a ``MagicMock`` coordinator (tests, legacy
builds) answers a truthy mock for any attribute, which must never pass for "already
explained" and swallow a real error.
"""

from __future__ import annotations

from typing import Any

__all__ = ["live_start_was_explained"]


def live_start_was_explained(coordinator: Any) -> bool:
    """True when the last ``False`` start already told the user why (never a failure).

    Args:
        coordinator: The ``LiveCameraSessionCoordinator`` that refused, or ``None``.
    """
    if coordinator is None:
        return False
    calibration = getattr(coordinator, "live_calibration_coordinator", None)
    if getattr(calibration, "pending_zone_confirmation", False) is True:
        return True
    probe = getattr(coordinator, "has_pending_external_trigger", None)
    if callable(probe) and probe() is True:
        return True
    return getattr(coordinator, "last_start_refused", False) is True
