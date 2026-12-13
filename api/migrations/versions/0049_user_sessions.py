"""user sessions: revocable Tempa sign-ins, rotating refresh tokens, login codes spent on every replica

Revision ID: 0049
Revises: 0048
Create Date: 2026-11-07

TEMPA-229. Google, GitHub and e-mail sign-ins get Tempa-issued tokens, which were stateless:

- `user_sessions`: one row per sign-in, its id the tokens' `sid` claim. `revoked_at` ends it (signing out, or
  an old refresh token used again); `refresh_jti` is the one refresh token that still works.
- `spent_login_codes`: the `jti` of every redeemed login code until it expired, so a code works once across
  replicas (it was kept in one process's memory).

Both are global tables (no tenant): row-level security forced with the `system_only` policy, like
`email_logins`. Rows are deleted a day after they ended (`services/user_sessions.py`). The app role gets its
grants from `tempa_grant_app_role` after the upgrade (0044). Idempotent; downgrade drops the tables (every
Tempa-issued sign-in then works statelessly again until it ends).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "current_setting('tempa.system', true) = 'on'"


def _system_only(table: str) -> None:
    op.execute(f"DROP POLICY IF EXISTS system_only ON {table}")
    op.execute(f"CREATE POLICY system_only ON {table} FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM})")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "user_sessions" not in tables:
        op.create_table(
            "user_sessions",
            sa.Column("sid", sa.String(length=64), nullable=False),
            sa.Column("refresh_jti", sa.String(length=64), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.PrimaryKeyConstraint("sid"),
        )
        op.create_index("ix_user_sessions_expires_at", "user_sessions", ["expires_at"])
    if "spent_login_codes" not in tables:
        op.create_table(
            "spent_login_codes",
            sa.Column("jti", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("jti"),
        )
    _system_only("user_sessions")
    _system_only("spent_login_codes")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS spent_login_codes")
    op.execute("DROP TABLE IF EXISTS user_sessions")
