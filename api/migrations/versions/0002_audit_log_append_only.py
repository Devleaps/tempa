"""audit_log is append-only

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-17

A trigger rejects UPDATE, DELETE and TRUNCATE for every role, the table owner included, and the grants
are revoked from PUBLIC. When TEMPA_DB_APP_ROLE names the role tempa-api connects as in production, that
role gets SELECT and INSERT only.
"""

import os
from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION audit_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_log is append-only (% is not allowed)', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER audit_log_no_update_delete BEFORE UPDATE OR DELETE ON audit_log "
        "FOR EACH ROW EXECUTE FUNCTION audit_log_append_only()"
    )
    op.execute(
        "CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log "
        "FOR EACH STATEMENT EXECUTE FUNCTION audit_log_append_only()"
    )
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM PUBLIC")
    app_role = os.environ.get("TEMPA_DB_APP_ROLE")
    if app_role:
        op.execute(f'REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM "{app_role}"')
        op.execute(f'GRANT SELECT, INSERT ON audit_log TO "{app_role}"')
        op.execute(f'GRANT USAGE ON SEQUENCE audit_log_id_seq TO "{app_role}"')
    op.create_index("ix_audit_log_tenant_at", "audit_log", ["tenant_id", "at"])
    op.create_index("ix_audit_log_node_path", "audit_log", ["node_path"], postgresql_using="gist")


def downgrade() -> None:
    op.drop_index("ix_audit_log_node_path", "audit_log")
    op.drop_index("ix_audit_log_tenant_at", "audit_log")
    op.execute("DROP TRIGGER audit_log_no_truncate ON audit_log")
    op.execute("DROP TRIGGER audit_log_no_update_delete ON audit_log")
    op.execute("DROP FUNCTION audit_log_append_only()")
