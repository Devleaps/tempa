"""config sync runs: the history of a tenant's config syncs, and webhook deliveries deduplicated

Revision ID: 0029
Revises: 0028
Create Date: 2026-11-02

TEMPA-081. `config_sync_runs`: one row per sync a person or a webhook asked for (a "sync now", a push webhook
delivery, queued first and finished by the sync), and per catch-up poll that did something (a new version or an
error; an unchanged head is not kept). tempa-web shows the last ones with their outcome and error; the replicas
share them, where the in-process tracker (TEMPA-057) knows only its own runs.

A push webhook's delivery id (GitHub's `X-GitHub-Delivery`, GitLab's `X-Gitlab-Event-UUID`, Bitbucket's
`X-Request-UUID`, ...) is unique per tenant (a partial unique index), so a redelivered webhook makes no second
sync. A tenant table with the forced `tenant_isolation` policy, in the tenant export and delete.

Additive only; downgrade drops the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLE = "config_sync_runs"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("trigger", sa.String(length=16), nullable=False),
            sa.Column("sender", sa.String(length=16), nullable=True),
            sa.Column("delivery_id", sa.String(length=200), nullable=True),
            sa.Column("ref", sa.Text(), nullable=True),
            sa.Column("outcome", sa.String(length=16), nullable=False),
            sa.Column("version", sa.Text(), nullable=True),
            sa.Column("status", sa.String(length=16), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("actor", sa.Text(), nullable=True),
            sa.Column("replica", sa.String(length=255), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "trigger IN ('catch_up', 'webhook', 'manual')", name="config_sync_run_trigger"
            ),
            sa.CheckConstraint(
                "outcome IN ('queued', 'ingested', 'up_to_date', 'skipped', 'ignored', 'error')",
                name="config_sync_run_outcome",
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_config_sync_runs_tenant", TABLE, ["tenant_id", "created_at"])
        op.create_index(
            "uq_config_sync_runs_delivery",
            TABLE,
            ["tenant_id", "delivery_id"],
            unique=True,
            postgresql_where=sa.text("delivery_id IS NOT NULL"),
        )
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {TABLE}")
    op.execute(f"CREATE POLICY {POLICY} ON {TABLE} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
