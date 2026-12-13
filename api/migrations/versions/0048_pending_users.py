"""pending users: people not admitted to a tenant yet get no access

Revision ID: 0048
Revises: 0051 (the head when this shipped: 0047, 0050, 0053, 0051)
Create Date: 2026-11-07

TEMPA-216. A sign-in that reaches a tenant only through a domain join waiting for approval, or through an
invite link the person has not accepted, used to create a user with access. `users.pending_since` marks such a
user; every route refuses them until they hold a role (an approved join, an accepted invite, a grant).

Backfill: a user with a join request that is still pending or was denied, and no role at all, is pending
since that request. Users who followed an invite link for another address and never accepted it cannot be
told apart from role-less members, so they stay as they are.

The `users` row policy (0005) covers the column, and the app role's grants (0044) cover new columns of an
existing table. Idempotent; downgrade drops the column (pending people get access again).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0048"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS pending_since TIMESTAMPTZ")
    op.execute(
        "UPDATE users u SET pending_since = j.created_at FROM join_requests j "
        "WHERE j.user_id = u.id AND j.tenant_id = u.tenant_id AND j.status IN ('pending', 'denied') "
        "AND u.pending_since IS NULL AND NOT EXISTS (SELECT 1 FROM members m WHERE m.user_id = u.id)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS pending_since")
