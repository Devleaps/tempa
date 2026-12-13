"""memberships managed in Tempa: manual roles next to config roles, invitations

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-01

TEMPA-064.

- `members`: the primary key becomes (user_id, node_id, role, source), so a role granted in Tempa (`manual`)
  and the same role from an Entra group in the config repo (`config`) are two rows. The Entra sync replaces
  only `config` rows and an admin revokes only `manual` ones, so neither can take away the other's. A check
  constraint limits `source` to `config`, `manual` and `demo` (the dev-only demo users, TEMPA-040).
- `invitations`: an invite to a node with a role, tenant-scoped (tenant column, row-level security policy
  `tenant_isolation` like every tenant table, forced). The single-use token is stored as its SHA-256 only.

Idempotent: the table, index and constraints are created when missing, the policy is dropped and recreated.
Downgrade drops `invitations`, and drops `manual` rows that duplicate a `config` row before restoring the old
primary key (the role stays, from config).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = ("platform_owner", "node_admin", "team_lead", "standards_owner", "auditor", "developer")
SOURCES = ("config", "manual", "demo")
STATUSES = ("pending", "accepted", "revoked", "expired")
POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _primary_key_columns(table: str) -> list[str]:
    return list(sa.inspect(op.get_bind()).get_pk_constraint(table)["constrained_columns"])


def _check_names(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_check_constraints(table) if c.get("name")}


def upgrade() -> None:
    if _primary_key_columns("members") != ["user_id", "node_id", "role", "source"]:
        op.drop_constraint("members_pkey", "members", type_="primary")
        op.create_primary_key("members_pkey", "members", ["user_id", "node_id", "role", "source"])
    if "member_source" not in _check_names("members"):
        op.create_check_constraint("member_source", "members", _in("source", SOURCES))

    if "invitations" not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            "invitations",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("node_id", sa.Uuid(), nullable=False),
            sa.Column("email", sa.Text(), nullable=False),
            sa.Column("role", sa.String(length=32), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("invited_by", sa.Text(), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("accepted_by", sa.Uuid(), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_by", sa.Text(), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint(_in("role", ROLES), name="invitation_role"),
            sa.CheckConstraint(_in("status", STATUSES), name="invitation_status"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["node_id"], ["nodes.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["accepted_by"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("token_hash"),
        )
        op.create_index("ix_invitations_tenant_email", "invitations", ["tenant_id", "email"])
        op.create_index("ix_invitations_node_id", "invitations", ["node_id"])

    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON invitations")
    op.execute(f"CREATE POLICY {POLICY} ON invitations FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute("ALTER TABLE invitations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE invitations FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("invitations")
    op.execute(
        "DELETE FROM members m WHERE m.source = 'manual' AND EXISTS (SELECT 1 FROM members c "
        "WHERE c.user_id = m.user_id AND c.node_id = m.node_id AND c.role = m.role AND c.source = 'config')"
    )
    op.drop_constraint("member_source", "members", type_="check")
    op.drop_constraint("members_pkey", "members", type_="primary")
    op.create_primary_key("members_pkey", "members", ["user_id", "node_id", "role"])
