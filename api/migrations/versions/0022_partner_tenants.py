"""partner tenants: tenant kind and partner, partner-sourced roles, partner_admin, directory requests

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-01

TEMPA-168. A partner tenant (Devleaps) creates and manages client tenants:

- `tenants.kind` (`standard`, `partner`; operators set it) and `tenants.partner_id`, the partner that manages
  the tenant (one level: a client is never a partner, which the app checks). `tenants.suspended_by` says who
  suspended a tenant (`operator` or `partner`), so a partner never lifts an operator's suspension; tenants that
  are suspended now were suspended by an operator. The `tenants` row's policy (0005) covers the new columns:
  a tenant still sees its own row only; partners reach their clients through reviewed helpers
  (`services/partners.py`), never through a wider policy.
- `members.source` gains `partner` (a role a partner gave one of its people in a client) and the role checks
  of `members` and `invitations` gain `partner_admin` (the partner tenant's role for managing its clients).
- `directory_requests`: an Entra directory a partner asked for one of its clients; an operator approves or
  denies it (directories stay operator-only). A tenant table of the client (`tenant_isolation`, forced).

Idempotent: columns, constraints, the table and its index are created when missing, the policy is dropped and
recreated. Downgrade removes partner-sourced roles and `partner_admin` roles and invites (they cannot exist
before), then the table, the columns and the wider checks.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_ROLES = ("platform_owner", "node_admin", "team_lead", "standards_owner", "auditor", "developer")
ROLES = (*OLD_ROLES, "partner_admin")
OLD_SOURCES = ("config", "manual", "demo")
SOURCES = (*OLD_SOURCES, "partner")
KINDS = ("standard", "partner")
SUSPENDERS = ("operator", "partner")
REQUEST_STATUSES = ("pending", "approved", "denied")
POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _replace_check(table: str, name: str, condition: str) -> None:
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    op.create_check_constraint(name, table, condition)


def upgrade() -> None:
    columns = _columns("tenants")
    if "kind" not in columns:
        op.add_column(
            "tenants",
            sa.Column("kind", sa.String(16), nullable=False, server_default=sa.text("'standard'")),
        )
    if "partner_id" not in columns:
        op.add_column("tenants", sa.Column("partner_id", sa.String(64), nullable=True))
        op.create_foreign_key("fk_tenants_partner", "tenants", "tenants", ["partner_id"], ["id"])
        op.create_index("ix_tenants_partner_id", "tenants", ["partner_id"])
    if "suspended_by" not in columns:
        op.add_column("tenants", sa.Column("suspended_by", sa.String(16), nullable=True))
        op.execute("UPDATE tenants SET suspended_by = 'operator' WHERE status = 'suspended'")
    _replace_check("tenants", "tenant_kind", _in("kind", KINDS))
    _replace_check(
        "tenants", "tenant_suspended_by", f"suspended_by IS NULL OR {_in('suspended_by', SUSPENDERS)}"
    )
    _replace_check("tenants", "tenant_partner_not_self", "partner_id IS NULL OR partner_id <> id")

    _replace_check("members", "member_role", _in("role", ROLES))
    _replace_check("members", "member_source", _in("source", SOURCES))
    _replace_check("invitations", "invitation_role", _in("role", ROLES))

    if "directory_requests" not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            "directory_requests",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("partner_id", sa.String(length=64), nullable=False),
            sa.Column("directory", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("requested_by", sa.Text(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("decided_by", sa.Text(), nullable=True),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.CheckConstraint(_in("status", REQUEST_STATUSES), name="directory_request_status"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "uq_directory_requests_pending",
            "directory_requests",
            ["tenant_id", "directory"],
            unique=True,
            postgresql_where=sa.text("status = 'pending'"),
        )
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON directory_requests")
    op.execute(
        f"CREATE POLICY {POLICY} ON directory_requests FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})"
    )
    op.execute("ALTER TABLE directory_requests ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE directory_requests FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("directory_requests")
    op.execute("DELETE FROM members WHERE source = 'partner' OR role = 'partner_admin'")
    op.execute("DELETE FROM invitations WHERE role = 'partner_admin'")
    _replace_check("invitations", "invitation_role", _in("role", OLD_ROLES))
    _replace_check("members", "member_source", _in("source", OLD_SOURCES))
    _replace_check("members", "member_role", _in("role", OLD_ROLES))
    for name in ("tenant_partner_not_self", "tenant_suspended_by", "tenant_kind"):
        op.execute(f"ALTER TABLE tenants DROP CONSTRAINT IF EXISTS {name}")
    op.drop_column("tenants", "suspended_by")
    op.drop_index("ix_tenants_partner_id", table_name="tenants")
    op.drop_constraint("fk_tenants_partner", "tenants", type_="foreignkey")
    op.drop_column("tenants", "partner_id")
    op.drop_column("tenants", "kind")
