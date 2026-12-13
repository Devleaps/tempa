"""onboarding dismissal: a tenant's platform owner put the first-run checklist away

Revision ID: 0046
Revises: 0045
Create Date: 2026-11-04

TEMPA-106. The first-run checklist (`services/onboarding.py`) is derived from devices, decide calls and config
versions; the only thing stored is that a platform owner dismissed it, and who: `tenants.onboarding_dismissed_at`
and `tenants.onboarding_dismissed_by` (an e-mail address, the audit actor). NULL: the checklist shows. The
`tenants` row policy (0005) covers both columns, and the app role's grants (0044) cover new columns of an
existing table.

Additive only and idempotent; downgrade drops the columns (every checklist shows again; the audit log keeps who
dismissed it).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS onboarding_dismissed_at TIMESTAMPTZ")
    op.execute("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS onboarding_dismissed_by TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE tenants DROP COLUMN IF EXISTS onboarding_dismissed_by")
    op.execute("ALTER TABLE tenants DROP COLUMN IF EXISTS onboarding_dismissed_at")
