"""verified domains and joining a tenant by e-mail domain

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-01

TEMPA-065.

- `tenant_domains`: an e-mail domain a tenant claims, with the token of its DNS TXT record, its status
  (`pending`, `verified`, `lapsed`), join policy (`off`, `join`, `approval`) and default node. Unique per
  tenant; across tenants a partial unique index (`uq_tenant_domains_verified`) lets at most one tenant hold a
  domain as verified, while claims may be pending in several. The index works under row-level security: a
  tenant cannot see the other tenant's row, but cannot verify the domain next to it either.
- `join_requests`: what a domain join did for a person in a tenant (`joined`, or a request that is `pending`
  until an admin approves or denies it). One per user per tenant.

Both are tenant tables: a tenant column and the `tenant_isolation` policy like every tenant table, forced.
Idempotent: tables and indexes are created when missing, the policies dropped and recreated. Downgrade drops
both tables (claims, verifications and join requests are lost; roles granted through them stay).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DOMAIN_STATUSES = ("pending", "verified", "lapsed")
JOIN_POLICIES = ("off", "join", "approval")
REQUEST_STATUSES = ("pending", "approved", "denied", "joined")
POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "tenant_domains" not in tables:
        op.create_table(
            "tenant_domains",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("domain", sa.String(length=253), nullable=False),
            sa.Column("token", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("join_policy", sa.String(length=16), server_default="off", nullable=False),
            sa.Column("default_node_id", sa.Uuid(), nullable=True),
            sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("check_error", sa.Text(), nullable=True),
            sa.Column("created_by", sa.Text(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint(_in("status", DOMAIN_STATUSES), name="tenant_domain_status"),
            sa.CheckConstraint(_in("join_policy", JOIN_POLICIES), name="tenant_domain_join_policy"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["default_node_id"], ["nodes.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", "domain"),
        )
        op.create_index(
            "uq_tenant_domains_verified",
            "tenant_domains",
            ["domain"],
            unique=True,
            postgresql_where=sa.text("status = 'verified'"),
        )
    if "join_requests" not in tables:
        op.create_table(
            "join_requests",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Uuid(), nullable=False),
            sa.Column("domain_id", sa.Uuid(), nullable=True),
            sa.Column("email", sa.Text(), nullable=False),
            sa.Column("node_id", sa.Uuid(), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("decided_by", sa.Text(), nullable=True),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint(_in("status", REQUEST_STATUSES), name="join_request_status"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["domain_id"], ["tenant_domains.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["node_id"], ["nodes.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", "user_id"),
        )
        op.create_index("ix_join_requests_node_id", "join_requests", ["node_id"])

    for table in ("tenant_domains", "join_requests"):
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("join_requests")
    op.drop_table("tenant_domains")
