#!/usr/bin/env bash
# Move Tempa on this machine to another release (TEMPA-334): set TEMPA_VERSION in .env, pull the images, run the
# migrations, restart, and check. Read the release notes first; never go back to an older release on a database
# a newer one migrated (`tempa-admin upgrade-check` refuses that).
#
#   ./upgrade.sh v0.48.0
#   ./upgrade.sh            the version already in .env (pull it again and restart)
#
# TEMPA_PULL=0 skips the pull (images already on this machine).
set -euo pipefail

cd "$(dirname "$0")"
ENV_FILE=.env
[[ -f $ENV_FILE ]] || {
  echo "upgrade.sh: no $ENV_FILE here; run ./install.sh first" >&2
  exit 1
}

version=${1:-}
if [[ -n $version ]]; then
  [[ $version =~ ^[A-Za-z0-9._-]+$ ]] || {
    echo "upgrade.sh: $version is not an image tag" >&2
    exit 1
  }
  # Replace the TEMPA_VERSION line, keeping the file's mode (0600).
  tmp=$(mktemp "$ENV_FILE.XXXXXX")
  grep -v '^TEMPA_VERSION=' "$ENV_FILE" >"$tmp" || true
  printf "TEMPA_VERSION='%s'\n" "$version" >>"$tmp"
  chmod 600 "$tmp"
  mv "$tmp" "$ENV_FILE"
fi

compose() { docker compose --env-file "$ENV_FILE" "$@"; }

if [[ ${TEMPA_PULL:-1} != 0 ]]; then
  echo "==> Pulling the images"
  compose --profile tools pull
fi
# An older release on a newer database stops here: its migrations do not know the database's revision.
echo "==> Running the migrations"
compose run --rm migrate
if grep -q "^COMPOSE_PROFILES='clickhouse'" "$ENV_FILE"; then
  compose up -d --wait clickhouse otel-collector
  compose --profile clickhouse-init run --rm clickhouse-init
fi
echo "==> Restarting"
compose up -d --wait
compose exec -T api tempa-admin upgrade-check
echo "==> Done: $(grep '^TEMPA_VERSION=' "$ENV_FILE")"
