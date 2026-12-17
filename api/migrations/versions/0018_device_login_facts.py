"""devices and device authorizations: how the device's login signed in

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-01

TEMPA-067. A tenant's login policy (allowed providers, MFA required) applies to CLI devices at every refresh,
so the device remembers the login that connected it: `login_provider` (`entra`, `google`, `github`, `email`)
and `login_mfa` (the provider proved multi-factor authentication). The device authorization carries them from
the sign-in on the verification page to the CLI's token request.

Nullable: a device connected before this revision has no recorded login. The policy counts its provider as
allowed and its MFA as not proven (a tenant that requires MFA makes it log in again). Covered by the tables'
row-level security policies (0005). Downgrade drops the columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("devices", "device_authorizations")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("login_provider", sa.String(length=32), nullable=True))
        op.add_column(table, sa.Column("login_mfa", sa.Boolean(), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        op.drop_column(table, "login_mfa")
        op.drop_column(table, "login_provider")
