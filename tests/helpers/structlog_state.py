"""Undo ``configure_logging`` after the tests that run the real one."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import structlog


@contextmanager
def restored_structlog() -> Iterator[None]:
    """Put the structlog setup back on exit.

    ``configure_logging`` makes every logger keep the setup of its first use. Left
    on, a logger first used afterwards ignores any later setup, and ``capture_logs``
    in an unrelated test reads nothing.
    """
    before = structlog.get_config()
    try:
        yield
    finally:
        structlog.configure(**before)
