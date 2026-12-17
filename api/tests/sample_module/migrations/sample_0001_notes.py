"""The sample module's table (tests/sample_module): a module's revisions run in its own version table.

Revision ID: sample_0001
Revises:
"""

from alembic import op

revision = "sample_0001"
down_revision = None
branch_labels = ("sample",)
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS zz_sample_module_notes (id BIGSERIAL PRIMARY KEY, body TEXT NOT NULL)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS zz_sample_module_notes")
