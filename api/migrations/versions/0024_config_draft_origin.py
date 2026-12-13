"""config drafts remember where their tree came from (an uploaded package)

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-01

TEMPA-082. `config_drafts.origin` (JSONB, nullable): for a draft made from an uploaded .zip or .tar.gz, the
archive's file name, sha256, size and format; publishing such a draft records an `upload` version. Null for
every existing draft (started from a version). Additive only; downgrade drops the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "config_drafts"
COLUMN = "origin"


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}
    if COLUMN not in columns:
        op.add_column(TABLE, sa.Column(COLUMN, JSONB(), nullable=True))


def downgrade() -> None:
    op.execute(f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {COLUMN}")
