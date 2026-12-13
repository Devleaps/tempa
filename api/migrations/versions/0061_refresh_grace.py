"""refresh grace: a session remembers the refresh token its last rotation replaced, and when

Revision ID: 0061
Revises: 0055
Create Date: 2026-11-14

`user_sessions.previous_refresh_jti` and `rotated_at` (`services/user_sessions.py` `rotate`): for a few seconds
after a rotation (`TEMPA_REFRESH_GRACE_SECONDS`) the token it replaced is answered with the session's current
refresh token instead of ending the sign-in, so two requests of one browser tab that refresh at once do not
log the person out. Both are NULL for a session that has not rotated since this migration: its next reuse is
still reuse. The `system_only` row policy (0049) covers the columns, and the app role's grants (0044) cover
new columns of an existing table. The CLI's `refresh_tokens` need no column: `used_at` says it all.

Additive only and idempotent; downgrade drops the columns.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0061"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE user_sessions ADD COLUMN IF NOT EXISTS previous_refresh_jti VARCHAR(64)")
    op.execute("ALTER TABLE user_sessions ADD COLUMN IF NOT EXISTS rotated_at TIMESTAMP WITH TIME ZONE")


def downgrade() -> None:
    op.execute("ALTER TABLE user_sessions DROP COLUMN IF EXISTS rotated_at")
    op.execute("ALTER TABLE user_sessions DROP COLUMN IF EXISTS previous_refresh_jti")
