"""policy modules: config versions' policy bundles compiled to WebAssembly

Revision ID: 0027
Revises: 0026
Create Date: 2026-11-01

TEMPA-123. `policy_modules` caches one `opa build -t wasm` per tenant and set of policy sources: keyed by the
sha256 of the sources, the OPA version and the build format (`tempa_config/wasm.py`), with the module's own
sha256 (what the signed profile names and `GET /v1/policy/wasm/{sha256}` serves), size, ABI, OPA version and
entrypoints, and the bytes zlib-compressed. A build OPA rejected is kept with its error and no module, so it is
not retried per request. A tenant table with the forced `tenant_isolation` policy. Idempotent. Downgrade drops
the table: the modules are rebuilt from the config store on first use.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "policy_modules"
POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)


def upgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("source_hash", sa.String(length=64), nullable=False),
            sa.Column("sha256", sa.String(length=64), nullable=True),
            sa.Column("size", sa.BigInteger(), nullable=True),
            sa.Column("abi", sa.String(length=16), nullable=True),
            sa.Column("opa", sa.String(length=32), nullable=False),
            sa.Column("entrypoints", JSONB(), nullable=False),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("data", sa.LargeBinary(), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint(
                "(sha256 IS NOT NULL AND data IS NOT NULL AND error IS NULL) "
                "OR (sha256 IS NULL AND data IS NULL AND error IS NOT NULL)",
                name="policy_module_built_or_failed",
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("tenant_id", "source_hash"),
        )
    op.execute(f"CREATE INDEX IF NOT EXISTS ix_policy_modules_sha256 ON {TABLE} (tenant_id, sha256)")
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {TABLE}")
    op.execute(f"CREATE POLICY {POLICY} ON {TABLE} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
