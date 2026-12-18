#!/usr/bin/env bash
# The upgrade test through the Helm chart (TEMPA-340, docs/releases.md#upgrades): install a previous release's chart
# with that release's images, seed it, `helm upgrade` to this checkout's chart and images, and check that the data,
# the logins and the decisions survived. With UPGRADE_TEST_E2E=1 the headless end-to-end test
# (e2e/run.py --harness simulated) then runs against the upgraded installation, with the device seeded before it.
#
#   scripts/upgrade-test-helm.sh v0.52.2
#
# Needs kubectl on a cluster that has ghcr.io/devleaps/tempa-community-{api,web}:<from> and :ci, and tempa-{api,web}:<from>
# for a release from before the Community names (CI: kind with both loaded; the
# values use pullPolicy Never), helm, docker, curl and python3; for the e2e test also Node and pnpm. The previous
# chart comes from oci://ghcr.io/devleaps/charts/tempa (run `helm registry login ghcr.io` first while the package is
# private), or from <from>'s source when that version was never published as a chart; its values are <from>'s
# deploy/helm/ci/kind.yaml. Installs into the namespace tempa (UPGRADE_TEST_NAMESPACE), reached through a
# port-forward on localhost:8000 (UPGRADE_TEST_PORT), and deletes the namespace afterwards unless UPGRADE_TEST_KEEP=1.
set -euo pipefail

from=${1:?usage: upgrade-test-helm.sh <vX.Y.Z>}
to=${UPGRADE_TEST_TO:-ci}
ns=${UPGRADE_TEST_NAMESPACE:-tempa}
port=${UPGRADE_TEST_PORT:-8000}
root=$(git rev-parse --show-toplevel)
work=${UPGRADE_TEST_DIR:-$(mktemp -d)}
release=tempa
tenant=acme
api="http://localhost:$port"
# Every URL tempa-api hands out points at the port-forward, so the CLI of the e2e test can follow them. Both
# installs set them: tokens issued before the upgrade must stay valid after it. A generic OIDC provider that is never
# called, as in the compose upgrade test, so `tempa-admin doctor` finds a login (its secret is in tempa-api's Secret).
settings=(
  --set-string "api.env.TEMPA_PUBLIC_URL=$api"
  --set-string "api.env.TEMPA_OTEL_ENDPOINT=$api/v1/otlp"
  --set-string "api.env.TEMPA_OIDC_ISSUER=https://sso.example.com/realms/acme"
  --set-string "api.env.TEMPA_OIDC_CLIENT_ID=tempa"
)
forwarder=

step() { printf '\n==> %s\n' "$*"; }
fail() {
  echo "upgrade-test-helm: $*" >&2
  exit 1
}
kc() { kubectl -n "$ns" "$@"; }
in_api() { kc exec "deploy/$release-api" -c api -- "$@"; }
field() { python3 -c 'import json, sys; print(json.loads(sys.stdin.read())[sys.argv[1]])' "$1"; }

cleanup() {
  local status=$?
  if [[ -n $forwarder ]]; then kill "$forwarder" 2> /dev/null || true; fi
  if ((status != 0)); then
    kc get pods,jobs,svc,pvc -o wide || true
    kc logs "deploy/$release-api" --all-containers --tail=200 || true
    kc logs "deploy/$release-web" --tail=100 || true
  fi
  if [[ ${UPGRADE_TEST_KEEP:-0} != 1 ]]; then
    helm uninstall "$release" -n "$ns" --wait > /dev/null 2>&1 || true
    kubectl delete namespace "$ns" --wait=true > /dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

# A port-forward follows one pod, so it starts again after the upgrade replaced the pods.
forward() {
  if [[ -n $forwarder ]]; then kill "$forwarder" 2> /dev/null || true; fi
  kc port-forward "svc/$release-api" "$port:8000" > "$work/port-forward.log" 2>&1 &
  forwarder=$!
  for _ in $(seq 60); do
    if curl -fsS "$api/healthz" > /dev/null 2>&1; then return 0; fi
    sleep 1
  done
  cat "$work/port-forward.log"
  fail "tempa-api does not answer through the port-forward"
}

# Until the old pods are gone, `kubectl exec deploy/...` and the port-forward could still pick one of them.
settled() {
  for _ in $(seq 120); do
    if [[ $(kc get pods -l app.kubernetes.io/component=api --no-headers | wc -l) -eq 1 ]]; then return 0; fi
    sleep 1
  done
  fail "the old tempa-api pod did not go away"
}

ready() {
  local body
  body=$(curl -fsS "$api/readyz")
  echo "$body"
  [[ $(field rls <<< "$body") == enforced && $(field db_role <<< "$body") == app ]] ||
    fail "readyz: row-level security or the app role is missing"
}

event() {
  printf '{"type":"tool.pre","harness":"claude-code","harness_version":"2.1.0","session_id":"upgrade-test",'
  printf '"cwd":"/workspace","repo":"github.com/devleaps/shop","tool":{"name":"Bash","input":{"command":"%s"}}}' "$1"
}
decide() {
  curl -fsS -H "Authorization: Bearer $access" -H 'Content-Type: application/json' -d "$(event "$1")" \
    "$api/v1/decide" | field decision
}
profile_version() {
  curl -fsS -H "Authorization: Bearer $access" "$api/v1/profile?harness=claude-code" | field version
}
owner_invites() {
  kc exec "statefulset/$release-postgresql" -- psql -U postgres -d tempa -tAc \
    "SELECT count(*) FROM invitations WHERE email = 'owner@example.com' AND role = 'platform_owner'"
}

step "The chart of $from"
mkdir -p "$work/chart"
if helm pull oci://ghcr.io/devleaps/charts/tempa --version "${from#v}" --untar -d "$work/chart"; then
  echo "oci://ghcr.io/devleaps/charts/tempa ${from#v}"
else
  echo "no chart ${from#v} to pull; the chart from $from's source"
  git -C "$root" archive "$from" deploy/helm/tempa | tar -x -C "$work/chart" --strip-components=2 ||
    fail "$from has no Helm chart"
fi
git -C "$root" show "$from:deploy/helm/ci/kind.yaml" > "$work/kind-from.yaml"

step "Install $from"
kubectl create namespace "$ns"
docker run --rm "ghcr.io/devleaps/tempa-community-api:$from" tempa-admin init-secrets --format env > "$work/tempa.env"
printf '\nTEMPA_OIDC_CLIENT_SECRET=not-a-real-secret\n' >> "$work/tempa.env"
kc create secret generic tempa-api --from-env-file="$work/tempa.env"
grep '^TEMPA_WEB_SESSION_SECRET=' "$work/tempa.env" > "$work/web.env"
kc create secret generic tempa-web --from-env-file="$work/web.env"
rm "$work/tempa.env" "$work/web.env"
helm install "$release" "$work/chart/tempa" -n "$ns" -f "$work/kind-from.yaml" \
  --set "api.image.tag=$from" --set "web.image.tag=$from" "${settings[@]}" --wait --timeout 10m
helm test "$release" -n "$ns" --logs
forward
ready

step "Seed: the first owner, a published config, a device, decisions"
in_api tempa-admin bootstrap-owner owner@example.com
# The config the e2e test publishes, as $from had it: the test fixture with the real universal, python_uv and
# helpers bundles.
config="$work/seed-config"
mkdir -p "$config"
git -C "$root" archive "$from" api/tests/fixtures/config/valid | tar -x -C "$config" --strip-components=5
rm -rf "$config/policies"
mkdir "$config/policies"
git -C "$root" archive "$from" api/policy/bundles/universal api/policy/bundles/python_uv api/policy/bundles/helpers |
  tar -x -C "$config/policies" --strip-components=3
sed -i.orig "s/^id: devleaps\$/id: $tenant/" "$config/tenant.yaml"
rm "$config/tenant.yaml.orig"
tar -C "$config" -cf - . | kc exec -i "deploy/$release-api" -c api -- python -c \
  'import sys, tarfile; tarfile.open(fileobj=sys.stdin.buffer, mode="r|").extractall("/tmp/seed", filter="data")'
seed=$(in_api env TEMPA_DEVTOOLS=1 python -m tempa_api.devtools seed --config /tmp/seed \
  --email dev@example.com --team team-platform --sha upgrade-test)
seed=$(python3 -c 'import sys; s = sys.stdin.read(); print(s[s.index("{") : s.rindex("}") + 1])' <<< "$seed")
printf '%s\n' "$seed" > "$work/credentials.json"
access=$(field access_token <<< "$seed")
refresh=$(field refresh_token <<< "$seed")
before=()
for command in "git status" "rm -rf /" "pip install requests"; do
  before+=("$(decide "$command")")
done
echo "decisions on $from: ${before[*]}"
[[ $(profile_version) == upgrade-test ]] || fail "the profile on $from is not the seeded config"
invites=$(owner_invites)
[[ $invites -ge 1 ]] || fail "bootstrap-owner left no invitation"

step "helm upgrade to $to with this checkout's chart"
helm upgrade "$release" "$root/deploy/helm/tempa" -n "$ns" -f "$root/deploy/helm/ci/kind.yaml" \
  --set "api.image.tag=$to" --set "web.image.tag=$to" "${settings[@]}" --wait --timeout 10m
settled
forward
ready

step "Checks on $to"
helm test "$release" -n "$ns" --logs
in_api tempa-admin upgrade-check
in_api tempa-admin doctor --offline
[[ $(profile_version) == upgrade-test ]] || fail "the profile after the upgrade is not the seeded config"
after=()
for command in "git status" "rm -rf /" "pip install requests"; do
  after+=("$(decide "$command")")
done
echo "decisions on $to: ${after[*]}"
[[ ${before[*]} == "${after[*]}" ]] || fail "the decisions changed: ${before[*]} before, ${after[*]} after"
[[ $(owner_invites) == "$invites" ]] || fail "the first owner's invitation did not survive the upgrade"
# The refresh rotates the device's tokens: the e2e test goes on with the new ones.
curl -fsS -d grant_type=refresh_token -d "refresh_token=$refresh" "$api/v1/device/token" > "$work/refreshed.json" ||
  fail "the device's refresh token does not work after the upgrade"
python3 - "$work/credentials.json" "$work/refreshed.json" << 'PY'
import json, sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

creds, answer = Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text())
data = json.loads(creds.read_text())
data["access_token"] = answer["access_token"]
data["refresh_token"] = answer.get("refresh_token", data["refresh_token"])
data["expires_at"] = (datetime.now(UTC) + timedelta(seconds=int(answer.get("expires_in", 3600)))).isoformat()
creds.write_text(json.dumps(data, indent=2))
PY
rm "$work/refreshed.json"

if [[ ${UPGRADE_TEST_E2E:-0} == 1 ]]; then
  step "The end-to-end test against $to"
  python3 "$root/e2e/run.py" --harness simulated --endpoint "$api" --credentials "$work/credentials.json"
fi
step "Helm upgrade from $from to $to passed"
