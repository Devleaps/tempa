"""device login confirmation: where a device code was asked from, and the confirmation of a sign-in

Revision ID: 0047
Revises: 0046
Create Date: 2026-11-07

TEMPA-211. A sign-in on the device page no longer approves the device at once: it shows a confirmation page
(device, OS, the address that asked for the code and when) and only a POST from that page, in the browser that
entered the code, approves it. Two columns on `device_authorizations`:

- `requested_ip`: the client address that asked for the code (`POST /v1/device/code`), shown on the
  confirmation page; cleared when the authorization is approved, refused or used.
- `confirm_hash`: the hash of the one-time token the confirmation page carries, set when the sign-in
  completes. NULL: nobody has signed in for the code yet.

The `device_authorizations` row policy (0005) covers both columns, and the app role's grants (0044) cover new
columns of an existing table. Additive only and idempotent; downgrade drops the columns.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE device_authorizations ADD COLUMN IF NOT EXISTS requested_ip VARCHAR(64)")
    op.execute("ALTER TABLE device_authorizations ADD COLUMN IF NOT EXISTS confirm_hash VARCHAR(64)")


def downgrade() -> None:
    op.execute("ALTER TABLE device_authorizations DROP COLUMN IF EXISTS confirm_hash")
    op.execute("ALTER TABLE device_authorizations DROP COLUMN IF EXISTS requested_ip")
