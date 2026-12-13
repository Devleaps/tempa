"""signups: organisations created through self-serve signup, and the per-account allowance

Revision ID: 0036
Revises: 0034
Create Date: 2026-11-02

TEMPA-105. `signups`: which account created which tenant through self-serve signup, for the per-account
allowance and the installation's daily cap. Global (an account is not a tenant's), so it is system-only like
`email_logins`: row-level security forced with the `system_only` policy; tempa-api reads and writes it in
reviewed system contexts only. A row goes with its tenant or its account (`ON DELETE CASCADE`).

`accounts.signup_limit`: how many organisations an account may create through signup, set by an operator;
NULL is the installation's default (`TEMPA_SIGNUP_TENANTS_PER_ACCOUNT`). The `accounts` policies (0007) cover
the column.

Additive only and idempotent; downgrade drops both (allowances are lost, the tenants stay).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0036"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "current_setting('tempa.system', true) = 'on'"
TABLE = "signups"


def upgrade() -> None:
    op.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS signup_limit INTEGER")
    op.execute(
        """
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'account_signup_limit') THEN
                ALTER TABLE accounts ADD CONSTRAINT account_signup_limit
                    CHECK (signup_limit IS NULL OR signup_limit >= 0);
            END IF;
        END $$
        """
    )
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("account_id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", name="uq_signups_tenant_id"),
        )
        op.create_index("ix_signups_account_id", TABLE, ["account_id"])
        op.create_index("ix_signups_created_at", TABLE, ["created_at"])
    op.execute(f"DROP POLICY IF EXISTS system_only ON {TABLE}")
    op.execute(f"CREATE POLICY system_only ON {TABLE} FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
    op.execute("ALTER TABLE accounts DROP CONSTRAINT IF EXISTS account_signup_limit")
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS signup_limit")
