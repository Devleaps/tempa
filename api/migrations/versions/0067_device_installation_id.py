"""devices, device_authorizations: the installation ID the CLI sends

Revision ID: 0067
Revises: 0066
Create Date: 2026-12-27

`devices.installation_id` says which installation of the CLI a login is on, so several logins on one machine show
as one device and a new login there replaces the previous one. A random UUID the CLI made; not from the hardware.
`device_authorizations.installation_id` carries it from the code request to the login.

Nullable: a login of an older CLI has none until the first heartbeat of an updated one. Covered by the tables'
row-level security policies. Additive and idempotent. Downgrade drops the columns.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0067"
down_revision: str | None = "0066"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("devices", "device_authorizations")


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS installation_id UUID")


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS installation_id")
