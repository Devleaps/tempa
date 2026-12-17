"""funnel daily: how often a funnel step happened per day, counts only

Revision ID: 0040
Revises: 0039
Create Date: 2026-11-02

TEMPA-108. `funnel_daily`: one row per day (UTC) and step with a count, for the funnel steps nothing else
records: visits to the public pages (`visit_home`, `visit_pricing`, `visit_signup`) and `signup_started`. No
column for an address, a user agent, a tenant or a person. Signups completed, CLIs installed and first
decisions are derived from `signups`, `devices` and `decide_tally` instead. Global, so it is system-only like
`incidents`: row-level security forced with the `system_only` policy.

Additive only and idempotent; downgrade drops the table (the counts so far are lost).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "current_setting('tempa.system', true) = 'on'"
TABLE = "funnel_daily"
STEPS = "'visit_home', 'visit_pricing', 'visit_signup', 'signup_started'"


def upgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("step", sa.String(length=32), nullable=False),
            sa.Column("count", sa.BigInteger(), nullable=False),
            sa.CheckConstraint(f"step IN ({STEPS})", name="funnel_daily_step"),
            sa.PrimaryKeyConstraint("day", "step"),
        )
    op.execute(f"DROP POLICY IF EXISTS system_only ON {TABLE}")
    op.execute(f"CREATE POLICY system_only ON {TABLE} FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
