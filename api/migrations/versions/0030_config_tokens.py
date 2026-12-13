"""config tokens: tenant-scoped tokens for CI that may only validate, diff and push the config

Revision ID: 0030
Revises: 0029
Create Date: 2026-11-02

TEMPA-083. `config_tokens`: a platform owner makes a token for a CI pipeline (`tempa config push` on any Git
host). It works in its own tenant only, may only read, draft and publish the config (`config.read`,
`config.edit`, `config.publish`), expires (at most a year), and can be revoked at once. Only its SHA-256 is
stored; the token is shown once. A tenant table with the forced `tenant_isolation` policy, in the tenant export
(without the hash) and delete.

Additive only; downgrade drops the table (every token stops working).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLE = "config_tokens"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("name", sa.String(length=64), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("prefix", sa.String(length=32), nullable=False),
            sa.Column("created_by", sa.Text(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_by", sa.Text(), nullable=True),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("token_hash", name="uq_config_tokens_hash"),
        )
        op.create_index("ix_config_tokens_tenant", TABLE, ["tenant_id", "created_at"])
        op.create_index(
            "uq_config_tokens_name",
            TABLE,
            ["tenant_id", "name"],
            unique=True,
            postgresql_where=sa.text("revoked_at IS NULL"),
        )
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {TABLE}")
    op.execute(f"CREATE POLICY {POLICY} ON {TABLE} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
