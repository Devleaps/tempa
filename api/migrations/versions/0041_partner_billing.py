"""partner billing: who pays for a partner's client, and the partner's seat breakdown

Revision ID: 0041
Revises: 0040
Create Date: 2026-11-02

TEMPA-170. `tenants.billed_to`: `client` (the default: a client pays for itself) or `partner` (wholesale: its
active developers count in its partner's seats), with a check. `billing_seat_reports.breakdown`: a partner's
report per tenant (its own and each wholesale client's active developers; counts only).

Additive and idempotent (every tenant starts `client`, as it is billed today); downgrade (to 0040) drops both columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "billed_to" not in _columns("tenants"):
        op.add_column(
            "tenants",
            sa.Column("billed_to", sa.String(16), nullable=False, server_default=sa.text("'client'")),
        )
    op.execute("ALTER TABLE tenants DROP CONSTRAINT IF EXISTS tenant_billed_to")
    op.create_check_constraint("tenant_billed_to", "tenants", "billed_to IN ('client', 'partner')")
    if "breakdown" not in _columns("billing_seat_reports"):
        op.add_column(
            "billing_seat_reports",
            sa.Column("breakdown", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        )


def downgrade() -> None:
    op.execute("ALTER TABLE billing_seat_reports DROP COLUMN IF EXISTS breakdown")
    op.execute("ALTER TABLE tenants DROP CONSTRAINT IF EXISTS tenant_billed_to")
    op.execute("ALTER TABLE tenants DROP COLUMN IF EXISTS billed_to")
