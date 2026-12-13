"""audit purge by job: only the purge function, run by the owner's job, can erase a deleted tenant's audit log

Revision ID: 0053
Revises: 0050
Create Date: 2026-11-07

TEMPA-227 (review 2026-11-07, S17; threat model T-DB-9). Before this, the app role could erase any tenant's
audit log on its own: it may `UPDATE tenants`, so it set `status = 'deleting'` and called
`purge_tenant_audit_log` (0011, `EXECUTE` granted by 0011 and 0044). And whoever connects as the owner (dev and
prd today) only needed `set_config('tempa.audit_purge', <tenant>, true)` before a `DELETE`.

- **The trigger** (`audit_log_append_only`) lets a `DELETE` through only when all of these hold: the row's tenant
  is the one marked in `tempa.audit_purge`; the statement runs as the owner of `purge_tenant_audit_log`
  (inside that `SECURITY DEFINER` function: the app role cannot become that role); the call stack
  (`PG_CONTEXT`) shows the `DELETE` comes from `purge_tenant_audit_log(text)`, so setting the mark and
  deleting by hand is refused even for the owner; and the tenant's status is `deleting`.
- **The app role loses `EXECUTE`** on `purge_tenant_audit_log`: `tempa_grant_app_role` (0044) is replaced by a
  version that revokes it (`migrations/env.py` calls it after every upgrade, so the existing grant goes).
- **`purge_deleted_tenants(min_age)`** (`SECURITY DEFINER`, `EXECUTE` for nobody but the owner) is what the
  purge job runs (`python -m tempa_api.audit purge`, a CronJob with the owner's credentials, like the `migrate`
  initContainer): for every tenant `deleting` for at least `min_age`, it purges the audit log and deletes the
  `tenants` row in one subtransaction. Rows of the tenant that are still there (a delete that did not finish,
  or a live tenant someone marked `deleting`) make the `tenants` delete fail on its foreign keys, which rolls
  that tenant's purge back: the audit log only goes once everything else is gone. It needs the system context
  and says so.
- **`tenants.status_changed_at` is stamped by a trigger** whenever the status changes (and on an insert that is
  not `active`), so the app cannot backdate a `deleting` tenant past the job's minimum age. A `deleting` tenant
  without a time gets now().

Idempotent (`CREATE OR REPLACE`, `DROP TRIGGER IF EXISTS`). Downgrade restores 0011's trigger function and 0044's
grant function and drops the new function and trigger.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0053"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APPEND_ONLY_EXCEPT_PURGE_JOB = """
CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v_stack text;
BEGIN
    -- The one exception (TEMPA-055, TEMPA-227): purge_tenant_audit_log deleting the rows of a tenant being
    -- deleted. The mark alone is not enough: anyone can set it.
    IF TG_OP = 'DELETE' AND OLD.tenant_id = current_setting('tempa.audit_purge', true) THEN
        GET DIAGNOSTICS v_stack = PG_CONTEXT;
        IF current_user = (
                SELECT pg_catalog.pg_get_userbyid(p.proowner) FROM pg_catalog.pg_proc p
                WHERE p.oid = 'public.purge_tenant_audit_log(text)'::regprocedure
            )
            AND v_stack LIKE '%function purge_tenant_audit_log(text) line % at SQL statement%'
            AND EXISTS (SELECT 1 FROM public.tenants t WHERE t.id = OLD.tenant_id AND t.status = 'deleting')
        THEN
            RETURN OLD;
        END IF;
    END IF;
    RAISE EXCEPTION 'audit_log is append-only (% is not allowed)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""

APPEND_ONLY_EXCEPT_PURGE_0011 = """
CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- The one exception (TEMPA-055): purge_tenant_audit_log deleting the rows of a tenant being deleted.
    IF TG_OP = 'DELETE' AND OLD.tenant_id = current_setting('tempa.audit_purge', true) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'audit_log is append-only (% is not allowed)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""
"""0011's trigger function, restored by the downgrade."""

PURGE_DELETED_TENANTS = """
CREATE OR REPLACE FUNCTION purge_deleted_tenants(p_min_age interval)
RETURNS TABLE (tenant text, audit_rows bigint, purged boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    t record;
BEGIN
    IF current_setting('tempa.system', true) IS DISTINCT FROM 'on' THEN
        RAISE EXCEPTION 'purge_deleted_tenants needs the system context (tempa.system = on)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_min_age IS NULL OR p_min_age < interval '0' THEN
        RAISE EXCEPTION 'min_age must be zero or more, not %', p_min_age;
    END IF;
    FOR t IN
        SELECT d.id FROM tenants d
        WHERE d.status = 'deleting' AND d.status_changed_at <= now() - p_min_age
        ORDER BY d.id
    LOOP
        tenant := t.id;
        BEGIN
            audit_rows := purge_tenant_audit_log(t.id);
            DELETE FROM tenants WHERE id = t.id;
            purged := true;
        EXCEPTION WHEN foreign_key_violation THEN
            -- Rows of the tenant are left: its delete did not finish. Its audit log stays (rolled back).
            audit_rows := 0;
            purged := false;
        END;
        RETURN NEXT;
    END LOOP;
END;
$$
"""

STAMP_STATUS_CHANGE = """
CREATE OR REPLACE FUNCTION tenants_stamp_status_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status IS DISTINCT FROM 'active' THEN
            NEW.status_changed_at := now();
        END IF;
    ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
        NEW.status_changed_at := now();
    ELSE
        NEW.status_changed_at := OLD.status_changed_at;
    END IF;
    RETURN NEW;
END;
$$
"""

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
    -- TEMPA-227: the audit purge is the purge job's (the owner's), never tempa-api's.
    EXECUTE format('REVOKE EXECUTE ON FUNCTION public.purge_tenant_audit_log(text) FROM %I', p_role);
    EXECUTE format('REVOKE EXECUTE ON FUNCTION public.purge_deleted_tenants(interval) FROM %I', p_role);
END;
$$
"""

GRANT_FUNCTION_TAIL = """    -- TEMPA-227: the audit purge is the purge job's (the owner's), never tempa-api's.
    EXECUTE format('REVOKE EXECUTE ON FUNCTION public.purge_tenant_audit_log(text) FROM %I', p_role);
    EXECUTE format('REVOKE EXECUTE ON FUNCTION public.purge_deleted_tenants(interval) FROM %I', p_role);
"""
GRANT_FUNCTION_0044_TAIL = (
    "    EXECUTE format('GRANT EXECUTE ON FUNCTION public.purge_tenant_audit_log(text) TO %I', p_role);\n"
)
"""Downgrade: 0044's version of the grant function gives the app role the purge again
(tests/test_migration_0053.py proves the replacement)."""


def upgrade() -> None:
    op.execute(APPEND_ONLY_EXCEPT_PURGE_JOB)
    op.execute(PURGE_DELETED_TENANTS)
    op.execute("REVOKE EXECUTE ON FUNCTION purge_deleted_tenants(interval) FROM PUBLIC")
    op.execute("REVOKE EXECUTE ON FUNCTION purge_tenant_audit_log(text) FROM PUBLIC")
    op.execute(STAMP_STATUS_CHANGE)
    op.execute("DROP TRIGGER IF EXISTS tenants_status_changed_at ON tenants")
    # Before the trigger exists: it keeps status_changed_at as it was when the status does not change.
    op.execute(
        "UPDATE tenants SET status_changed_at = now() WHERE status = 'deleting' AND status_changed_at IS NULL"
    )
    op.execute(
        "CREATE TRIGGER tenants_status_changed_at BEFORE INSERT OR UPDATE ON tenants "
        "FOR EACH ROW EXECUTE FUNCTION tenants_stamp_status_change()"
    )
    op.execute(GRANT_FUNCTION)
    op.execute("REVOKE EXECUTE ON FUNCTION tempa_grant_app_role(name) FROM PUBLIC")
    app_role = os.environ.get("TEMPA_DB_APP_ROLE")
    if app_role:
        op.get_bind().execute(sa.text("SELECT tempa_grant_app_role(:role)"), {"role": app_role})


def downgrade() -> None:
    op.execute(GRANT_FUNCTION.replace(GRANT_FUNCTION_TAIL, GRANT_FUNCTION_0044_TAIL))
    op.execute("DROP TRIGGER IF EXISTS tenants_status_changed_at ON tenants")
    op.execute("DROP FUNCTION IF EXISTS tenants_stamp_status_change()")
    op.execute("DROP FUNCTION IF EXISTS purge_deleted_tenants(interval)")
    op.execute(APPEND_ONLY_EXCEPT_PURGE_0011)
