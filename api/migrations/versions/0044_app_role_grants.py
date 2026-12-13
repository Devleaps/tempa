"""app role grants: tempa-api connects as a role that reads and writes rows but cannot change the schema

Revision ID: 0044
Revises: 0043
Create Date: 2026-11-04

TEMPA-172 (threat model T-DB-9). The schema owner keeps running the migrations (the `migrate` init container);
tempa-api connects as `TEMPA_DB_APP_ROLE`, which is no owner, so it cannot `ALTER TABLE ... DISABLE ROW LEVEL
SECURITY`, drop a policy or the audit log's append-only triggers, or create tables.

`tempa_grant_app_role(role)` gives that role exactly what tempa-api needs, idempotently (it revokes and grants
again on every table, so a re-run converges):

- `USAGE` on the schema;
- `SELECT, INSERT, UPDATE, DELETE` on every table, except `audit_log` (`SELECT, INSERT`: append-only for the
  app even without the triggers) and `alembic_version` (`SELECT`: the operator console shows the migration);
- `USAGE, SELECT` on every sequence; `EXECUTE` on `purge_tenant_audit_log` (0011, `SECURITY DEFINER`: the one
  way to remove audit rows, of a tenant being deleted).

It refuses a role that does not exist, is a superuser or `BYPASSRLS`, or is (a member of) the owner: that role
would not be held to row-level security or could change the schema. It creates no role and no password: a
person creates the login (Terraform `scaleway_rdb_user`) and puts its URL in the vault (docs/operations.md,
"Database roles").

The migration grants the role named in `TEMPA_DB_APP_ROLE` when it is set; `migrations/env.py` calls the
function again after every upgrade, so tables later migrations add get their grants too. Plain SQL with
`format('%I')`, no event triggers or default privileges, so it runs on Scaleway RDB without superuser.

Downgrade drops the function; grants already given stay (they are harmless and the next upgrade converges).
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANT_FUNCTION = """
CREATE OR REPLACE FUNCTION tempa_grant_app_role(p_role name) RETURNS void
LANGUAGE plpgsql SET search_path = public, pg_temp AS $$
DECLARE
    t record;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = p_role) THEN
        RAISE EXCEPTION 'role % does not exist: create the login first (docs/operations.md)', p_role;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = p_role AND (rolsuper OR rolbypassrls)) THEN
        RAISE EXCEPTION 'role % is a superuser or BYPASSRLS: row-level security would not apply', p_role;
    END IF;
    IF pg_has_role(p_role, current_user, 'MEMBER') THEN
        RAISE EXCEPTION 'role % is (a member of) the schema owner %: it could change the schema',
            p_role, current_user;
    END IF;
    EXECUTE format('GRANT USAGE ON SCHEMA public TO %I', p_role);
    FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('REVOKE ALL ON TABLE public.%I FROM %I', t.tablename, p_role);
        IF t.tablename = 'audit_log' THEN
            EXECUTE format('GRANT SELECT, INSERT ON TABLE public.%I TO %I', t.tablename, p_role);
        ELSIF t.tablename = 'alembic_version' THEN
            EXECUTE format('GRANT SELECT ON TABLE public.%I TO %I', t.tablename, p_role);
        ELSE
            EXECUTE format(
                'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.%I TO %I', t.tablename, p_role
            );
        END IF;
    END LOOP;
    FOR t IN SELECT sequencename FROM pg_sequences WHERE schemaname = 'public' LOOP
        EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE public.%I TO %I', t.sequencename, p_role);
    END LOOP;
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.purge_tenant_audit_log(text) TO %I', p_role);
END;
$$
"""


def upgrade() -> None:
    op.execute(GRANT_FUNCTION)
    op.execute("REVOKE EXECUTE ON FUNCTION tempa_grant_app_role(name) FROM PUBLIC")
    app_role = os.environ.get("TEMPA_DB_APP_ROLE")
    if app_role:
        op.get_bind().execute(sa.text("SELECT tempa_grant_app_role(:role)"), {"role": app_role})


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS tempa_grant_app_role(name)")
