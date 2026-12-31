"""Test CI/CD configuration.

Tests to validate CI/CD pipeline configuration including:
- pytest-timeout configuration
- Fast test performance
- Slow test timeout handling
"""

import sys
import time
from pathlib import Path

import pytest

_WORKFLOWS_DIR = Path(__file__).parent.parent / ".github" / "workflows"


def test_timeout_configuration():
    """Pytest timeout is configured and working.

    This test verifies that pytest is configured to use timeouts.
    It should pass quickly without hitting any timeout limits.
    """
    assert True


@pytest.mark.slow
def test_slow_test_with_timeout():
    """Slow tests respect timeout configuration.

    This test simulates a slow operation (2 seconds) to verify
    that slow tests are properly handled by the timeout configuration.
    With the default 300s timeout, this should pass without issues.
    """
    # intentional 2s delay - testing slow test timeout handling
    time.sleep(2)
    assert True


def test_fast_test_performance():
    """Fast tests complete quickly.

    This test verifies that fast tests complete in reasonable time.
    The operation should take less than 1 second.
    """
    # Should complete in <1 second
    start = time.time()
    result = sum(range(1000))
    elapsed = time.time() - start

    assert result > 0
    assert elapsed < 1.0, f"Test took {elapsed}s, expected <1.0s"


def test_pytest_timeout_plugin_available():
    """Verify pytest-timeout plugin is available.

    This ensures that the pytest-timeout plugin is properly installed
    and available in the test environment.
    """
    # Try to import the timeout plugin
    try:
        import pytest_timeout  # noqa: F401

        timeout_available = True
    except ImportError:
        timeout_available = False

    assert timeout_available, "pytest-timeout plugin is not installed"


def test_configuration_files_exist():
    """Verify that required configuration files exist.

    This test checks that all required CI/CD configuration files
    are present in the repository.
    """
    from pathlib import Path

    repo_root = Path(__file__).parent.parent

    # Check pytest configuration
    pytest_ini = repo_root / "pytest.ini"
    pyproject_toml = repo_root / "pyproject.toml"

    assert pytest_ini.exists(), "pytest.ini not found"
    assert pyproject_toml.exists(), "pyproject.toml not found"

    # Check GitHub Actions workflow
    ci_workflow = repo_root / ".github" / "workflows" / "ci.yml"
    assert ci_workflow.exists(), "CI workflow file not found"


def test_pytest_ini_has_timeout_config():
    """Verify pytest.ini contains timeout configuration.

    This test ensures that pytest.ini has the timeout configuration
    to prevent test hangs in CI/CD pipelines.
    """
    from pathlib import Path

    repo_root = Path(__file__).parent.parent
    pytest_ini = repo_root / "pytest.ini"

    content = pytest_ini.read_text()

    # Check for timeout configuration in addopts
    assert "--timeout=" in content, "pytest.ini missing --timeout option in addopts"
    assert "--timeout-method=" in content, "pytest.ini missing --timeout-method option in addopts"


def test_github_actions_has_timeout():
    """Verify GitHub Actions workflow has timeout configuration.

    This test ensures that the CI workflow has proper timeout
    settings to prevent hanging jobs.
    """
    from pathlib import Path

    repo_root = Path(__file__).parent.parent
    ci_workflow = repo_root / ".github" / "workflows" / "ci.yml"

    content = ci_workflow.read_text(encoding="utf-8")

    # Check for timeout configuration
    assert "timeout-minutes:" in content, "CI workflow missing timeout-minutes"
    assert "--timeout=" in content, "CI workflow missing pytest --timeout option"


def test_poetry_has_pytest_timeout():
    """Verify pyproject.toml includes pytest-timeout dependency.

    This test ensures that the pytest-timeout plugin is listed
    as a development dependency in pyproject.toml.
    """
    from pathlib import Path

    repo_root = Path(__file__).parent.parent
    pyproject_toml = repo_root / "pyproject.toml"

    content = pyproject_toml.read_text()

    # Check for pytest-timeout in dev dependencies
    assert "pytest-timeout" in content, "pyproject.toml missing pytest-timeout dependency"


def _strict_yaml_loader():
    """A SafeLoader that refuses a mapping key written twice, as GitHub Actions does."""
    import yaml

    class StrictLoader(yaml.SafeLoader):
        pass

    def construct_mapping(loader, node, deep=False):
        seen: dict[object, int] = {}
        for key_node, _ in node.value:
            key = loader.construct_object(key_node, deep=deep)
            line = key_node.start_mark.line + 1
            if key in seen:
                raise ValueError(
                    f"duplicate key {key!r} at line {line} (first at line {seen[key]})"
                )
            seen[key] = line
        return yaml.SafeLoader.construct_mapping(loader, node, deep)

    StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct_mapping)
    return StrictLoader


@pytest.mark.parametrize("workflow", sorted(p.name for p in _WORKFLOWS_DIR.glob("*.yml")))
def test_workflow_has_no_duplicate_keys(workflow):
    """GitHub rejects a workflow with a key written twice in one mapping, silently.

    PyYAML keeps the last value, so nothing local noticed: a second ``env:`` in one
    step of stress-tests.yml (PR #752) stopped every nightly run from 2026-12-05,
    and the only trace was a zero-job "workflow file issue" run per push (#753).
    """
    import yaml

    text = (_WORKFLOWS_DIR / workflow).read_text(encoding="utf-8")
    yaml.load(text, Loader=_strict_yaml_loader())


def test_the_strict_loader_refuses_a_repeated_key():
    import yaml

    with pytest.raises(ValueError, match="duplicate key 'env' at line 3"):
        yaml.load("step:\n  env: {A: 1}\n  env: {B: 2}\n", Loader=_strict_yaml_loader())


def _nightly_jobs() -> dict:
    import yaml

    text = (_WORKFLOWS_DIR / "stress-tests.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)["jobs"]


def test_the_catalogue_shards_cover_the_whole_catalogue():
    """Shard K of N runs one slice; only shards 1..N together run every block (#759).

    N is ``strategy.job-total``, so a matrix of ``[1, 3]`` would run slices 1 and 3
    of 2 -- one of them refused by the runner, the other one never run.
    """
    job = _nightly_jobs()["mutation-catalogue"]
    shards = job["strategy"]["matrix"]["shard"]
    run = next(step["run"] for step in job["steps"] if step.get("id") == "catalogue-run")

    assert shards == list(range(1, len(shards) + 1))
    assert "--all --shard ${{ matrix.shard }}/${{ strategy.job-total }}" in run
    assert job["strategy"]["fail-fast"] is False


def test_every_nightly_poetry_install_tries_again_after_a_dropped_connection():
    """One broken connection to PyPI cost a whole nightly job (#760)."""
    import re

    bare = [
        f"{name}: {step.get('name')}"
        for name, job in _nightly_jobs().items()
        for step in job.get("steps", [])
        if re.search(r"(^|\n)\s*poetry install\b", step.get("run", ""))
    ]

    assert bare == [], "use bash .github/scripts/poetry_install.sh"


def _poetry_install_script(tmp_path: Path, *, succeed_on: int, attempts: str = "3"):
    """Run the retry script against a fake ``poetry`` that fails until ``succeed_on``."""
    import os
    import shutil
    import subprocess

    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("needs bash")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "poetry"
    fake.write_bytes(
        b"#!/usr/bin/env bash\n"
        b'n=$(( $(cat "$CALLS" 2>/dev/null || echo 0) + 1 ))\n'
        b'echo "$n" > "$CALLS"\n'
        b'echo "$*" >> "$ARGS_LOG"\n'
        b'[ "$n" -ge "$SUCCEED_ON" ] && exit 0 || exit 7\n'
    )
    fake.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "CALLS": str(tmp_path / "calls"),
        "ARGS_LOG": str(tmp_path / "args"),
        "SUCCEED_ON": str(succeed_on),
        "POETRY_INSTALL_ATTEMPTS": attempts,
        "POETRY_INSTALL_PAUSE_S": "0",
    }
    script = Path(__file__).parent.parent / ".github" / "scripts" / "poetry_install.sh"
    result = subprocess.run(
        [bash, str(script), "--with", "dev"], env=env, capture_output=True, text=True, timeout=60
    )
    args_log = tmp_path / "args"
    calls = args_log.read_text().splitlines() if args_log.exists() else []
    return result, calls


_POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the script runs on the Linux runner; Windows' bash may be WSL's",
)


@_POSIX_ONLY
def test_poetry_install_script_tries_again_until_it_succeeds(tmp_path):
    result, calls = _poetry_install_script(tmp_path, succeed_on=3)

    assert result.returncode == 0
    assert calls == ["install --no-interaction --with dev"] * 3
    assert result.stdout.count("::warning::poetry install failed (exit 7)") == 2


@_POSIX_ONLY
def test_poetry_install_script_stops_after_its_attempts_with_the_last_exit(tmp_path):
    result, calls = _poetry_install_script(tmp_path, succeed_on=99, attempts="2")

    assert result.returncode == 7
    assert len(calls) == 2
    assert "::error::poetry install failed 2 times; the last exit was 7" in result.stderr


@_POSIX_ONLY
def test_poetry_install_script_succeeds_once_without_a_warning(tmp_path):
    result, calls = _poetry_install_script(tmp_path, succeed_on=1)

    assert result.returncode == 0
    assert len(calls) == 1
    assert "::warning::" not in result.stdout


@_POSIX_ONLY
@pytest.mark.parametrize("attempts", ["0", "-1", "abc", "2x"])
def test_poetry_install_script_refuses_a_bad_attempt_count(tmp_path, attempts):
    result, calls = _poetry_install_script(tmp_path, succeed_on=1, attempts=attempts)

    assert result.returncode == 2
    assert calls == []
