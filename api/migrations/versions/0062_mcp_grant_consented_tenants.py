"""mcp grant consented tenants: the tenants a person allowed an MCP connection to work in

Revision ID: 0062
Revises: 0061
Create Date: 2026-11-15

`mcp_grants.consented_tenants` (#579): the tenant ids the person ticked on the consent page, the grant's own
tenant included. The `switch_tenant` tool moves a connection only among them; a switch to another tenant
needs the person to connect again and allow it there. NULL for a grant made before this migration: it stays
in its own tenant (fail closed), so a connection that switched before has to connect again to switch. The
`tenant_isolation` row policy covers the column, and the app role's grants (0044) cover new columns of an
existing table.

Additive only and idempotent; downgrade drops the column.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0062"
down_revision: str | None = "0061"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE mcp_grants ADD COLUMN IF NOT EXISTS consented_tenants JSONB")


def downgrade() -> None:
    op.execute("ALTER TABLE mcp_grants DROP COLUMN IF EXISTS consented_tenants")
