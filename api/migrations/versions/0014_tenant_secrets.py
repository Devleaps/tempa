"""encrypted per-tenant secrets

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-01

TEMPA-053. `tenant_secrets`: one row per secret of a tenant (Git token, SSH deploy key, webhook secret, MCP
credentials), envelope-encrypted by tempa-api: `ciphertext` is the value under a random data key, `wrapped_key`
the data key wrapped by the key-encryption key `kek_id` (`tempa_api/secrets`). The database never sees a value
in the clear. A tenant table like the others: a tenant column and the forced `tenant_isolation` policy.
Idempotent; downgrade drops the table (every stored secret is lost; the home tenant falls back to its
environment variables).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = ("git_token", "git_ssh_key", "webhook_secret", "mcp_credential")
POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)


def upgrade() -> None:
    if "tenant_secrets" not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            "tenant_secrets",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
            sa.Column("wrapped_key", sa.LargeBinary(), nullable=False),
            sa.Column("kek_id", sa.String(length=64), nullable=False),
            sa.Column("public_key", sa.Text(), nullable=True),
            sa.Column("fingerprint", sa.String(length=128), nullable=True),
            sa.Column("created_by", sa.Text(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(f"kind IN ({', '.join(repr(k) for k in KINDS)})", name="tenant_secret_kind"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", "name"),
        )
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON tenant_secrets")
    op.execute(
        f"CREATE POLICY {POLICY} ON tenant_secrets FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})"
    )
    op.execute("ALTER TABLE tenant_secrets ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant_secrets FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("tenant_secrets")
