"""The first tag of a row of the Zones video selector tree: what kind of row it is.

A video row carries its path as its first tag; every other row carries a structural
word (``("subject", group, day, subject)``). Three places must agree on which words
are NOT videos — the double-click / "Load frame" guard, the path reader and the
right-click router — so the words live here once.
"""

from __future__ import annotations

#: Rows that own a "Delete …" context menu (they map to a project delete event).
HIERARCHY_TAGS: frozenset[str] = frozenset({"group", "day", "subject"})

#: The Trial row (``("trial", group, day, subject, "<n>")``): a structural row like the
#: others, but with no delete menu (a single trial cannot be removed from the project).
TRIAL_TAG = "trial"

#: Every structural row: none of them is a video, whatever its tags say.
NON_VIDEO_TAGS: frozenset[str] = HIERARCHY_TAGS | {TRIAL_TAG}
