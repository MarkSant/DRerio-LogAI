"""Tests for zebtrack.runtime_check -- diagnosing the wrong interpreter at startup."""

import re
import tomllib
from pathlib import Path

import pytest

from zebtrack import runtime_check
from zebtrack.runtime_check import (
    SUPPORTED_PYTHON_MAX_EXCLUSIVE,
    SUPPORTED_PYTHON_MIN,
    missing_dependency_message,
    unsupported_python_message,
)

_PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_supported_range_matches_pyproject():
    """The constants and pyproject's ``python`` constraint must never drift apart."""
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    constraint = data["tool"]["poetry"]["dependencies"]["python"]
    match = re.fullmatch(r">=(\d+)\.(\d+),<(\d+)\.(\d+)", constraint.replace(" ", ""))
    assert match, f"unexpected python constraint shape: {constraint!r}"
    low = (int(match[1]), int(match[2]))
    high = (int(match[3]), int(match[4]))
    assert (SUPPORTED_PYTHON_MIN, SUPPORTED_PYTHON_MAX_EXCLUSIVE) == (low, high)


@pytest.mark.parametrize(
    "version",
    [
        SUPPORTED_PYTHON_MIN,
        (SUPPORTED_PYTHON_MAX_EXCLUSIVE[0], SUPPORTED_PYTHON_MAX_EXCLUSIVE[1] - 1),
    ],
)
def test_versions_inside_the_range_are_accepted(version):
    assert unsupported_python_message((*version, 9, "final", 0), "python.exe") is None


def test_the_upper_bound_itself_is_rejected_with_interpreter_and_remedy():
    """3.14 is what VS Code picked when the crash happened: the bound is exclusive."""
    message = unsupported_python_message(
        (*SUPPORTED_PYTHON_MAX_EXCLUSIVE, 0), r"C:\Python314\python.exe"
    )

    assert message is not None
    assert "Python 3.14" in message
    assert r"C:\Python314\python.exe" in message
    assert ">= 3.12 and < 3.14" in message
    assert "poetry run zebtrack" in message


def test_a_version_below_the_minimum_is_rejected():
    message = unsupported_python_message((3, 11, 4), "old-python")

    assert message is not None
    assert "Python 3.11" in message
    assert "old-python" in message


def test_defaults_read_the_running_interpreter(monkeypatch):
    monkeypatch.setattr(runtime_check.sys, "version_info", (3, 99, 0))
    monkeypatch.setattr(runtime_check.sys, "executable", "the-running-python")

    message = unsupported_python_message()

    assert message is not None
    assert "Python 3.99" in message
    assert "the-running-python" in message


def test_missing_dependency_names_the_module_and_the_interpreter():
    exc = ModuleNotFoundError("No module named 'shapely'", name="shapely")

    message = missing_dependency_message(exc, r"C:\Python314\python.exe")

    assert "'shapely'" in message
    assert r"C:\Python314\python.exe" in message
    assert "poetry run zebtrack" in message
    assert "poetry install" in message


def test_missing_dependency_without_a_name_falls_back_to_the_text(monkeypatch):
    monkeypatch.setattr(runtime_check.sys, "executable", "the-running-python")
    exc = ModuleNotFoundError("cannot find something")

    message = missing_dependency_message(exc)

    assert "'cannot find something'" in message
    assert "the-running-python" in message
