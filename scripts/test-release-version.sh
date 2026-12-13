#!/usr/bin/env bash
# Tests for scripts/release-version.sh (TEMPA-339) against a throwaway repository with its own origin.
#
#   bash scripts/test-release-version.sh
set -euo pipefail

script="$(cd "$(dirname "$0")" && pwd)/release-version.sh"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

failures=0
expect() {
  local want=$1 got
  shift
  got=$("$@" 2>&1) || got="FAILED: $got"
  if [[ $got == "$want" ]]; then
    echo "ok   $* -> $want"
  else
    echo "FAIL $* -> '$got', want '$want'"
    failures=$((failures + 1))
  fi
}
refuses() {
  if "$@" > /dev/null 2>&1; then
    echo "FAIL $* was accepted"
    failures=$((failures + 1))
  else
    echo "ok   $* is refused"
  fi
}

git init -q --bare "$work/origin.git"
git init -q -b main "$work/repo"
cd "$work/repo"
git config user.email ci@example.com
git config user.name ci
git config commit.gpgsign false
git config tag.gpgsign false
git remote add origin "$work/origin.git"
commit() { git commit -q --allow-empty -m "$1"; }
run() { bash "$script" "$@"; }

commit "feat: one"
expect "" run base
expect "v1.0.0" run major 1
git tag v0.1.0
commit "fix: two"
git tag v0.1.1
git tag cli-v0.1.0
git tag stable-v0.1.1
commit "feat: three"
git tag v0.2.0
git push -q origin main --tags

expect "v0.2.0" run base
expect "v0.2.1" run main v0.2.1
expect "v0.2.1" run main v0.2.0
expect "v0.3.0" run main v0.3.0
expect "" run newest-line
expect "v0.1.1" run stable

# Cutting a line: from the newest release of X.Y on main, once.
expect "0.2" run cut v0.2.0
expect "0.1" run cut v0.1.1
refuses run cut v0.1.0
refuses run cut v0.9.0
refuses run cut 0.2.0

# An LTS line cut from v0.2.0, with a patch of its own.
git push -q origin 'v0.2.0^{commit}:refs/heads/release/0.2'
expect "0.2" run newest-line
expect "v0.2.0" run lts-base release/0.2
expect "v0.2.1" run lts release/0.2
git switch -q -c release/0.2 v0.2.0
commit "fix: backport"
git tag v0.2.1
git push -q origin release/0.2 v0.2.1
git switch -q main

# main ignores the line's tags and never takes a version of a line that has a branch.
commit "fix: four"
expect "v0.2.0" run base
expect "v0.3.0" run main v0.2.1
expect "v0.3.0" run main v0.3.0
expect "v0.2.2" run lts release/0.2
refuses run cut v0.2.1
git tag stable-v0.2.0 v0.2.0
git tag stable-v0.10.0 v0.2.0
expect "v0.10.0" run stable

# A release that is not on main cannot start a line.
git switch -q -c side v0.2.0
commit "feat: side"
git tag v0.4.0
git switch -q main
refuses run cut v0.4.0

git push -q origin main:refs/heads/release/0.10
expect "0.10" run newest-line

expect "v1.0.0" run major 1
refuses run major 0
refuses run major x
refuses run main 0.3.0
refuses run lts release/x
refuses run lts release/0.9
refuses run lts main

if ((failures > 0)); then
  echo "$failures failed"
  exit 1
fi
echo "all passed"
