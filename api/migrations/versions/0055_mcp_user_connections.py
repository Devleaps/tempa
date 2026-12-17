"""mcp user connections: each person's own OAuth sign-in to a per-user MCP endpoint, brokered by tempa-api

Revision ID: 0055
Revises: 0060
Create Date: 2026-11-07

TEMPA-283 (docs/auth.md "Signing in to MCP servers yourself").

- `mcp_oauth_clients`: tempa-api registered at an MCP server's authorization server, once per tenant, issuer
  and redirect URI; a confidential client's secret envelope-encrypted like a tenant secret.
- `mcp_user_connections`: a person's refresh token and current access token for one endpoint, each
  envelope-encrypted (AAD: tenant, user, endpoint), the origin they are bound to and whether the connection
  needs a reconnect. One per person and endpoint; gone with the user (`ON DELETE CASCADE`).
- `mcp_connect_states`: a connect flow in progress (hashed state, PKCE verifier, the person and the hash of the
  browser's binding cookie), single use and minutes long.

Three tenant tables with the forced `tenant_isolation` policy, in the tenant export and delete. The number
0055 comes after 0060 (gaps and the order of numbers are harmless; the chain is what counts). Idempotent (the
tables are created when missing, the policies dropped and created again). Downgrade drops the tables.
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | None = "0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLES = ("mcp_oauth_clients", "mcp_user_connections", "mcp_connect_states")


def _at(name: str, *, now: bool = False) -> sa.Column[Any]:
    if now:
        return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "mcp_oauth_clients" not in existing:
        op.create_table(
            "mcp_oauth_clients",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("issuer", sa.Text(), nullable=False),
            sa.Column("redirect_uri", sa.Text(), nullable=False),
            sa.Column("client_id", sa.Text(), nullable=False),
            sa.Column("auth_method", sa.String(length=32), nullable=False),
            sa.Column("secret_ciphertext", sa.LargeBinary(), nullable=True),
            sa.Column("secret_wrapped_key", sa.LargeBinary(), nullable=True),
            sa.Column("kek_id", sa.String(length=64), nullable=True),
            _at("created_at", now=True),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", "issuer", "redirect_uri"),
        )
    if "mcp_user_connections" not in existing:
        op.create_table(
            "mcp_user_connections",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Uuid(), nullable=False),
            sa.Column("endpoint", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("resource", sa.Text(), nullable=False),
            sa.Column("origin", sa.Text(), nullable=False),
            sa.Column("issuer", sa.Text(), nullable=False),
            sa.Column("client_ref", sa.Uuid(), nullable=False),
            sa.Column("token_endpoint", sa.Text(), nullable=False),
            sa.Column("revocation_endpoint", sa.Text(), nullable=True),
            sa.Column("scope", sa.Text(), nullable=True),
            sa.Column("refresh_ciphertext", sa.LargeBinary(), nullable=True),
            sa.Column("refresh_wrapped_key", sa.LargeBinary(), nullable=True),
            sa.Column("access_ciphertext", sa.LargeBinary(), nullable=True),
            sa.Column("access_wrapped_key", sa.LargeBinary(), nullable=True),
            sa.Column("kek_id", sa.String(length=64), nullable=False),
            _at("access_expires_at"),
            _at("connected_at", now=True),
            _at("refreshed_at"),
            _at("last_used_at"),
            _at("failed_at"),
            sa.CheckConstraint(
                "status IN ('connected', 'needs_reconnect')", name="mcp_user_connection_status"
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["client_ref"], ["mcp_oauth_clients.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", "user_id", "endpoint"),
        )
    op.execute("CREATE INDEX IF NOT EXISTS ix_mcp_user_connections_user_id ON mcp_user_connections (user_id)")
    if "mcp_connect_states" not in existing:
        op.create_table(
            "mcp_connect_states",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Uuid(), nullable=False),
            sa.Column("endpoint", sa.String(length=64), nullable=False),
            sa.Column("state_hash", sa.String(length=64), nullable=False),
            sa.Column("binding_hash", sa.String(length=64), nullable=False),
            sa.Column("code_verifier", sa.Text(), nullable=False),
            sa.Column("client_ref", sa.Uuid(), nullable=False),
            sa.Column("resource", sa.Text(), nullable=False),
            sa.Column("issuer", sa.Text(), nullable=False),
            sa.Column("token_endpoint", sa.Text(), nullable=False),
            sa.Column("revocation_endpoint", sa.Text(), nullable=True),
            sa.Column("scope", sa.Text(), nullable=True),
            sa.Column("flow", sa.String(length=16), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            _at("used_at"),
            _at("created_at", now=True),
            sa.CheckConstraint("flow IN ('web', 'device')", name="mcp_connect_state_flow"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["client_ref"], ["mcp_oauth_clients.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("state_hash"),
        )
    op.execute("CREATE INDEX IF NOT EXISTS ix_mcp_connect_states_user_id ON mcp_connect_states (user_id)")
    for table in TABLES:
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
