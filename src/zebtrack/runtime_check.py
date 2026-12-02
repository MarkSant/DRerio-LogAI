"""Diagnose the one startup failure no log line explains: the wrong interpreter.

``pyproject.toml`` pins ``python = ">=3.12,<3.14"`` and every dependency lives
in the project's ``.venv``. Starting the app with any other interpreter -- the
system Python a VS Code launch configuration picked, a bare ``py -m zebtrack``
-- gets surprisingly far, because a system Python often carries a few of the
same packages (structlog, pydantic, numpy, torch). It then dies on the first
dependency only the venv has (``shapely``, ``punq``), deep inside the import
block, and the user saw "A fatal error occurred" with nothing pointing at the
interpreter.

Stdlib only, on purpose: this module must import under an interpreter that has
none of the project's dependencies.

The messages are deliberately untranslated, like the configuration dialogs in
``core/app_runner.py``: the version check runs before ``i18n.install()``, and a
missing package can surface before or after it.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

# Must match ``[tool.poetry.dependencies] python`` in pyproject.toml; a test
# reads that constraint and fails when the two drift apart.
SUPPORTED_PYTHON_MIN: tuple[int, int] = (3, 12)
SUPPORTED_PYTHON_MAX_EXCLUSIVE: tuple[int, int] = (3, 14)

_REMEDY = (
    "Start it with the project's own environment instead:\n\n"
    "    poetry run zebtrack\n\n"
    "In VS Code, pick the interpreter in .venv (Python: Select Interpreter)."
)


def _format_version(version: Sequence[int]) -> str:
    return ".".join(str(part) for part in version)


def _supported_range() -> str:
    low = _format_version(SUPPORTED_PYTHON_MIN)
    high = _format_version(SUPPORTED_PYTHON_MAX_EXCLUSIVE)
    return f">= {low} and < {high}"


def unsupported_python_message(
    version_info: Sequence[int | str] | None = None,
    executable: str | None = None,
) -> str | None:
    """Return the message for an interpreter outside the supported range, else None."""
    raw = version_info if version_info is not None else sys.version_info
    version = (int(raw[0]), int(raw[1]))
    if SUPPORTED_PYTHON_MIN <= version < SUPPORTED_PYTHON_MAX_EXCLUSIVE:
        return None
    interpreter = executable if executable is not None else sys.executable
    return (
        f"DRerio LogAI needs Python {_supported_range()}, but it was started with "
        f"Python {_format_version(version)}:\n\n    {interpreter}\n\n{_REMEDY}"
    )


def missing_dependency_message(
    exc: ModuleNotFoundError,
    executable: str | None = None,
) -> str:
    """Return the message for a dependency the running interpreter does not have."""
    interpreter = executable if executable is not None else sys.executable
    module = exc.name or str(exc)
    return (
        f"The package '{module}' is not installed for the Python that started "
        f"DRerio LogAI:\n\n    {interpreter}\n\n"
        "This almost always means the app was started outside its virtual "
        f"environment.\n\n{_REMEDY}\n\n"
        "If it already runs from .venv, reinstall the dependencies:\n\n"
        "    poetry install"
    )
