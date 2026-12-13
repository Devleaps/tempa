"""library subscriptions: a tenant pins a library pack version on a node; drafts get a description

Revision ID: 0026
Revises: 0024
Create Date: 2026-11-01

TEMPA-118. `library_subscriptions`: a tenant subscribes to a library pack (TEMPA-117) on a node and pins a
version. The pack itself is materialised into the tenant's config (`packs/<id>/` with its `pack.lock`) through a
draft, so the config stays the truth; this table records the intent: which node, who, whether new versions
come in as proposals, the draft that subscribes or unsubscribes, and the open update proposal. At most one
subscription per pack and tenant that has not ended (a partial unique index). A tenant table with the forced
`tenant_isolation` policy. No foreign key to `library_packs`: a pack that goes (a partner's, with the partner)
leaves the subscription to show that.

`config_drafts.description`: what a draft is for, in more words than its title (an update proposal's
changelog).

Additive only; downgrade drops the table and the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLE = "library_subscriptions"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "description" not in {c["name"] for c in inspector.get_columns("config_drafts")}:
        op.add_column("config_drafts", sa.Column("description", sa.Text(), nullable=True))
    if TABLE not in set(inspector.get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("node_id", sa.String(length=64), nullable=False),
            sa.Column("pack_id", sa.String(length=64), nullable=False),
            sa.Column("version", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("proposals", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("draft_id", sa.Uuid(), nullable=True),
            sa.Column("proposal_draft_id", sa.Uuid(), nullable=True),
            sa.Column("proposal_version", sa.String(length=64), nullable=True),
            sa.Column("created_by", sa.Text(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint(
                "status IN ('pending', 'active', 'unsubscribing', 'ended')",
                name="library_subscription_status",
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["draft_id"], ["config_drafts.id"]),
            sa.ForeignKeyConstraint(["proposal_draft_id"], ["config_drafts.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_library_subscriptions_tenant", TABLE, ["tenant_id", "status"])
        op.create_index(
            "uq_library_subscriptions_pack",
            TABLE,
            ["tenant_id", "pack_id"],
            unique=True,
            postgresql_where=sa.text("status <> 'ended'"),
        )
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {TABLE}")
    op.execute(f"CREATE POLICY {POLICY} ON {TABLE} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
    op.execute("ALTER TABLE config_drafts DROP COLUMN IF EXISTS description")
