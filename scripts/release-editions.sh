#!/usr/bin/env bash
# The image editions a checkout releases (TEMPA-326, TEMPA-348, docs/releases.md "Images"), from the modules it holds.
# The release workflows read it, so the same files release from any repository that has them:
#
#   community   always: no modules (TEMPA_MODULES empty)
#   enterprise  when modules/evidence is here: the enterprise modules
#   cloud       when modules/evidence and modules/cloud are here: every module (`all`), also pushed under the older
#               name tempa-<service> (the alias)
#
# The public core has no modules/, so it releases Community only; Enterprise and Cloud are built where the modules
# are (docs/releases.md "Repositories").
#
#   release-editions.sh matrix [root]   one JSON array for the release matrix: name, modules, cache, alias
#   release-editions.sh images [root]   the image names without the service, one per line: tempa-community, ...
set -euo pipefail

mode=${1:-}
root=${2:-.}

has() { [[ -f $root/modules/$1/pyproject.toml ]]; }

# name modules cache alias
editions=("community - -community false")
if has evidence; then
  editions+=("enterprise evidence -enterprise false")
  # The cloud build keeps the cache scopes `api` and `web`, which CI reads.
  if has cloud; then editions+=("cloud all - true"); fi
fi

case $mode in
  matrix)
    json=""
    for entry in "${editions[@]}"; do
      read -r name modules cache alias <<< "$entry"
      [[ $modules == - ]] && modules=""
      [[ $cache == - ]] && cache=""
      json+="${json:+,}{\"name\":\"$name\",\"modules\":\"$modules\",\"cache\":\"$cache\",\"alias\":$alias}"
    done
    echo "[$json]"
    ;;
  images)
    for entry in "${editions[@]}"; do
      read -r name _ _ alias <<< "$entry"
      echo "tempa-$name"
      if [[ $alias == true ]]; then echo tempa; fi
    done
    ;;
  *)
    echo "usage: release-editions.sh matrix|images [root]" >&2
    exit 2
    ;;
esac
