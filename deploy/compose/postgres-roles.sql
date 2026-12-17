-- The local stack's two roles, like dev and prd. Run by the postgres-init service as the superuser on every
-- `docker compose up`; safe to run again. Development-only passwords; real ones come from the vault.
--
-- tempa_owner (TEMPA-051): owns the database and its tables, runs the migrations (the `migrate` service). No
-- superuser, no BYPASSRLS.
-- tempa_app (TEMPA-172): what tempa-api connects as. No owner: the migrations grant it rows only
-- (`tempa_grant_app_role`, migration 0044), so it cannot switch off row-level security or drop the audit
-- triggers. /readyz reports "rls": "enforced" and "db_role": "app".
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'tempa_owner') THEN
        CREATE ROLE tempa_owner LOGIN PASSWORD 'tempa' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'tempa_app') THEN
        CREATE ROLE tempa_app LOGIN PASSWORD 'tempa' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
END
$$;

SELECT 'CREATE DATABASE tempa_app OWNER tempa_owner'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'tempa_app')\gexec

GRANT CONNECT ON DATABASE tempa_app TO tempa_app;
