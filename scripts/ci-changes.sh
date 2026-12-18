#!/usr/bin/env bash
# Which jobs of .github/workflows/ci.yml a pull request needs. Reads the changed paths on stdin, one per line,
# and prints `<job>=true|false` per job (for $GITHUB_OUTPUT). A job runs when a changed path matches its
# pattern. CI_RUN_ALL=true (a push to main), a change to the workflow or to this script, an empty list or the
# API's cap of 3000 files run everything.
#
# Matching too much costs a few minutes; missing a dependency lets a broken change through. So when a job
# starts reading files from somewhere new (a test that reads ../docs, a build that reads ../schema), add that
# place to its pattern here.
#
#   git diff --name-only origin/main... | scripts/ci-changes.sh
set -euo pipefail

files=$(cat)

node_root='package\.json$|pnpm-lock\.yaml$|pnpm-workspace\.yaml$|tsconfig\.base\.json$|eslint\.config\.mjs$|\.prettierrc\.json$|\.prettierignore$'

changed() { grep -qE "$1" <<<"$files"; }

all=false
if [[ "${CI_RUN_ALL:-false}" == true || -z "$files" ]] ||
  (($(grep -c . <<<"$files") >= 3000)) ||
  changed '^(\.github/workflows/ci\.yml|scripts/ci-changes\.sh)$'; then
  all=true
fi

job() {
  local name=$1 pattern=$2
  if [[ $all == true ]] || changed "$pattern"; then echo "$name=true"; else echo "$name=false"; fi
}

# tempa-api: its own code and tests, plus what the tests read from elsewhere (demo/ is linted with it).
job api '^(api/|modules/|demo/|library/|schema/|deploy/|docs/(config|configuration|mcp-clients|operations|telemetry)\.md$|scripts/gen-config-reference\.py$|web/src/lib/(api|audit|evidence|trust)\.ts$|web/src/lib/collected\.json$)'
# web and client: Prettier covers everything outside api/ and docs/, the public docs site renders docs/, and
# their tests read a few api/ files.
if [[ $all == true ]] || grep -qvE '^api/' <<<"$files" ||
  changed '^api/(tempa_api/harnesses\.json$|tests/policy_parity/)'; then
  echo "js=true"
else
  echo "js=false"
fi
# The CLI on Node 20 and on Windows.
job client "^(client/|plugins/|schema/|docs/harnesses\.md$|api/tempa_api/harnesses\.json$|api/tests/policy_parity/|\.github/workflows/(release-cli|publish-plugin-repos)\.yml$|\.claude-plugin/|\.github/plugin/|${node_root})"
job plugins "^(client/|plugins/|\.github/plugin/|\.claude-plugin/|${node_root})"
job policy_parity "^(client/|api/|plugins/|\.github/hooks/|${node_root})"
job schema "^(schema/|api/|web/|client/|scripts/|Makefile$|${node_root})"
job compose '^(api/|deploy/|docker-compose\.yml$)'
# The single-machine install (TEMPA-334): its files, the collector config and views it mounts, and what the images
# it starts are built from and read at startup.
job compose_production '^(deploy/(compose/production/|otel-collector/config\.yaml$|clickhouse/views\.sql$)|api/Dockerfile$|web/Dockerfile$|\.dockerignore$|\.github/ci-images\.hcl$|scripts/ci-(wait|previous-images)\.sh$|modules/[^/]+/(pyproject\.toml$|tempa_[a-z0-9_]+/|migrations/|web/)|api/tempa_api/(config\.py$|admin/|main\.py$)|api/migrations/)'
job telemetry '^(api/|deploy/|docker-compose\.yml$|web/src/lib/collected\.json$)'
# Both telemetry stores give the same answers (TEMPA-331): the stores, ingest's processing, the migrations, the
# samples and fixture the parity test loads, the ClickHouse views and the collector.
job telemetry_parity '^(api/(tempa_api/(telemetry|telemetry_store|db)/|migrations/|tests/(conftest\.py|telemetry_samples\.py|telemetry_store_fixture\.py|integration/)|pyproject\.toml$|uv\.lock$)|deploy/(clickhouse|otel-collector)/|docker-compose\.yml$)'
job config_action '^(api/|\.github/actions/)'
# The Azure Container Apps module (TEMPA-333), and the collector files it builds its configuration from.
job terraform '^deploy/(terraform/|otel-collector/(forward|exporters/azuremonitor)\.yaml$)'
# Every file needs a copyright and licence (REUSE.toml), so any change can break it.
job reuse '.'
job publiccode '^(publiccode\.yml$|docs/Tempa-visuals/)'
# The licences of the runtime dependencies: the lock files and manifests, and the check itself.
job licences "^(api/pyproject\.toml$|api/uv\.lock$|[^/]+/package\.json$|scripts/(check-licences\.py|licence-allowlist\.toml)$|${node_root})"
# The Helm chart (TEMPA-332): lint and render on the chart and the files it copies; the install in kind also on
# what the images it starts are built from and read at startup.
job helm '^(deploy/helm/|deploy/otel-collector/config\.yaml$|deploy/clickhouse/views\.sql$)'
# The customer installation template (TEMPA-345): renders with the chart, so a chart change runs it too.
job customer_template '^(deploy/customer-template/|deploy/helm/tempa/)'
job helm_kind '^(deploy/helm/|api/Dockerfile$|web/Dockerfile$|\.dockerignore$|\.github/ci-images\.hcl$|scripts/ci-(wait|previous-images)\.sh$|modules/[^/]+/(pyproject\.toml$|tempa_[a-z0-9_]+/|migrations/|web/)|api/tempa_api/(config\.py$|admin/|main\.py$)|api/migrations/)'
# The release channels (TEMPA-339): the version script, the backport bot's script and the sign-off check its test
# runs, with their tests; the editions a tree releases and the module repositories' workflows and pins (TEMPA-348);
# actionlint on every workflow of this repository.
job release '^(scripts/((test-)?(release-(version|editions)|backport)|upgrade-test(-helm)?|check-signoff)\.sh$|\.github/workflows/[^/]+\.yml$|modules/[^/]+/(\.github/|core\.version$|enterprise\.version$))'
# The editions of the images (TEMPA-326): what the api image is built from, the modules, how the app finds them and
# reports its edition, the check itself and the release workflow that names the editions' modules.
job image_editions '^(api/(Dockerfile|pyproject\.toml|uv\.lock)$|\.dockerignore$|modules/[^/]+/(pyproject\.toml$|tempa_[a-z0-9_]+/)|api/tempa_api/(modules/|licence/|main\.py$|config\.py$|routes/discovery\.py$)|scripts/check-image-edition\.py$|\.github/workflows/release\.yml$)'
# Expand and contract (TEMPA-340): the migrations and the check.
job migrations '^(api/migrations/|scripts/(test_)?check[-_]migrations\.py$)'
# The upgrade from the previous release (TEMPA-340): the migrations, the install and upgrade files, the chart, what
# the images are built from and run at startup, the seed it uses, and the release workflow and version rules.
job upgrade '^(api/migrations/|deploy/(compose/production/|helm/)|api/Dockerfile$|web/Dockerfile$|\.dockerignore$|\.github/ci-images\.hcl$|scripts/ci-(wait|previous-images)\.sh$|modules/[^/]+/(pyproject\.toml$|tempa_[a-z0-9_]+/|migrations/|web/)|api/tempa_api/(config\.py$|admin/|main\.py$|devtools\.py$)|api/tests/fixtures/config/valid/|\.github/workflows/release\.yml$|scripts/(upgrade-test|release-version)\.sh$)'
# The same through the Helm chart in kind, then the e2e test against it: the chart instead of the compose install,
# and the e2e runner (the seed's config comes from the previous release). The CLI and plugins the e2e test builds are
# left to their own jobs and the nightly e2e workflow.
job upgrade_helm '^(api/migrations/|deploy/helm/|api/Dockerfile$|web/Dockerfile$|\.dockerignore$|\.github/ci-images\.hcl$|scripts/ci-(wait|previous-images)\.sh$|modules/[^/]+/(pyproject\.toml$|tempa_[a-z0-9_]+/|migrations/|web/)|api/tempa_api/(config\.py$|admin/|main\.py$|devtools\.py$)|e2e/run\.py$|\.github/workflows/release\.yml$|scripts/(upgrade-test-helm|release-version)\.sh$)'
# The generic OIDC login against a real Keycloak (TEMPA-336): the provider, the settings and the test realm.
job keycloak '^(api/tempa_api/(auth/|config\.py$)|api/tests/(integration/test_keycloak_oidc\.py|fixtures/keycloak/)|api/(pyproject\.toml|uv\.lock)$)'
