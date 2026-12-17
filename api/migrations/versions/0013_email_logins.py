"""e-mail sign-in requests

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-01

TEMPA-063. `email_logins`: one row per requested e-mail sign-in (a one-time link and 6-digit code, valid 15
minutes). The link's token is stored as its SHA-256, the code as an HMAC with the row id, the address as an
HMAC (`email_hash`, for the per-address limit on wrong codes) and in clear only when a mail was sent to it.
Redeeming locks the row and sets `used_at`, so no replica accepts a link or code twice.

A global table without a tenant (nobody is signed in to a tenant yet): row-level security forced with the
`system_only` policy, like `identities`. Idempotent: the table is created when missing, the policy dropped and
recreated. Downgrade drops the table (pending sign-ins are lost; people ask for a new link).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "current_setting('tempa.system', true) = 'on'"


def upgrade() -> None:
    if "email_logins" not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            "email_logins",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("email_hash", sa.String(length=64), nullable=False),
            sa.Column("email", sa.Text(), nullable=True),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("code_hash", sa.String(length=64), nullable=False),
            sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("token_hash"),
        )
        op.create_index("ix_email_logins_email_hash", "email_logins", ["email_hash", "created_at"])
    op.execute("DROP POLICY IF EXISTS system_only ON email_logins")
    op.execute(f"CREATE POLICY system_only ON email_logins FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM})")
    op.execute("ALTER TABLE email_logins ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE email_logins FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("email_logins")
