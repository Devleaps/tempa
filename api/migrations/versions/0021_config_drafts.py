"""config drafts: changes to a tenant's config before they are live

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-01

TEMPA-084. `config_drafts`: a working tree in the config store (`bundle_id`, no foreign key: garbage collection
keeps the trees of open drafts and may collect a discarded draft's) on top of a base version, with a revision
for optimistic concurrency, the validator's issues of the tree, and the version it was published as. A tenant
table with the forced `tenant_isolation` policy. Additive only; downgrade drops the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLE = "config_drafts"


def upgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("base_version_id", sa.Uuid(), nullable=True),
            sa.Column("bundle_id", sa.String(length=71), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("valid", sa.Boolean(), nullable=False),
            sa.Column("issues", JSONB(), nullable=False),
            sa.Column("published_version_id", sa.Uuid(), nullable=True),
            sa.Column("created_by", sa.Text(), nullable=True),
            sa.Column("updated_by", sa.Text(), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint("status IN ('open', 'published', 'discarded')", name="config_draft_status"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["base_version_id"], ["config_versions.id"]),
            sa.ForeignKeyConstraint(["published_version_id"], ["config_versions.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_config_drafts_tenant_status", TABLE, ["tenant_id", "status"])
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {TABLE}")
    op.execute(f"CREATE POLICY {POLICY} ON {TABLE} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
