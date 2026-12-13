"""device code entries: how often a device code was entered on the device page

Revision ID: 0051
Revises: 0053
Create Date: 2026-11-07

TEMPA-235. `device_authorizations.entries` counts the times the user code was entered on `/device`; past a few
the authorization is refused for good (`tempa login` makes a new code), so one code cannot be tried from many
browsers. The `device_authorizations` row policy (0005) covers the column, and the app role's grants (0044)
cover new columns of an existing table.

Additive only and idempotent; downgrade drops the column.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0051"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE device_authorizations ADD COLUMN IF NOT EXISTS entries INTEGER NOT NULL DEFAULT 0"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE device_authorizations DROP COLUMN IF EXISTS entries")
