#!/usr/bin/env bash
# Tests for scripts/release-editions.sh (TEMPA-348) against throwaway trees with and without the modules.
#
#   bash scripts/test-release-editions.sh
set -euo pipefail

script="$(cd "$(dirname "$0")" && pwd)/release-editions.sh"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

failures=0
expect() {
  local want=$1 got
  shift
  got=$("$@" 2>&1 | tr '\n' ' ') || got="FAILED: $got"
  got=${got% }
  if [[ $got == "$want" ]]; then
    echo "ok   ${*: -2} -> $want"
  else
    echo "FAIL ${*: -2} -> '$got', want '$want'"
    failures=$((failures + 1))
  fi
}

module() { mkdir -p "$work/$1/modules/$2" && touch "$work/$1/modules/$2/pyproject.toml"; }

# The public core: no modules/.
mkdir -p "$work/core"
expect '[{"name":"community","modules":"","cache":"-community","alias":false}]' bash "$script" matrix "$work/core"
expect "tempa-community" bash "$script" images "$work/core"

# The core with the evidence module (an enterprise build).
module enterprise evidence
expect "tempa-community tempa-enterprise" bash "$script" images "$work/enterprise"

# The monorepo and the cloud build: every module.
module all evidence
module all cloud
expect '[{"name":"community","modules":"","cache":"-community","alias":false},{"name":"enterprise","modules":"evidence","cache":"-enterprise","alias":false},{"name":"cloud","modules":"all","cache":"","alias":true}]' bash "$script" matrix "$work/all"
expect "tempa-community tempa-enterprise tempa-cloud tempa" bash "$script" images "$work/all"

# The cloud module alone is not a cloud build: Cloud needs the enterprise modules too.
module cloud-only cloud
expect "tempa-community" bash "$script" images "$work/cloud-only"

# A folder without a package is not a module.
mkdir -p "$work/empty/modules/evidence"
expect "tempa-community" bash "$script" images "$work/empty"

if bash "$script" nonsense > /dev/null 2>&1; then
  echo "FAIL an unknown mode was accepted"
  failures=$((failures + 1))
fi

# The JSON is valid and the release matrix can read it.
if command -v jq > /dev/null; then
  expect "community enterprise cloud" jq -r '.[].name' <(bash "$script" matrix "$work/all")
fi

if ((failures > 0)); then
  echo "$failures failed"
  exit 1
fi
echo "all passed"
