#!/usr/bin/env bash
# The versions the release workflows use (TEMPA-339, docs/releases.md), from the tags in this clone and the
# release branches on origin. Needs the full history and every tag (actions/checkout with fetch-depth: 0).
#
#   release-version.sh base              the newest vX.Y.Z on HEAD's history: main's last release (empty if none)
#   release-version.sh main <proposed>   <proposed> (from the commits), moved on while it is taken: to the next minor
#                                        when release/X.Y exists (that line's patches are its own), else the next patch
#   release-version.sh major <N>         vN.0.0 (TEMPA-347: the jump to 1.0.0); refused unless N is above every release
#   release-version.sh lts-base <branch> the newest vX.Y.Z of release/X.Y's line
#   release-version.sh lts <branch>      the next patch on release/X.Y
#   release-version.sh newest-line       the newest release/X.Y branch on origin, as X.Y (empty if none)
#   release-version.sh stable            the release the stable channel is on: the newest stable-vX.Y.Z tag, as vX.Y.Z
#                                        (empty if none; promote-stable.yml moves it)
#   release-version.sh cut <vX.Y.Z>      X.Y, when release/X.Y may start at <vX.Y.Z>: the tag is on origin/main, it is
#                                        the newest release of X.Y, and origin has no release/X.Y yet (cut-release-branch.yml)
#
# Release-branch tags are never on main's history, so `base` ignores them, and main never takes a version of a line
# that has a release branch: the two never compete for a tag.
set -euo pipefail

semver='^v[0-9]+\.[0-9]+\.[0-9]+$'

die() {
  echo "release-version: $*" >&2
  exit 1
}

newest() { { grep -E "$semver" || true; } | sort -V | tail -n 1; }

parse() {
  [[ $1 =~ ^v([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || die "not a version vX.Y.Z: $1"
  major=${BASH_REMATCH[1]} minor=${BASH_REMATCH[2]} patch=${BASH_REMATCH[3]}
}

line_of() {
  [[ $1 =~ ^release/([0-9]+\.[0-9]+)$ ]] || die "not a release branch release/X.Y: $1"
  echo "${BASH_REMATCH[1]}"
}

tag_exists() { git rev-parse -q --verify "refs/tags/$1" > /dev/null; }

branch_exists() { git ls-remote --exit-code --heads origin "release/$1" > /dev/null 2>&1; }

lines() { git ls-remote --heads origin 'release/*' | sed -nE 's#.*refs/heads/release/([0-9]+\.[0-9]+)$#\1#p'; }

case "${1:-}" in
  base)
    git tag --merged HEAD --list 'v*' | newest
    ;;
  main)
    parse "${2:-}"
    while branch_exists "$major.$minor" || tag_exists "v$major.$minor.$patch"; do
      if branch_exists "$major.$minor"; then
        minor=$((minor + 1)) patch=0
      else
        patch=$((patch + 1))
      fi
    done
    echo "v$major.$minor.$patch"
    ;;
  major)
    [[ ${2:-} =~ ^[0-9]+$ ]] || die "the major version is a number, not '${2:-}'"
    current=$(git tag --list 'v*' | newest)
    if [[ -n $current ]]; then
      parse "$current"
      (($2 > major)) || die "v$2.0.0 is not above the newest release $current"
    fi
    echo "v$2.0.0"
    ;;
  lts-base)
    line=$(line_of "${2:-}")
    git tag --list "v$line.*" | newest
    ;;
  lts)
    line=$(line_of "${2:-}")
    previous=$(git tag --list "v$line.*" | newest)
    [[ -n $previous ]] || die "no v$line.* release yet: cut release/$line from one (cut-release-branch.yml)"
    parse "$previous"
    echo "v$major.$minor.$((patch + 1))"
    ;;
  newest-line)
    lines | sort -V | tail -n 1
    ;;
  stable)
    git tag --list 'stable-v*' | sed 's/^stable-//' | newest
    ;;
  cut)
    parse "${2:-}"
    line="$major.$minor"
    tag_exists "$2" || die "no tag $2"
    git merge-base --is-ancestor "$2^{commit}" origin/main || die "$2 is not on main"
    newest_of_line=$(git tag --list "v$line.*" | newest)
    [[ $newest_of_line == "$2" ]] || die "$newest_of_line is the newest release of $line: cut the line from it, not from $2"
    ! branch_exists "$line" || die "release/$line exists already"
    echo "$line"
    ;;
  *)
    die "usage: release-version.sh base | main <vX.Y.Z> | major <N> | lts-base <release/X.Y> | lts <release/X.Y> | newest-line | stable | cut <vX.Y.Z>"
    ;;
esac
