#!/usr/bin/env bash
# Waits for work a CI job started in the background (ci.yml). Each background step writes its exit status to
# $RUNNER_TEMP/<name> when it ends and its output to $RUNNER_TEMP/<name>.log. This prints each log and fails when
# one of them failed or did not end within the timeout.
#
#   scripts/ci-wait.sh <name>...        CI_WAIT_SECONDS (default 600) per name
set -euo pipefail
dir=${RUNNER_TEMP:?RUNNER_TEMP is not set}
timeout=${CI_WAIT_SECONDS:-600}
status=0
for name in "$@"; do
  waited=0
  until [ -s "$dir/$name" ] || [ "$waited" -ge "$timeout" ]; do
    sleep 1
    waited=$((waited + 1))
  done
  echo "::group::$name (waited ${waited}s)"
  [ -f "$dir/$name.log" ] && cat "$dir/$name.log"
  echo "::endgroup::"
  if [ ! -s "$dir/$name" ]; then
    echo "::error::$name did not end within ${timeout}s."
    status=1
  elif [ "$(cat "$dir/$name")" != 0 ]; then
    echo "::error::$name failed (exit $(cat "$dir/$name"))."
    status=1
  fi
done
exit "$status"
