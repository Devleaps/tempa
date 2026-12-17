"""mcp credential origin: an MCP credential is only sent to the address it was set for

Revision ID: 0050
Revises: 0047
Create Date: 2026-11-07

TEMPA-220 (SEC-A7). `tenant_secrets.allowed_origin` (`https://host[:port]`) is recorded when an
`mcp_credential:<endpoint>` is set; `POST /v1/mcp/session` refuses to hand the credential out when the
endpoint's url (which a config draft or push can change) points at another origin. NULL for every other kind,
and for MCP credentials set before this migration: those are only handed out for the url the tenant's
platform settings (`mcp_urls`) give the endpoint, until a platform owner sets them again. The `tenant_secrets`
row policy covers the new column, and the app role's grants (0044) cover new columns of an existing table.

Additive only and idempotent; downgrade drops the column.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0050"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE tenant_secrets ADD COLUMN IF NOT EXISTS allowed_origin TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE tenant_secrets DROP COLUMN IF EXISTS allowed_origin")
