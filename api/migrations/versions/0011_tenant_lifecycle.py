"""tenant lifecycle: status, pending telemetry deletions, purging a deleted tenant's audit log

Revision ID: 0011
Revises: 0009
Create Date: 2026-11-01

TEMPA-055.

- `tenants.status` (`active`, `suspended`, `deleting`) with when and why it last changed. Every existing tenant
  is active. The `tenants` row's policy (0005) covers the new columns.
- `telemetry_deletions`: the ClickHouse deletes of deleted tenants. A row outlives its tenant (no foreign key),
  so it is global and only the system context reaches it (`system_only`, like `identities` in 0007).
- The audit log stays append-only, with one exception for GDPR: `purge_tenant_audit_log(tenant)` deletes the
  rows of a tenant that is being deleted (`status = 'deleting'`), and nothing else can. It marks the
  transaction with `tempa.audit_purge = <tenant>`; the append-only trigger lets a DELETE through only for rows
  of exactly that tenant, and the function clears the mark again. UPDATE and TRUNCATE stay refused for
  everyone. `SECURITY DEFINER` so that a separate app role with only SELECT and INSERT on `audit_log`
  (`TEMPA_DB_APP_ROLE`, 0002) can still purge through this function and no other way.

Downgrade restores 0002's trigger function and drops the rest (statuses and pending deletions are lost).
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "current_setting('tempa.system', true) = 'on'"

APPEND_ONLY = """
CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only (% is not allowed)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""
"""0002's trigger function, restored by the downgrade."""

APPEND_ONLY_EXCEPT_PURGE = """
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

PURGE = """
CREATE OR REPLACE FUNCTION purge_tenant_audit_log(p_tenant text) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    v_status text;
    v_count bigint;
BEGIN
    SELECT status INTO v_status FROM tenants WHERE id = p_tenant;
    IF v_status IS DISTINCT FROM 'deleting' THEN
        RAISE EXCEPTION 'tenant % is not being deleted (status %)', p_tenant, coalesce(v_status, 'unknown')
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM set_config('tempa.audit_purge', p_tenant, true);
    DELETE FROM audit_log WHERE tenant_id = p_tenant;
    GET DIAGNOSTICS v_count = ROW_COUNT;
    PERFORM set_config('tempa.audit_purge', '', true);
    RETURN v_count;
END;
$$
"""


def upgrade() -> None:
    op.add_column(
        "tenants", sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'active'"))
    )
    op.add_column("tenants", sa.Column("status_reason", sa.Text(), nullable=True))
    op.add_column("tenants", sa.Column("status_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("tenant_status", "tenants", "status IN ('active', 'suspended', 'deleting')")

    op.create_table(
        "telemetry_deletions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("requested_by", sa.Text(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_telemetry_deletions_tenant_id", "telemetry_deletions", ["tenant_id"])
    op.execute(
        f"CREATE POLICY system_only ON telemetry_deletions FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM})"
    )
    op.execute("ALTER TABLE telemetry_deletions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE telemetry_deletions FORCE ROW LEVEL SECURITY")

    op.execute(APPEND_ONLY_EXCEPT_PURGE)
    op.execute(PURGE)
    op.execute("REVOKE EXECUTE ON FUNCTION purge_tenant_audit_log(text) FROM PUBLIC")
    app_role = os.environ.get("TEMPA_DB_APP_ROLE")
    if app_role:
        op.execute(f'GRANT EXECUTE ON FUNCTION purge_tenant_audit_log(text) TO "{app_role}"')


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS purge_tenant_audit_log(text)")
    op.execute(APPEND_ONLY)
    op.drop_index("ix_telemetry_deletions_tenant_id", table_name="telemetry_deletions")
    op.drop_table("telemetry_deletions")
    op.drop_constraint("tenant_status", "tenants", type_="check")
    op.drop_column("tenants", "status_changed_at")
    op.drop_column("tenants", "status_reason")
    op.drop_column("tenants", "status")
