"""tenant branding: a partner's client's display name, colours, logos and favicon

Revision ID: 0063
Revises: 0062
Create Date: 2026-11-29

#676: `tenant_branding` holds one row per branded tenant, set by the partner that manages it: a display name,
an accent and an optional second accent (lower-case `#rrggbb`, checked), and PNG or WebP images for a light
and a dark ground and a favicon (bytes with their content type; both or neither). A tenant without a row looks
as Tempa always did.

A tenant table with the forced `tenant_isolation` policy, in the tenant export and delete. Idempotent (the
table is created when missing, the policy dropped and created again). Downgrade drops the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0063"
down_revision: str | None = "0062"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "tenant_branding"
POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
HEX = "'^#[0-9a-f]{6}$'"
IMAGES = ("logo_light", "logo_dark", "favicon")


def _image_check(name: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        f"({name} IS NULL) = ({name}_type IS NULL) AND "
        f"({name}_type IS NULL OR {name}_type IN ('image/png', 'image/webp'))",
        name=f"tenant_branding_{name}",
    )


def upgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("display_name", sa.Text(), nullable=False),
            sa.Column("accent", sa.String(length=7), nullable=False),
            sa.Column("accent_2", sa.String(length=7), nullable=True),
            *(
                column
                for name in IMAGES
                for column in (
                    sa.Column(name, sa.LargeBinary(), nullable=True),
                    sa.Column(f"{name}_type", sa.String(length=16), nullable=True),
                )
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("updated_by", sa.Text(), nullable=False),
            sa.CheckConstraint(
                "char_length(display_name) BETWEEN 1 AND 80", name="tenant_branding_display_name"
            ),
            sa.CheckConstraint(f"accent ~ {HEX}", name="tenant_branding_accent"),
            sa.CheckConstraint(f"accent_2 IS NULL OR accent_2 ~ {HEX}", name="tenant_branding_accent_2"),
            *(_image_check(name) for name in IMAGES),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("tenant_id"),
        )
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {TABLE}")
    op.execute(f"CREATE POLICY {POLICY} ON {TABLE} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
