#!/usr/bin/env bash
# Installs Debian packages on a GitHub-hosted Ubuntu runner, surviving slow and
# stalled mirrors.
#
#   bash .github/scripts/install_apt_packages.sh xvfb ffmpeg libavcodec-extra
#
# Environment:
#   APT_BUDGET_S          total wall-clock budget in seconds (default 1080 = 18 min).
#   APT_ATTEMPT_LIMIT_S   backstop per install attempt in seconds (default 300).
#
# Why it is shaped like this (#514, #749):
#
# - A STALLED mirror (a connection that delivers nothing) never recovers on its own.
#   apt detects that itself, per connection: Acquire::http(s)::Timeout aborts a
#   fetch that has been silent for 60 s and Acquire::Retries fetches it again.
#
# - A SLOW mirror is not stalled. #749: the nightly flakiness job ran
#   `timeout 240 apt-get install` three times against a mirror that was trickling
#   but progressing; each attempt was killed mid-download, the job failed with no
#   test run, and the alarm filed it as "flaky tests". So attempts are bounded by
#   a total BUDGET, not by a count: every completed .deb stays in
#   /var/cache/apt/archives (and partial ones resume), so each new attempt starts
#   where the last one was killed, and a slow mirror finishes within the budget.
#
# - `sudo -E` is ignored on the runner ("preserving the entire environment is not
#   supported"), so DEBIAN_FRONTEND is passed explicitly; without it a package
#   that wants to prompt blocks instead of failing.
set -uo pipefail

if [ "$#" -eq 0 ]; then
  echo "::error::install_apt_packages.sh: no packages given" >&2
  exit 2
fi

budget_s="${APT_BUDGET_S:-1080}"
attempt_limit_s="${APT_ATTEMPT_LIMIT_S:-300}"

apt_opts=(
  -o Acquire::Retries=5
  -o Acquire::http::Timeout=60
  -o Acquire::https::Timeout=60
  -o DPkg::Lock::Timeout=120
)
apt_get=(sudo DEBIAN_FRONTEND=noninteractive apt-get "${apt_opts[@]}")

clear_after_kill() {
  # A killed apt leaves its locks behind and the retry would die at once on
  # "Could not get lock". -x matches the process NAME: `pkill -f 'apt-get|dpkg'`
  # also matched its own `sudo pkill ...` command line and killed itself.
  sudo pkill -9 -x 'apt-get|dpkg' || true
  sudo rm -f /var/lib/apt/lists/lock \
             /var/cache/apt/archives/lock \
             /var/lib/dpkg/lock \
             /var/lib/dpkg/lock-frontend
  sudo DEBIAN_FRONTEND=noninteractive dpkg --configure -a || true
}

cached_debs() {
  find /var/cache/apt/archives -maxdepth 1 -name '*.deb' 2>/dev/null | wc -l
}

start=$SECONDS
updated=0
attempt=0
while :; do
  remaining=$((budget_s - (SECONDS - start)))
  if [ "$remaining" -le 0 ]; then
    break
  fi
  attempt=$((attempt + 1))
  limit=$((remaining < attempt_limit_s ? remaining : attempt_limit_s))

  if [ "$updated" -eq 0 ]; then
    if timeout --kill-after=10 "$limit" "${apt_get[@]}" update; then
      updated=1
    else
      echo "::warning::apt-get update attempt ${attempt} failed or timed out; retrying"
      clear_after_kill
      sleep 5
      continue
    fi
    remaining=$((budget_s - (SECONDS - start)))
    if [ "$remaining" -le 0 ]; then
      break
    fi
    limit=$((remaining < attempt_limit_s ? remaining : attempt_limit_s))
  fi

  if timeout --kill-after=10 "$limit" \
       "${apt_get[@]}" install -y --no-install-recommends "$@"; then
    echo "apt: installed on attempt ${attempt} after $((SECONDS - start)) s"
    exit 0
  fi

  echo "::warning::apt-get install attempt ${attempt} stopped after ${limit} s" \
       "($(cached_debs) .deb files cached so far); resuming"
  clear_after_kill
  # A failure that was not a timeout (e.g. a stale index giving 404s) needs a
  # fresh index; a timeout does not, but refreshing is cheap and harmless.
  updated=0
  sleep 5
done

echo "::error::apt could not install '$*' within ${budget_s} s (${attempt} attempts)." \
     "This is the runner's package mirror, not the code under test."
exit 1
