"""installation: the installation's own random id, for the opt-in status report (TEMPA-346)

Revision ID: 0066
Revises: 0065
Create Date: 2026-12-01

`installation` holds one row (`singleton` is always true): a random UUID made once, which the status report to
Devleaps carries (docs/operations.md "Status report"). It names no customer, tenant or host. Global, so
system-only like `incidents`: row-level security forced with the `system_only` policy.

Additive and idempotent; downgrade drops the table (a later upgrade makes a new id).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0066"
down_revision: str | None = "0065"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "current_setting('tempa.system', true) = 'on'"
TABLE = "installation"


def upgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("singleton", sa.Boolean(), server_default=sa.text("true"), nullable=False),
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint("singleton", name="installation_singleton"),
            sa.PrimaryKeyConstraint("singleton"),
        )
    op.execute(f"DROP POLICY IF EXISTS system_only ON {TABLE}")
    op.execute(f"CREATE POLICY system_only ON {TABLE} FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(f"INSERT INTO {TABLE} (singleton, id) VALUES (true, gen_random_uuid()) ON CONFLICT DO NOTHING")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
