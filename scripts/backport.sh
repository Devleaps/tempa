#!/usr/bin/env bash
# The git side of the backport bot (TEMPA-339, .github/workflows/backport.yml, docs/releases.md#backports). The
# workflow pushes the branch and opens the pull request; this script decides the lines and makes the commit.
#
#   backport.sh lines <label>...          the X.Y of every backport-X.Y label, one per line (other labels ignored)
#   backport.sh pick <sha> <X.Y> <pr>     creates backport/<pr>-to-X.Y from origin/release/X.Y and cherry-picks <sha>
#                                         onto it with -x (a merge commit against its first parent). Exit codes:
#                                           0  picked; prints the branch name
#                                           3  origin has no release/X.Y
#                                           4  origin has backport/<pr>-to-X.Y already (nothing to do)
#                                           5  the cherry-pick has conflicts (aborted; the branch is left as the line)
#
# The cherry-pick keeps the commit's author and message, Signed-off-by lines included, so scripts/check-signoff.sh
# treats the backport as it treats the commit on main; the committer is whoever runs this (the bot in CI).
set -euo pipefail

die() {
  echo "backport: $*" >&2
  exit 1
}

case "${1:-}" in
  lines)
    shift
    for label in "$@"; do
      if [[ $label =~ ^backport-([0-9]+\.[0-9]+)$ ]]; then echo "${BASH_REMATCH[1]}"; fi
    done | sort -uV
    ;;
  pick)
    sha=${2:-} line=${3:-} pr=${4:-}
    [[ $sha =~ ^[0-9a-f]{7,40}$ ]] || die "not a commit sha: '$sha'"
    [[ $line =~ ^[0-9]+\.[0-9]+$ ]] || die "not a line X.Y: '$line'"
    [[ $pr =~ ^[0-9]+$ ]] || die "not a pull request number: '$pr'"
    target="release/$line" branch="backport/$pr-to-$line"
    git ls-remote --exit-code --heads origin "$target" > /dev/null || exit 3
    if git ls-remote --exit-code --heads origin "$branch" > /dev/null; then exit 4; fi
    git cat-file -e "$sha^{commit}" 2> /dev/null || die "no commit $sha in this clone (fetch main first)"
    git fetch -q origin "+refs/heads/$target:refs/remotes/origin/$target"
    git switch -q --discard-changes -C "$branch" "origin/$target"
    # Squash merges (the only kind this repository allows) have one parent; a merge commit is picked against its first.
    pick=(-x)
    if [ "$(git rev-list --parents -n 1 "$sha" | wc -w)" -gt 2 ]; then pick+=(-m 1); fi
    if ! git cherry-pick "${pick[@]}" "$sha" > /dev/null 2>&1; then
      git cherry-pick --abort > /dev/null 2>&1 || true
      exit 5
    fi
    echo "$branch"
    ;;
  *)
    die "usage: backport.sh lines <label>... | pick <sha> <X.Y> <pr>"
    ;;
esac
