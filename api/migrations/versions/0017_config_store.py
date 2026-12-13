"""config store: content-addressed bundles per tenant, source-agnostic config versions

Revision ID: 0017
Revises: 0015
Create Date: 2026-11-01

TEMPA-078. `config_blobs` (a tenant's file contents by sha256, zlib-compressed) and `config_bundles` (a tree:
the manifest path → blob and mode, id = sha256 of the canonical manifest), both tenant tables with the forced
`tenant_isolation` policy. `config_versions` gains `source` (github, upload, ui, mcp, import), `source_ref`,
`bundle_id` and `created_by`; existing rows become `github` versions with `source_ref = git_sha` and no bundle
(the store did not exist when they were ingested). `git_sha` becomes nullable (GitHub versions only); its unique
constraint stays (NULLs never collide) next to a new unique `(tenant_id, source, source_ref)`.

Expand-only for the previous release, which still inserts versions with `git_sha` only: `source` defaults to
`github` and a trigger fills `source_ref` from `git_sha`. Idempotent. Downgrade gives every version a
`git_sha` (its `source_ref`) and drops the store; versions keep their snapshots, so the live config is kept.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0017"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
SOURCES = ("github", "upload", "ui", "mcp", "import")
TABLES = ("config_blobs", "config_bundles")


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _constraints(table: str) -> set[str]:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT conname FROM pg_constraint WHERE conrelid = CAST(:t AS regclass)"), {"t": table}
    )
    return {r[0] for r in rows}


def upgrade() -> None:
    existing = _tables()
    if "config_blobs" not in existing:
        op.create_table(
            "config_blobs",
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("hash", sa.String(length=71), nullable=False),
            sa.Column("size", sa.BigInteger(), nullable=False),
            sa.Column("compression", sa.String(length=8), nullable=False),
            sa.Column("data", sa.LargeBinary(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint("compression IN ('zlib')", name="config_blob_compression"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("tenant_id", "hash"),
        )
    if "config_bundles" not in existing:
        op.create_table(
            "config_bundles",
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("id", sa.String(length=71), nullable=False),
            sa.Column("manifest", JSONB(), nullable=False),
            sa.Column("file_count", sa.Integer(), nullable=False),
            sa.Column("total_size", sa.BigInteger(), nullable=False),
            sa.Column("created_by", sa.Text(), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("tenant_id", "id"),
        )
    for table in TABLES:
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")

    op.execute(
        "ALTER TABLE config_versions "
        "ADD COLUMN IF NOT EXISTS source varchar(16) NOT NULL DEFAULT 'github', "
        "ADD COLUMN IF NOT EXISTS source_ref varchar(64), "
        "ADD COLUMN IF NOT EXISTS bundle_id varchar(71), "
        "ADD COLUMN IF NOT EXISTS created_by text"
    )
    op.execute("UPDATE config_versions SET source_ref = git_sha WHERE source_ref IS NULL")
    op.execute("ALTER TABLE config_versions ALTER COLUMN source_ref SET NOT NULL")
    op.execute("ALTER TABLE config_versions ALTER COLUMN git_sha DROP NOT NULL")
    # The previous release inserts git_sha only (during the rollout, or after an image rollback).
    op.execute(
        "CREATE OR REPLACE FUNCTION config_versions_source_ref() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "BEGIN NEW.source_ref := coalesce(NEW.source_ref, NEW.git_sha); RETURN NEW; END $$"
    )
    op.execute("DROP TRIGGER IF EXISTS config_versions_source_ref ON config_versions")
    op.execute(
        "CREATE TRIGGER config_versions_source_ref BEFORE INSERT ON config_versions "
        "FOR EACH ROW EXECUTE FUNCTION config_versions_source_ref()"
    )
    constraints = _constraints("config_versions")
    if "uq_config_versions_source_ref" not in constraints:
        op.create_unique_constraint(
            "uq_config_versions_source_ref", "config_versions", ["tenant_id", "source", "source_ref"]
        )
    if "config_version_source" not in constraints:
        op.create_check_constraint(
            "config_version_source", "config_versions", f"source IN ({', '.join(repr(s) for s in SOURCES)})"
        )
    if "config_version_git_sha" not in constraints:
        op.create_check_constraint(
            "config_version_git_sha", "config_versions", "source <> 'github' OR git_sha IS NOT NULL"
        )
    if "fk_config_versions_bundle" not in constraints:
        op.create_foreign_key(
            "fk_config_versions_bundle",
            "config_versions",
            "config_bundles",
            ["tenant_id", "bundle_id"],
            ["tenant_id", "id"],
        )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS config_versions_source_ref ON config_versions")
    op.execute("DROP FUNCTION IF EXISTS config_versions_source_ref()")
    for name in (
        "fk_config_versions_bundle",
        "config_version_git_sha",
        "config_version_source",
        "uq_config_versions_source_ref",
    ):
        op.execute(f"ALTER TABLE config_versions DROP CONSTRAINT IF EXISTS {name}")
    # Versions from another source keep their rows (and snapshots) under their ref, as the old schema wants.
    op.execute("UPDATE config_versions SET git_sha = source_ref WHERE git_sha IS NULL")
    op.execute("ALTER TABLE config_versions ALTER COLUMN git_sha SET NOT NULL")
    op.execute(
        "ALTER TABLE config_versions DROP COLUMN IF EXISTS source, DROP COLUMN IF EXISTS source_ref, "
        "DROP COLUMN IF EXISTS bundle_id, DROP COLUMN IF EXISTS created_by"
    )
    op.execute("DROP TABLE IF EXISTS config_bundles")
    op.execute("DROP TABLE IF EXISTS config_blobs")
