"""billing plan changes: trials, a downgrade waiting for the period end, and the grace after cancellation

Revision ID: 0039
Revises: 0037
Create Date: 2026-11-02

TEMPA-074. Columns on `billing_accounts`: `trial_end` and `trial_used` (one trial per tenant), `pending_plan`,
`pending_interval` and `pending_at` (a downgrade applied at the paid period's end), and `plan_until` (after a
subscription ended, the plan stays until then: the plan's `cancel_grace_days` in the catalogue). The table's
row-level security (0034) covers them.

Additive and idempotent; downgrade drops the columns (a waiting downgrade is forgotten; Stripe keeps the
subscription as it is).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("trial_end", "trial_used", "pending_plan", "pending_interval", "pending_at", "plan_until")


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("billing_accounts")}
    new = {
        "trial_end": sa.Column("trial_end", sa.DateTime(timezone=True), nullable=True),
        "trial_used": sa.Column("trial_used", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        "pending_plan": sa.Column("pending_plan", sa.String(32), nullable=True),
        "pending_interval": sa.Column("pending_interval", sa.String(8), nullable=True),
        "pending_at": sa.Column("pending_at", sa.DateTime(timezone=True), nullable=True),
        "plan_until": sa.Column("plan_until", sa.DateTime(timezone=True), nullable=True),
    }
    for name, column in new.items():
        if name not in columns:
            op.add_column("billing_accounts", column)


def downgrade() -> None:
    for name in reversed(COLUMNS):
        op.execute(f"ALTER TABLE billing_accounts DROP COLUMN IF EXISTS {name}")
