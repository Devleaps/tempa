# Sourced once by the postgres image's entrypoint, on an empty volume (/docker-entrypoint-initdb.d): the two
# logins and the database, as in production (docs/operations.md "Database roles"). tempa_owner owns the
# database and runs the migrations; tempa_app is what tempa-api connects as, granted rows only by the
# migrations, so row-level security applies and the app cannot change the schema. Passwords from the
# environment (compose.yaml, from .env).
# shellcheck shell=sh
psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres \
  -v owner_password="$TEMPA_OWNER_PASSWORD" -v app_password="$TEMPA_APP_PASSWORD" <<SQL
CREATE ROLE tempa_owner LOGIN PASSWORD :'owner_password' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
CREATE ROLE tempa_app LOGIN PASSWORD :'app_password' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
CREATE DATABASE tempa OWNER tempa_owner;
GRANT CONNECT ON DATABASE tempa TO tempa_app;
SQL
