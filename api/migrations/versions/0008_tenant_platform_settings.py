"""per-tenant platform settings next to the config-owned ones

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-01

TEMPA-052. `tenants.settings` keeps the keys the tenant's config repo owns (every publish rewrites them: profile
TTL, retention, default node); the new `tenants.platform_settings` holds the keys the platform owns (config
source, Entra directories, MCP url overrides, bootstrap admins, feature flags). Two columns instead of one
merged document: a publish replaces its own column whole and can never drop or shadow a platform key, and the
`tenants` row's row-level security policy (0005) covers the new column without a new table or policy.

The Entra directories a tenant claims (`entra_tenant_ids`, TEMPA-050) move from `settings` to
`platform_settings` (only rows that have the key are touched). Downgrade moves them back and drops the column; the other platform keys are lost (the old code ignores them, and
the home tenant falls back to its environment variables again).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("platform_settings", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.execute(
        """
        UPDATE tenants
           SET platform_settings = platform_settings
                   || jsonb_build_object('entra_tenant_ids', settings -> 'entra_tenant_ids'),
               settings = settings - 'entra_tenant_ids'
         WHERE settings ? 'entra_tenant_ids'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE tenants
           SET settings = settings
                   || jsonb_build_object('entra_tenant_ids', platform_settings -> 'entra_tenant_ids')
         WHERE platform_settings ? 'entra_tenant_ids'
        """
    )
    op.drop_column("tenants", "platform_settings")
