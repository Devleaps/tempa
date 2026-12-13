"""tenant plan: the plan from the catalogue a tenant is on

Revision ID: 0033
Revises: 0032
Create Date: 2026-11-02

TEMPA-071. `tenants.plan`: the id of a plan in the plan catalogue (`tempa_api/plans/catalogue.yaml`), set by an
operator or by the tenant's partner; NULL means the catalogue's default plan, so no plan id is written into the
schema. The catalogue is data and its ids may change, so there is no check on the value: tempa-api validates it
when it is set and reads an unknown id as the default plan. The `tenants` row policy (0005) covers the column.

Additive only and idempotent; downgrade drops the column (every tenant back on the default plan; the audit log
keeps who set which plan).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS plan VARCHAR(32)")


def downgrade() -> None:
    op.execute("ALTER TABLE tenants DROP COLUMN IF EXISTS plan")
