#!/usr/bin/env bash
# Every commit in <base>..<head> carries a `Signed-off-by:` trailer with its author's e-mail address, which is how a
# contributor agrees to the DCO and the contribution terms in CONTRIBUTING.md (TEMPA-311). Merge commits are
# skipped. Prints each commit without one and how to fix it, and exits 1 when there is any.
#
#   scripts/check-signoff.sh origin/main HEAD [repository directory, default .]
set -euo pipefail

if [[ $# -lt 2 || $# -gt 3 ]]; then
  echo "usage: $0 <base> <head> [dir]" >&2
  exit 2
fi
base=$1 head=$2 dir=${3:-.}

missing=0
while read -r sha; do
  [[ -z $sha ]] && continue
  email=$(git -C "$dir" log -1 --format='%ae' "$sha")
  # The trailers' values, one per line, such as "Jane Doe <jane@example.com>".
  signoffs=$(git -C "$dir" log -1 --format='%(trailers:key=Signed-off-by,valueonly,unfold)' "$sha")
  if grep -qiF "<${email}>" <<<"$signoffs"; then
    continue
  fi
  missing=$((missing + 1))
  echo "::error::Commit $(git -C "$dir" log -1 --format='%h %s' "$sha") has no 'Signed-off-by:' line for its author <${email}>."
done < <(git -C "$dir" rev-list --no-merges "${base}..${head}")

if ((missing > 0)); then
  cat <<EOF

$missing commit(s) are not signed off. Signing off certifies the Developer Certificate of Origin 1.1 and agrees to
the contribution terms in CONTRIBUTING.md. The sign-off must use the same e-mail address as the commit's author.

To fix it, sign off every commit of this pull request and force-push:

  git rebase --signoff origin/main
  git push --force-with-lease

and sign off new commits with:

  git commit -s
EOF
  exit 1
fi
echo "Every commit in ${base}..${head} is signed off by its author."
