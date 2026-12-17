"""usage metering: daily usage per tenant, and the decide calls it counts

Revision ID: 0031
Revises: 0030
Create Date: 2026-11-02

TEMPA-072. `usage_daily`: one row per tenant, day (UTC) and metric (`active_developers`,
`active_developers_month`, `telemetry_events`, `decide_calls`), written by the metering job with an upsert
that replaces the value, so a day can be metered again without counting twice. `decide_tally`: the
`POST /v1/decide` calls per tenant, day and person (the telemetry pseudonym, never a name), the only record of
those calls. Both are tenant tables with the forced `tenant_isolation` policy, in the tenant delete;
`usage_daily` is in the export, the tally is not.

Additive only; downgrade drops both tables (the metered history is lost, nothing else).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
METRICS = ("active_developers", "active_developers_month", "telemetry_events", "decide_calls")


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "usage_daily" not in tables:
        op.create_table(
            "usage_daily",
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("metric", sa.String(length=32), nullable=False),
            sa.Column("value", sa.BigInteger(), nullable=False),
            sa.Column(
                "computed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint(
                f"metric IN ({', '.join(repr(m) for m in METRICS)})", name="usage_daily_metric"
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("tenant_id", "day", "metric"),
        )
        op.create_index("ix_usage_daily_day", "usage_daily", ["day"])
    if "decide_tally" not in tables:
        op.create_table(
            "decide_tally",
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("user_hash", sa.String(length=64), nullable=False),
            sa.Column("calls", sa.BigInteger(), nullable=False),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("tenant_id", "day", "user_hash"),
        )
        op.create_index("ix_decide_tally_day", "decide_tally", ["day"])
    for table in ("usage_daily", "decide_tally"):
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS decide_tally")
    op.execute("DROP TABLE IF EXISTS usage_daily")
