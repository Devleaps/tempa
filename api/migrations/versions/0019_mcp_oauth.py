"""MCP OAuth: registered clients, grants and refresh tokens

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-01

TEMPA-092. tempa-api is the authorisation server of its MCP endpoint:

- `mcp_clients`: clients that registered themselves (dynamic client registration, public clients, no secret).
  Global, no tenant (a client registers before anyone signs in, and connects people of any tenant): row-level
  security forced with the `system_only` policy, like `identities`.
- `mcp_grants`: one person's consent to one client in one tenant; holds the authorization code's hash while it
  is pending, then the connection its tokens belong to, with the login it was made with (`provider`,
  `login_mfa`) for the tenant's login policy (TEMPA-067). A tenant table (`tenant_isolation`).
- `mcp_refresh_tokens`: the grants' refresh tokens, hashed, rotating. A tenant table (`tenant_isolation`).

Idempotent: tables are created when missing, policies dropped and recreated. Downgrade drops the three tables:
every MCP OAuth connection ends and clients register again (pasted bearer tokens keep working).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "current_setting('tempa.system', true) = 'on'"
TENANT = f"{SYSTEM} OR tenant_id = current_setting('tempa.tenant_id', true)"
TENANT_TABLES = ("mcp_grants", "mcp_refresh_tokens")


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "mcp_clients" not in tables:
        op.create_table(
            "mcp_clients",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("redirect_uris", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("scope", sa.Text(), nullable=False),
            sa.Column("software_id", sa.Text(), nullable=True),
            sa.Column("software_version", sa.Text(), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "mcp_grants" not in tables:
        op.create_table(
            "mcp_grants",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Uuid(), nullable=False),
            sa.Column("account_id", sa.Uuid(), nullable=False),
            sa.Column("client_id", sa.String(length=64), nullable=False),
            sa.Column("provider", sa.String(length=32), nullable=False),
            sa.Column("login_mfa", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            sa.Column("scope", sa.Text(), nullable=False),
            sa.Column("resource", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("code_hash", sa.String(length=64), nullable=True),
            sa.Column("code_challenge", sa.String(length=64), nullable=False),
            sa.Column("redirect_uri", sa.Text(), nullable=False),
            sa.Column("code_expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_reason", sa.Text(), nullable=True),
            sa.CheckConstraint("status IN ('pending', 'active', 'revoked')", name="mcp_grant_status"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["account_id"], ["accounts.id"]),
            sa.ForeignKeyConstraint(["client_id"], ["mcp_clients.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("code_hash"),
        )
        op.create_index("ix_mcp_grants_tenant_user", "mcp_grants", ["tenant_id", "user_id"])
    if "mcp_refresh_tokens" not in tables:
        op.create_table(
            "mcp_refresh_tokens",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("grant_id", sa.Uuid(), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["grant_id"], ["mcp_grants.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("token_hash"),
        )
        op.create_index("ix_mcp_refresh_tokens_grant_id", "mcp_refresh_tokens", ["grant_id"])
    op.execute("DROP POLICY IF EXISTS system_only ON mcp_clients")
    op.execute(f"CREATE POLICY system_only ON mcp_clients FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM})")
    op.execute("ALTER TABLE mcp_clients ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mcp_clients FORCE ROW LEVEL SECURITY")
    for table in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING ({TENANT}) WITH CHECK ({TENANT})"
        )
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("mcp_refresh_tokens")
    op.drop_table("mcp_grants")
    op.drop_table("mcp_clients")
