#!/usr/bin/env bash
# Tests for scripts/backport.sh (TEMPA-339) against a throwaway repository with its own origin: the labels, a clean
# cherry-pick that keeps its author and sign-off (checked with scripts/check-signoff.sh), a conflict, a merge commit,
# a missing line and a backport that exists already.
#
#   bash scripts/test-backport.sh
set -euo pipefail

scripts="$(cd "$(dirname "$0")" && pwd)"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

failures=0
pass() { echo "ok   $*"; }
fail() {
  echo "FAIL $*"
  failures=$((failures + 1))
}
expect() {
  local want=$1 got
  shift
  got=$("$@" 2>&1) || got="FAILED: $got"
  if [[ $got == "$want" ]]; then pass "$* -> $(tr '\n' ' ' <<< "$want")"; else fail "$* -> '$got', want '$want'"; fi
}
exits() {
  local want=$1 got=0
  shift
  "$@" > /dev/null 2>&1 || got=$?
  if [[ $got == "$want" ]]; then pass "$* exits $want"; else fail "$* exits $got, want $want"; fi
}
run() { bash "$scripts/backport.sh" "$@"; }
signed_off() { bash "$scripts/check-signoff.sh" "$1" "$2" > /dev/null 2>&1; }

setup_git() {
  git config user.email "$1"
  git config user.name "$2"
  git config commit.gpgsign false
  git config tag.gpgsign false
}

# The labels of a pull request.
expect $'0.2\n1.10' run lines bug backport-1.10 backport-0.2 backport-x backport-0.2 backport-0.2.1 enhancement
expect "" run lines bug

# Upstream: main with a release v0.1.0, its line release/0.1 with a fix of its own.
git init -q --bare "$work/origin.git"
git init -q -b main "$work/upstream"
cd "$work/upstream"
setup_git maintainer@example.com Maintainer
git remote add origin "$work/origin.git"
printf 'one\n' > a.txt
printf 'b\n' > b.txt
git add a.txt b.txt
git commit -q -m "feat: start"
git tag v0.1.0
git push -q origin main v0.1.0
git switch -q -c release/0.1
printf 'b on the line\n' > b.txt
git commit -q -am "fix: only on the line"
git push -q origin release/0.1
git switch -q main

# A squash merge as GitHub makes it: the author's sign-off and an agent's co-author trailer in the message.
printf 'one, fixed\n' > a.txt
git -c user.name="Jane Doe" -c user.email=jane@example.com commit -q -a -m "fix(api): a real fix (#10)

* fix(api): a real fix

Signed-off-by: Jane Doe <jane@example.com>
Co-Authored-By: Claude <noreply@anthropic.com>"
squash=$(git rev-parse HEAD)

# One that conflicts with the line's own fix.
printf 'b on main\n' > b.txt
git -c user.name="Jane Doe" -c user.email=jane@example.com commit -q -a -m "fix: b on main (#11)

Signed-off-by: Jane Doe <jane@example.com>"
conflict=$(git rev-parse HEAD)

# One without a sign-off (the internal repository's history has those).
printf 'c\n' > c.txt
git add c.txt
git -c user.name="Sam Roe" -c user.email=sam@example.com commit -q -m "fix: unsigned (#12)"
unsigned=$(git rev-parse HEAD)

# A merge commit, which this repository does not make but the bot still handles.
git switch -q -c side
printf 'd\n' > d.txt
git add d.txt
git commit -q -m "feat: d"
git switch -q main
git merge -q --no-ff -m "Merge pull request #13 from side" side
merge=$(git rev-parse HEAD)
git push -q origin main

# The bot: a clone of main, as the workflow checks it out.
git clone -q "$work/origin.git" "$work/bot"
cd "$work/bot"
setup_git 41898282+github-actions[bot]@users.noreply.github.com "github-actions[bot]"

expect "backport/10-to-0.1" run pick "$squash" 0.1 10
if [[ $(git log -1 --format='%an <%ae>') == "Jane Doe <jane@example.com>" ]]; then
  pass "the backport keeps the author"
else
  fail "the backport's author is $(git log -1 --format='%an <%ae>')"
fi
if git log -1 --format=%B | grep -qF "(cherry picked from commit $squash)"; then
  pass "the backport names the commit it picked"
else
  fail "no '(cherry picked from commit $squash)' in the message"
fi
if signed_off origin/release/0.1 HEAD; then pass "the backport passes the sign-off check"; else fail "the backport fails the sign-off check"; fi
if [[ $(cat a.txt) == "one, fixed" && $(cat b.txt) == "b on the line" ]]; then
  pass "the backport has the fix and keeps the line's own"
else
  fail "the backport's tree is wrong"
fi
git push -q origin backport/10-to-0.1
exits 4 run pick "$squash" 0.1 10

exits 5 run pick "$conflict" 0.1 11
if [[ -z $(git status --porcelain) ]] && ! git rev-parse -q --verify CHERRY_PICK_HEAD > /dev/null; then
  pass "a conflict leaves no cherry-pick in progress"
else
  fail "a conflict left the clone dirty"
fi

expect "backport/12-to-0.1" run pick "$unsigned" 0.1 12
if signed_off origin/release/0.1 HEAD; then
  fail "a commit without a sign-off passed the sign-off check after the backport"
else
  pass "the bot adds no sign-off of its own"
fi

expect "backport/13-to-0.1" run pick "$merge" 0.1 13
if [[ -f d.txt && ! -f c.txt ]]; then pass "a merge commit is picked against its first parent"; else fail "the merge commit's backport is wrong"; fi

exits 3 run pick "$squash" 0.9 14
exits 1 run pick nonsense 0.1 15
exits 1 run pick "$squash" 0.1.1 15
exits 1 run pick "$squash" 0.1 x
exits 1 run pick 0123456789abcdef0123456789abcdef01234567 0.1 15
exits 1 run nonsense

if ((failures > 0)); then
  echo "$failures failed"
  exit 1
fi
echo "all passed"
