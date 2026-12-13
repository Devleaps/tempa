"""config rollouts and kill switches: a version staged on some nodes first, and the fallback per tenant or node

Revision ID: 0042
Revises: 0041
Create Date: 2026-11-04

TEMPA-091.

- `config_rollouts`: a validated version (status `valid`, not live) staged on a set of canary nodes and their
  subtrees, until it is promoted to everyone or aborted. At most one `active` rollout per tenant (a partial
  unique index).
- `config_kill_switches`: a tenant (`node` null) or a node and its subtree served the last known good version
  (`last_good`, the version it falls back to) or a safe minimal profile (`minimal`) instead of what the config
  says, until released. At most one engaged switch per tenant and node (a partial unique index over the rows
  not released).

Both are tenant tables with the forced `tenant_isolation` policy, in the tenant export and delete. Additive
only; downgrade drops the tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
ROLLOUTS = "config_rollouts"
SWITCHES = "config_kill_switches"


def _isolate(table: str) -> None:
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
    op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def _created() -> sa.Column[sa.DateTime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if ROLLOUTS not in tables:
        op.create_table(
            ROLLOUTS,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("version_id", sa.Uuid(), nullable=False),
            sa.Column("base_version_id", sa.Uuid(), nullable=True),
            sa.Column("nodes", postgresql.JSONB(), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("created_by", sa.Text(), nullable=False),
            _created(),
            sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("ended_by", sa.Text(), nullable=True),
            sa.Column("end_reason", sa.Text(), nullable=True),
            sa.CheckConstraint("status IN ('active', 'promoted', 'aborted')", name="config_rollout_status"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["version_id"], ["config_versions.id"]),
            sa.ForeignKeyConstraint(["base_version_id"], ["config_versions.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_config_rollouts_tenant", ROLLOUTS, ["tenant_id", "created_at"])
        op.create_index(
            "uq_config_rollouts_active",
            ROLLOUTS,
            ["tenant_id"],
            unique=True,
            postgresql_where=sa.text("status = 'active'"),
        )
    if SWITCHES not in tables:
        op.create_table(
            SWITCHES,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("node", sa.String(length=128), nullable=True),
            sa.Column("mode", sa.String(length=16), nullable=False),
            sa.Column("fallback_version_id", sa.Uuid(), nullable=True),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("created_by", sa.Text(), nullable=False),
            _created(),
            sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("released_by", sa.Text(), nullable=True),
            sa.CheckConstraint("mode IN ('last_good', 'minimal')", name="config_kill_switch_mode"),
            sa.CheckConstraint(
                "mode <> 'last_good' OR fallback_version_id IS NOT NULL", name="config_kill_switch_fallback"
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["fallback_version_id"], ["config_versions.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_config_kill_switches_tenant", SWITCHES, ["tenant_id", "created_at"])
        op.create_index(
            "uq_config_kill_switches_engaged",
            SWITCHES,
            ["tenant_id", sa.text("coalesce(node, '')")],
            unique=True,
            postgresql_where=sa.text("released_at IS NULL"),
        )
    _isolate(ROLLOUTS)
    _isolate(SWITCHES)


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {SWITCHES}")
    op.execute(f"DROP TABLE IF EXISTS {ROLLOUTS}")
