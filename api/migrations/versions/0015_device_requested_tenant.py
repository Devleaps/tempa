"""device authorizations: the tenant asked for

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-01

TEMPA-113. `device_authorizations.requested_tenant`: the tenant `tempa login --tenant <id>` asked for with the
device code. The verification page names it, and the sign-in may approve the device for that tenant only.

Nullable (no tenant asked for: as before) and covered by the table's row-level security policy (0005): an
authorization without a tenant is reachable in the system context only. Downgrade drops the column; codes
issued with a tenant then behave like plain ones (they live ten minutes).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("device_authorizations", sa.Column("requested_tenant", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("device_authorizations", "requested_tenant")
