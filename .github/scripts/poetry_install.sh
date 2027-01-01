#!/usr/bin/env bash
# Runs `poetry install --no-interaction` and tries again when the network drops it.
#
#   bash .github/scripts/poetry_install.sh [more poetry install arguments]
#
# Environment:
#   POETRY_INSTALL_ATTEMPTS   attempts in all (default 3).
#   POETRY_INSTALL_PAUSE_S    pause before each new attempt, in seconds (default 30).
#
# Why (#760): run 408 (2026-12-31) lost its Flakiness job to one broken connection
# to PyPI -- BrokenPipeError while a wheel was downloading, 147 packages in. No test
# ran and the night went red over something that says nothing about the code.
#
# Trying again is safe: `poetry install` skips what is already installed and
# reconciles the rest, so a new attempt only fetches what the dropped one did not.
# A real error (a lock file out of date, a package that cannot be resolved) fails
# the same way on every attempt, so the step still fails on it, only a minute later.
set -uo pipefail

attempts="${POETRY_INSTALL_ATTEMPTS:-3}"
pause_s="${POETRY_INSTALL_PAUSE_S:-30}"

if ! [[ "$attempts" =~ ^[1-9][0-9]*$ ]]; then
  echo "::error::poetry_install.sh: POETRY_INSTALL_ATTEMPTS must be a positive integer, got '$attempts'" >&2
  exit 2
fi

status=1
for ((attempt = 1; attempt <= attempts; attempt++)); do
  poetry install --no-interaction "$@"
  status=$?
  if [ "$status" -eq 0 ]; then
    exit 0
  fi
  if [ "$attempt" -lt "$attempts" ]; then
    echo "::warning::poetry install failed (exit $status), attempt $attempt of $attempts; trying again in ${pause_s}s"
    sleep "$pause_s"
  fi
done

echo "::error::poetry install failed $attempts times; the last exit was $status" >&2
exit "$status"
