"""device authorization tenant comes from the sign-in

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-31

TEMPA-050: a device authorization starts before anyone has signed in, so its tenant is unknown until the
sign-in on the verification page sets it. Dropping NOT NULL is idempotent. Downgrading drops the authorizations
nobody signed in to (they live ten minutes) before restoring the constraint.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("device_authorizations", "tenant_id", existing_type=sa.String(length=64), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM device_authorizations WHERE tenant_id IS NULL")
    op.alter_column("device_authorizations", "tenant_id", existing_type=sa.String(length=64), nullable=False)
