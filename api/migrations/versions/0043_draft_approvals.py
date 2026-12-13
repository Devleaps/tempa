"""draft approvals: who approved which revision of a config draft, and who changed it

Revision ID: 0043
Revises: 0042
Create Date: 2026-11-04

TEMPA-088. A managed tenant may require approvals before a draft is published (`publish_approvals` in its
platform settings). `config_draft_approvals` keeps one row per approval: the draft, the revision it was given
for (a later change makes it stale), the approver and when it was withdrawn. At most one live approval per
draft, revision and approver (a partial unique index). A tenant table with the forced `tenant_isolation`
policy, in the tenant export and delete.

`config_drafts.editors`: everyone who changed the draft (its author first), so nobody approves their own
change. Existing drafts get their author and last editor.

Additive only; downgrade drops the table and the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLE = "config_draft_approvals"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "editors" not in {c["name"] for c in inspector.get_columns("config_drafts")}:
        op.add_column(
            "config_drafts",
            sa.Column("editors", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        )
        op.execute(
            "UPDATE config_drafts SET editors = (SELECT coalesce(jsonb_agg(DISTINCT e), '[]'::jsonb) FROM "
            "unnest(ARRAY[created_by, updated_by]) AS e WHERE e IS NOT NULL)"
        )
    if TABLE not in set(inspector.get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("draft_id", sa.Uuid(), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False),
            sa.Column("approver", sa.Text(), nullable=False),
            sa.Column("comment", sa.Text(), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["draft_id"], ["config_drafts.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_config_draft_approvals_draft", TABLE, ["tenant_id", "draft_id"])
        op.create_index(
            "uq_config_draft_approvals_live",
            TABLE,
            ["draft_id", "revision", "approver"],
            unique=True,
            postgresql_where=sa.text("withdrawn_at IS NULL"),
        )
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {TABLE}")
    op.execute(f"CREATE POLICY {POLICY} ON {TABLE} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
    op.execute("ALTER TABLE config_drafts DROP COLUMN IF EXISTS editors")
