#!/usr/bin/env bash
# The api and web images of the releases the upgrade tests start from (ci.yml, jobs upgrade and upgrade-helm):
# pulled from ghcr, or built from the release's tag when they cannot be pulled. CI starts it in the background,
# while it builds this change's images.
#
#   scripts/ci-previous-images.sh <version>...
set -euo pipefail
for version in "$@"; do
  for service in api web; do
    image="ghcr.io/devleaps/tempa-community-$service:$version"
    if ! docker pull -q "$image"; then
      echo "::warning::Cannot pull $image; building it from $version."
      src="${RUNNER_TEMP:-/tmp}/src-$version"
      [ -d "$src" ] || git worktree add -q "$src" "$version"
      docker build -q -f "$src/$service/Dockerfile" --build-arg "TEMPA_VERSION=$version" -t "$image" "$src"
    fi
    # A release from before the Community names installs its images as tempa-<service>.
    docker tag "$image" "ghcr.io/devleaps/tempa-$service:$version"
  done
done
