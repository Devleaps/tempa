#!/usr/bin/env bash
# Install Tempa on this machine with Docker Compose (TEMPA-334): asks what it needs, generates the secrets, writes
# .env (mode 0600), runs the migrations, starts the stack behind Caddy, invites the first platform owner and
# prints the command developers log in with.
#
#   ./install.sh                     asks each question (defaults in brackets)
#   ./install.sh --non-interactive   takes every answer from the environment, fails on a missing one
#
# Safe to run again: an existing .env is kept as it is (secrets are never generated twice), only missing values
# are asked for, and the first owner is invited once. To change a setting, edit .env and run it again.
#
# Answers (environment variables, or the questions):
#   TEMPA_VERSION          release to run, for example v0.47.0 (default: the newest tag of this checkout)
#   TEMPA_HOST             public host name, for example tempa.example.com
#   TEMPA_TENANT_ID        your organisation's id in Tempa, for example acme
#   TEMPA_OWNER_EMAIL      the first platform owner
#   TEMPA_TLS              e-mail address for Let's Encrypt (default: the owner's), or `internal` (Caddy's own CA)
#   TEMPA_SMTP_HOST        mail relay; empty: no mail (invites print their link). With it TEMPA_SMTP_PORT (587),
#                          TEMPA_SMTP_SECURITY (starttls|tls|none), TEMPA_SMTP_USERNAME, TEMPA_SMTP_PASSWORD,
#                          TEMPA_MAIL_FROM
#   TEMPA_LOGIN            entra, oidc or email
#     entra:  TEMPA_ENTRA_TENANT_ID, TEMPA_ENTRA_CLIENT_ID, TEMPA_ENTRA_CLIENT_SECRET (redirect URIs
#             https://<host>/api/auth/callback and https://<host>/device/callback, docs/auth.md)
#     oidc:   TEMPA_OIDC_ISSUER, TEMPA_OIDC_CLIENT_ID, TEMPA_OIDC_CLIENT_SECRET (Keycloak, Authentik, Okta, ...)
#     email:  a one-time link and code by mail; needs TEMPA_SMTP_HOST
#   TEMPA_TELEMETRY_STORE  postgres (default) or clickhouse
#   TEMPA_IMAGE_REGISTRY   default ghcr.io/devleaps
#   TEMPA_PULL             0: use images already on this machine (CI)
set -euo pipefail

((BASH_VERSINFO[0] >= 4)) || {
  echo "install.sh needs bash 4 or later" >&2
  exit 1
}
cd "$(dirname "$0")"
ENV_FILE=.env
NON_INTERACTIVE=${TEMPA_NONINTERACTIVE:-0}

die() {
  echo "install.sh: $*" >&2
  exit 1
}
say() { printf '\n==> %s\n' "$*"; }

usage() {
  sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
}

while (($#)); do
  case $1 in
    --non-interactive | -y) NON_INTERACTIVE=1 ;;
    --version)
      shift
      TEMPA_VERSION=${1:?--version needs a release, for example v0.47.0}
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *) die "unknown argument $1 (see --help)" ;;
  esac
  shift
done
[[ -t 0 ]] || NON_INTERACTIVE=1

# --- .env: read without executing it, write one key at a time ---------------------------------------------

declare -A CONF=()

load_env() {
  [[ -f $ENV_FILE ]] || return 0
  local key value
  while IFS= read -r line || [[ -n $line ]]; do
    [[ $line =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]] || continue
    key=${BASH_REMATCH[1]}
    value=${BASH_REMATCH[2]}
    value=${value#\'}
    value=${value%\'}
    CONF[$key]=$value
  done <"$ENV_FILE"
}

# Adds KEY=VALUE to .env unless the key is there already (never overwrites).
put() {
  local key=$1 value=$2
  [[ -n ${CONF[$key]+set} ]] && return 0
  [[ $value != *"'"* && $value != *$'\n'* ]] || die "$key: a value may not hold a single quote or a newline"
  CONF[$key]=$value
  (
    umask 077
    printf "%s='%s'\n" "$key" "$value" >>"$ENV_FILE"
  )
  chmod 600 "$ENV_FILE"
}

has() { [[ -n ${CONF[$1]:-} ]]; }

# ask KEY "question" [default] [secret]: the environment's value, else .env's, else the answer.
ask() {
  local key=$1 question=$2 default=${3:-} secret=${4:-} answer
  if [[ -n ${CONF[$key]+set} ]]; then return 0; fi
  if [[ -n ${!key+set} ]]; then
    put "$key" "${!key}"
    return 0
  fi
  if ((NON_INTERACTIVE)); then
    [[ -n $default || $secret == optional ]] || die "set $key ($question)"
    put "$key" "$default"
    return 0
  fi
  if [[ $secret == secret ]]; then
    read -rsp "$question: " answer
    echo
  else
    read -rp "$question${default:+ [$default]}: " answer
  fi
  put "$key" "${answer:-$default}"
}

# --- checks -------------------------------------------------------------------------------------------------

check_docker() {
  command -v docker >/dev/null || die "Docker is not installed (https://docs.docker.com/engine/install/)"
  docker info >/dev/null 2>&1 || die "Docker is installed but not running, or this user may not use it"
  docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing (the docker-compose-plugin package)"
}

check_answers() {
  [[ ${CONF[TEMPA_HOST]} =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || die "TEMPA_HOST is not a host name"
  [[ ${CONF[TEMPA_TENANT_ID]} =~ ^[a-z0-9][a-z0-9_.-]{0,63}$ ]] ||
    die "TEMPA_TENANT_ID: lowercase letters, digits, '.', '_' and '-'"
  [[ ${CONF[TEMPA_OWNER_EMAIL]} == *@*.* ]] || die "TEMPA_OWNER_EMAIL is not an e-mail address"
  [[ ${CONF[TEMPA_VERSION]} =~ ^[A-Za-z0-9._-]+$ ]] || die "TEMPA_VERSION is not an image tag"
  case ${CONF[TEMPA_TELEMETRY_STORE]} in postgres | clickhouse) ;; *) die "TEMPA_TELEMETRY_STORE: postgres or clickhouse" ;; esac
}

# --- the questions ------------------------------------------------------------------------------------------

newest_tag() {
  git describe --tags --abbrev=0 --match 'v[0-9]*' 2>/dev/null || true
}

ask_basics() {
  ask TEMPA_VERSION "Tempa release" "$(newest_tag)"
  ask TEMPA_IMAGE_REGISTRY "Image registry" "ghcr.io/devleaps"
  ask TEMPA_HOST "Public host name (a DNS record pointing to this machine)"
  ask TEMPA_TENANT_ID "Your organisation's id in Tempa (lowercase)" "${CONF[TEMPA_HOST]%%.*}"
  ask TEMPA_OWNER_EMAIL "E-mail address of the first platform owner"
  ask TEMPA_TLS "E-mail address for Let's Encrypt, or 'internal' for a self-signed test certificate" \
    "${CONF[TEMPA_OWNER_EMAIL]}"
  ask TEMPA_TELEMETRY_STORE "Telemetry store: postgres, or clickhouse for large installations" postgres
}

ask_mail() {
  ask TEMPA_SMTP_HOST "SMTP relay host (empty: no mail; invites print their link)" "" optional
  if has TEMPA_SMTP_HOST; then
    put TEMPA_MAIL_TRANSPORT smtp
    ask TEMPA_SMTP_PORT "SMTP port" 587
    ask TEMPA_SMTP_SECURITY "SMTP security: starttls, tls or none" starttls
    ask TEMPA_SMTP_USERNAME "SMTP username (empty: none)" "" optional
    if has TEMPA_SMTP_USERNAME; then ask TEMPA_SMTP_PASSWORD "SMTP password" "" secret; fi
    ask TEMPA_MAIL_FROM "Sender address" "Tempa <tempa@${CONF[TEMPA_HOST]}>"
  else
    put TEMPA_MAIL_TRANSPORT none
  fi
}

ask_login() {
  ask TEMPA_LOGIN "How people sign in: entra (Microsoft), oidc (your own provider) or email" \
    "$(has TEMPA_SMTP_HOST && echo email)"
  case ${CONF[TEMPA_LOGIN]} in
    entra)
      ask TEMPA_ENTRA_TENANT_ID "Entra directory (tenant) id"
      ask TEMPA_ENTRA_CLIENT_ID "Entra application (client) id"
      ask TEMPA_ENTRA_CLIENT_SECRET "Entra client secret" "" secret
      local client=${CONF[TEMPA_ENTRA_CLIENT_ID]}
      put TEMPA_ENTRA_AUDIENCES "[\"api://$client\", \"$client\"]"
      put TEMPA_WEB_ENTRA_SCOPES "openid profile email offline_access api://$client/access_as_user"
      ;;
    oidc)
      ask TEMPA_OIDC_ISSUER "OIDC issuer URL (https://...)"
      ask TEMPA_OIDC_CLIENT_ID "OIDC client id"
      ask TEMPA_OIDC_CLIENT_SECRET "OIDC client secret" "" secret
      ;;
    email)
      has TEMPA_SMTP_HOST || die "the e-mail sign-in sends a link and a code: set TEMPA_SMTP_HOST, or choose entra or oidc"
      ;;
    *) die "TEMPA_LOGIN: entra, oidc or email" ;;
  esac
}

# --- secrets ------------------------------------------------------------------------------------------------

api_image() { echo "${CONF[TEMPA_IMAGE_REGISTRY]}/tempa-community-api:${CONF[TEMPA_VERSION]}"; }

generate_secrets() {
  if has TEMPA_TOKEN_SECRET; then
    echo "Secrets: kept from $ENV_FILE"
    return 0
  fi
  say "Generating the secrets (tempa-admin init-secrets)"
  local line
  while IFS= read -r line; do
    [[ $line =~ ^(TEMPA_[A-Z0-9_]+)=(.+)$ ]] && put "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}"
  done < <(docker run --rm "$(api_image)" tempa-admin init-secrets --format env)
  has TEMPA_SECRETS_KEK || die "tempa-admin init-secrets printed no secrets"
}

generate_passwords() {
  local names=(POSTGRES_PASSWORD TEMPA_DB_OWNER_PASSWORD TEMPA_DB_APP_PASSWORD CLICKHOUSE_ADMIN_PASSWORD
    CLICKHOUSE_WRITER_PASSWORD CLICKHOUSE_READER_PASSWORD CLICKHOUSE_DELETER_PASSWORD)
  local missing=() name value values
  for name in "${names[@]}"; do has "$name" || missing+=("$name"); done
  ((${#missing[@]})) || return 0
  # Hex only: they go into database URLs unescaped.
  values=$(docker run --rm "$(api_image)" python -c \
    "import secrets; print('\n'.join(secrets.token_hex(24) for _ in range(${#missing[@]})))")
  for name in "${missing[@]}"; do
    read -r value
    put "$name" "$value"
  done <<<"$values"
}

telemetry_settings() {
  if [[ ${CONF[TEMPA_TELEMETRY_STORE]} == clickhouse ]]; then
    put COMPOSE_PROFILES clickhouse
    put TEMPA_OTEL_COLLECTOR_URL http://otel-collector:4318
    put TEMPA_CLICKHOUSE_URL http://clickhouse:8123
    put TEMPA_CLICKHOUSE_WRITER_USER tempa_deleter
  else
    put COMPOSE_PROFILES ""
    put TEMPA_OTEL_COLLECTOR_URL ""
  fi
}

# --- the stack ----------------------------------------------------------------------------------------------

compose() { docker compose --env-file "$ENV_FILE" "$@"; }

start() {
  if [[ ${TEMPA_PULL:-1} != 0 ]]; then
    say "Pulling the images"
    compose --profile tools pull
  fi
  say "Starting Postgres"
  compose up -d --wait postgres
  say "Running the migrations"
  compose run --rm migrate
  if [[ ${CONF[TEMPA_TELEMETRY_STORE]} == clickhouse ]]; then
    say "Starting ClickHouse and the collector"
    compose up -d --wait clickhouse otel-collector
    compose --profile clickhouse-init run --rm clickhouse-init
  fi
  say "Starting tempa-api, tempa-web and Caddy"
  compose up -d --wait
}

invite_owner() {
  local email=${CONF[TEMPA_OWNER_EMAIL]}
  if [[ ${CONF[TEMPA_OWNER_INVITED]:-} == "$email" ]]; then
    echo "First owner: $email was invited before (docker compose exec api tempa-admin bootstrap-owner <email> invites again)"
    return 0
  fi
  say "Inviting the first platform owner"
  compose exec -T api tempa-admin bootstrap-owner "$email"
  put TEMPA_OWNER_INVITED "$email"
}

main() {
  say "Checking Docker"
  check_docker
  load_env
  if [[ ! -f $ENV_FILE ]]; then
    (
      umask 077
      printf '# Tempa on this machine (install.sh). Secrets: keep this file private and backed up.\n' >"$ENV_FILE"
    )
  fi
  ask_basics
  ask_mail
  ask_login
  check_answers
  telemetry_settings
  generate_secrets
  generate_passwords
  start
  invite_owner
  local url="https://${CONF[TEMPA_HOST]}"
  say "Tempa ${CONF[TEMPA_VERSION]} runs at $url"
  cat <<EOF
The first owner opens the invite above (or the mail) and signs in. Developers install the tempa CLI and run:

  tempa login --endpoint $url --default

Check the installation:  docker compose exec api tempa-admin doctor
Upgrade later:           ./upgrade.sh <release>
Back up .env and the Postgres volume (docs: Self-hosting, Backups).
EOF
}

main
