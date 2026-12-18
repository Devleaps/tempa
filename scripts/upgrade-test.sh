#!/usr/bin/env bash
# The upgrade test (TEMPA-340, docs/releases.md#upgrades): install a previous release with the single-machine install
# (deploy/compose/production) as that release shipped it, seed it, upgrade it to this checkout's images with this
# checkout's upgrade.sh, and check that the data, the logins and the decisions survived.
#
#   scripts/upgrade-test.sh v0.50.1
#
# Needs ghcr.io/devleaps/tempa-community-{api,web}:<from> and :ci on this machine, and tempa-{api,web}:<from> for a
# release from before the Community names (CI pulls or builds them), Docker Compose, curl
# and python3. Takes the install answers from the environment like install.sh --non-interactive; the defaults are
# CI's (tempa.test with Caddy's own CA, a generic OIDC provider that is never called). UPGRADE_TEST_DIR puts the
# installation in that folder instead of a temporary one; UPGRADE_TEST_KEEP=1 leaves it running afterwards (by
# default it is removed with its volumes, after printing the logs when the test failed).
set -euo pipefail

from=${1:?usage: upgrade-test.sh <vX.Y.Z>}
to=${UPGRADE_TEST_TO:-ci}
root=$(git rev-parse --show-toplevel)
work=${UPGRADE_TEST_DIR:-$(mktemp -d)}
dir="$work/deploy/compose/production"
ca="$work/ca.crt"

export TEMPA_HOST=${TEMPA_HOST:-tempa.test}
export TEMPA_TENANT_ID=${TEMPA_TENANT_ID:-acme}
export TEMPA_OWNER_EMAIL=${TEMPA_OWNER_EMAIL:-owner@example.com}
export TEMPA_TLS=${TEMPA_TLS:-internal}
export TEMPA_SMTP_HOST=${TEMPA_SMTP_HOST:-}
export TEMPA_LOGIN=${TEMPA_LOGIN:-oidc}
export TEMPA_OIDC_ISSUER=${TEMPA_OIDC_ISSUER:-https://sso.example.com/realms/acme}
export TEMPA_OIDC_CLIENT_ID=${TEMPA_OIDC_CLIENT_ID:-tempa}
export TEMPA_OIDC_CLIENT_SECRET=${TEMPA_OIDC_CLIENT_SECRET:-not-a-real-secret}
export TEMPA_READYZ_DETAILS=${TEMPA_READYZ_DETAILS:-true}
export TEMPA_PULL=0

step() { printf '\n==> %s\n' "$*"; }
fail() {
  echo "upgrade-test: $*" >&2
  exit 1
}
compose() { docker compose -f "$dir/compose.yaml" --env-file "$dir/.env" "$@"; }
https() { curl -fsS --cacert "$ca" --resolve "$TEMPA_HOST:443:127.0.0.1" "$@"; }
field() { python3 -c 'import json, sys; print(json.loads(sys.stdin.read())[sys.argv[1]])' "$1"; }

cleanup() {
  local status=$?
  [[ -f $dir/.env ]] || return 0
  if ((status != 0)); then compose logs --tail=200 || true; fi
  if [[ ${UPGRADE_TEST_KEEP:-0} != 1 ]]; then compose down -v --remove-orphans || true; fi
}
trap cleanup EXIT

event() {
  printf '{"type":"tool.pre","harness":"claude-code","harness_version":"2.1.0","session_id":"upgrade-test",'
  printf '"cwd":"/workspace","repo":"github.com/devleaps/shop","tool":{"name":"Bash","input":{"command":"%s"}}}' "$1"
}
decide() {
  https -H "Authorization: Bearer $access" -H 'Content-Type: application/json' -d "$(event "$1")" \
    "https://$TEMPA_HOST/v1/decide" | field decision
}

ready() {
  local body
  body=$(https "https://$TEMPA_HOST/readyz")
  echo "$body"
  [[ $(field rls <<<"$body") == enforced && $(field db_role <<<"$body") == app ]] ||
    fail "readyz: row-level security or the app role is missing"
}

step "Install $from as it was released"
git -C "$root" archive "$from" deploy | tar -x -C "$work"
[[ -x $dir/install.sh ]] || fail "$from has no single-machine install (deploy/compose/production)"
TEMPA_VERSION=$from "$dir/install.sh" --non-interactive | tee "$work/install.log"
compose cp caddy:/data/caddy/pki/authorities/local/root.crt "$ca"
ready

step "Seed: publish a config, log a device in, decide"
cp -R "$root/api/tests/fixtures/config/valid" "$work/seed-config"
sed -i.orig "s/^id: devleaps\$/id: $TEMPA_TENANT_ID/" "$work/seed-config/tenant.yaml"
rm "$work/seed-config/tenant.yaml.orig"
seed=$(compose run --rm -T -e TEMPA_DEVTOOLS=1 -v "$work/seed-config:/seed:ro" api \
  python -m tempa_api.devtools seed --config /seed --email dev@example.com --team team-platform --sha upgrade-test)
seed=$(python3 -c 'import sys; s = sys.stdin.read(); print(s[s.index("{") : s.rindex("}") + 1])' <<<"$seed")
access=$(field access_token <<<"$seed")
refresh=$(field refresh_token <<<"$seed")
before=()
for command in "git status" "rm -rf /" "pip install requests"; do
  before+=("$(decide "$command")")
done
echo "decisions on $from: ${before[*]}"
[[ $(https -H "Authorization: Bearer $access" "https://$TEMPA_HOST/v1/profile?harness=claude-code" | field version) == upgrade-test ]] ||
  fail "the profile on $from is not the seeded config"

step "Upgrade to $to with this checkout's files"
# What an operator does: update the checkout (here: this one's deploy/ over the old one, .env stays) and upgrade.
cp -R "$root/deploy/." "$work/deploy/"
"$dir/upgrade.sh" "$to"
ready

step "Checks on $to"
compose exec -T api tempa-admin upgrade-check
compose exec -T api tempa-admin doctor --offline
[[ $(https -H "Authorization: Bearer $access" "https://$TEMPA_HOST/v1/profile?harness=claude-code" | field version) == upgrade-test ]] ||
  fail "the profile after the upgrade is not the seeded config"
after=()
for command in "git status" "rm -rf /" "pip install requests"; do
  after+=("$(decide "$command")")
done
echo "decisions on $to: ${after[*]}"
[[ ${before[*]} == "${after[*]}" ]] || fail "the decisions changed: ${before[*]} before, ${after[*]} after"
https -d grant_type=refresh_token -d "refresh_token=$refresh" "https://$TEMPA_HOST/v1/device/token" | field access_token > /dev/null ||
  fail "the device's refresh token does not work after the upgrade"
https "https://$TEMPA_HOST/api/health" > /dev/null
step "Upgrade from $from to $to passed"
