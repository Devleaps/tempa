"""library packs: global, versioned, immutable; visible by publisher and visibility

Revision ID: 0023
Revises: 0022
Create Date: 2026-11-01

TEMPA-117. The starter library's packs live in global tables, not in a tenant's config store: a pack is read
by many tenants, so its rows cannot carry one reader's `tenant_id`.

- `library_packs`: id (the pack's slug), `publisher` (null: the installation; a tenant id: a partner, TEMPA-169;
  deleted with that tenant), name, description, `visibility` (`public`, `partner_clients`, `private`).
- `library_blobs`: the files' contents per pack, by sha256, zlib (like `config_blobs`, TEMPA-078). Per pack, so
  whoever may read a pack may read its blobs and nothing else (no hash oracle across packs).
- `library_pack_versions`: pack and semver version, the manifest (path → blob, mode) with its bundle id, the
  loaded `pack.yaml`, the changelog, who published it and when, and the yank (when, who, why).

Row-level security, forced, with policies per command (several permissive policies of one command are OR'ed):

- `library_packs` is read by the system context, by every tenant when public (a session bound to a tenant:
  without one nothing is visible, fail closed like every other table), by its publisher, and by the
  clients of its publisher when `partner_clients` (`library_partner()`: the bound tenant's `partner_id`,
  migration 0022, TEMPA-168). Inserted and updated by the system context (the installation's operators)
  or by its publisher tenant, never public by a tenant; deleted by the system context only.
- `library_blobs` and `library_pack_versions` are visible when their pack is (the subquery on `library_packs`
  is itself filtered by its policy) and written by the system context or the pack's publisher.

Versions and blobs are immutable (a trigger): a version's only change is its yank, once; deletes run in the
system context only (a publisher tenant's deletion). Idempotent: tables, function, trigger and policies are
created when missing or replaced. Downgrade drops the three tables and the functions.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "current_setting('tempa.system', true) = 'on'"
TENANT = "current_setting('tempa.tenant_id', true)"
PACK_READ = (
    f"{SYSTEM} OR (visibility = 'public' AND coalesce({TENANT}, '') <> '') OR publisher = {TENANT} "
    "OR (visibility = 'partner_clients' AND publisher = library_partner())"
)
PACK_WRITE = f"{SYSTEM} OR (publisher = {TENANT} AND visibility <> 'public')"
CHILDREN = ("library_blobs", "library_pack_versions")
POLICIES = ("library_read", "library_insert", "library_update", "library_delete")
YANK_COLUMNS = ("yanked_at", "yanked_by", "yank_reason")


def _child_read(table: str) -> str:
    return f"{SYSTEM} OR EXISTS (SELECT 1 FROM library_packs p WHERE p.id = {table}.pack_id)"


def _child_write(table: str) -> str:
    return (
        f"{SYSTEM} OR EXISTS (SELECT 1 FROM library_packs p WHERE p.id = {table}.pack_id "
        f"AND p.publisher = {TENANT})"
    )


def _policies(table: str, read: str, write_using: str, write_check: str) -> None:
    for name in POLICIES:
        op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
    op.execute(f"CREATE POLICY library_read ON {table} FOR SELECT USING ({read})")
    op.execute(f"CREATE POLICY library_insert ON {table} FOR INSERT WITH CHECK ({write_check})")
    op.execute(
        f"CREATE POLICY library_update ON {table} FOR UPDATE USING ({write_using}) WITH CHECK ({write_check})"
    )
    op.execute(f"CREATE POLICY library_delete ON {table} FOR DELETE USING ({SYSTEM})")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "library_packs" not in tables:
        op.create_table(
            "library_packs",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("publisher", sa.String(length=64), nullable=True),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("visibility", sa.String(length=16), nullable=False),
            sa.Column("created_by", sa.Text(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint(
                "visibility IN ('public', 'partner_clients', 'private')", name="library_pack_visibility"
            ),
            sa.CheckConstraint(
                "publisher IS NOT NULL OR visibility <> 'partner_clients'",
                name="library_pack_partner_clients",
            ),
            sa.ForeignKeyConstraint(["publisher"], ["tenants.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_library_packs_publisher", "library_packs", ["publisher"])
    if "library_blobs" not in tables:
        op.create_table(
            "library_blobs",
            sa.Column("pack_id", sa.String(length=64), nullable=False),
            sa.Column("hash", sa.String(length=71), nullable=False),
            sa.Column("size", sa.BigInteger(), nullable=False),
            sa.Column("compression", sa.String(length=8), nullable=False),
            sa.Column("data", sa.LargeBinary(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint("compression IN ('zlib')", name="library_blob_compression"),
            sa.ForeignKeyConstraint(["pack_id"], ["library_packs.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("pack_id", "hash"),
        )
    if "library_pack_versions" not in tables:
        op.create_table(
            "library_pack_versions",
            sa.Column("pack_id", sa.String(length=64), nullable=False),
            sa.Column("version", sa.String(length=64), nullable=False),
            sa.Column("bundle_id", sa.String(length=71), nullable=False),
            sa.Column("manifest", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("file_count", sa.Integer(), nullable=False),
            sa.Column("total_size", sa.BigInteger(), nullable=False),
            sa.Column("pack", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("changelog", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("requires_tempa", sa.String(length=64), nullable=True),
            sa.Column(
                "published_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("published_by", sa.Text(), nullable=False),
            sa.Column("yanked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("yanked_by", sa.Text(), nullable=True),
            sa.Column("yank_reason", sa.Text(), nullable=True),
            sa.ForeignKeyConstraint(["pack_id"], ["library_packs.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("pack_id", "version"),
        )

    # The bound tenant's partner (`tenants.partner_id`, migration 0022, TEMPA-168), read with the caller's
    # rights through the tenants table's own policy: a tenant sees its own row, so its own partner only.
    op.execute(
        "CREATE OR REPLACE FUNCTION library_partner() RETURNS text LANGUAGE sql STABLE AS $$ "
        f"SELECT partner_id FROM tenants WHERE id = {TENANT} $$"
    )
    # Published versions and blobs never change: a version may only be yanked, once.
    yanked = " - ".join(repr(c) for c in YANK_COLUMNS)
    op.execute(
        "CREATE OR REPLACE FUNCTION library_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF TG_OP = 'DELETE' THEN "
        f"IF {SYSTEM} THEN RETURN OLD; END IF; "
        "RAISE EXCEPTION 'library % rows are deleted only with their publisher', TG_TABLE_NAME; END IF; "
        "IF TG_TABLE_NAME = 'library_pack_versions' THEN "
        "IF OLD.yanked_at IS NULL AND NEW.yanked_at IS NOT NULL "
        f"AND (to_jsonb(NEW) - {yanked}) = (to_jsonb(OLD) - {yanked}) THEN RETURN NEW; END IF; END IF; "
        "RAISE EXCEPTION 'a published library % row is immutable (a version can only be yanked, once)', "
        "TG_TABLE_NAME; END $$"
    )
    for table in CHILDREN:
        op.execute(f"DROP TRIGGER IF EXISTS library_immutable ON {table}")
        op.execute(
            f"CREATE TRIGGER library_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION library_immutable()"
        )

    _policies("library_packs", PACK_READ, f"{SYSTEM} OR publisher = {TENANT}", PACK_WRITE)
    for table in CHILDREN:
        _policies(table, _child_read(table), _child_write(table), _child_write(table))


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS library_pack_versions")
    op.execute("DROP TABLE IF EXISTS library_blobs")
    op.execute("DROP TABLE IF EXISTS library_packs")
    op.execute("DROP FUNCTION IF EXISTS library_immutable()")
    op.execute("DROP FUNCTION IF EXISTS library_partner()")
