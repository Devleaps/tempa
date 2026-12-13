"""incidents: what the installation's operators post on the public status page

Revision ID: 0032
Revises: 0031
Create Date: 2026-11-02

TEMPA-131. `incidents`: title, severity (`sev1` to `sev4`), status (`investigating`, `identified`,
`monitoring`, `resolved`), the affected components, the public timeline of updates and when it started and was
resolved. Global (about the installation, not a tenant), so it is system-only like `telemetry_deletions`:
row-level security forced with the `system_only` policy; tempa-api reads and writes it in reviewed system
contexts only (operators, and the public status page's read).

Additive only; downgrade drops the table (the incident history; the audit log keeps who changed what).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "current_setting('tempa.system', true) = 'on'"
TABLE = "incidents"


def upgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("severity", sa.String(length=8), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("components", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("updates", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_by", sa.Text(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint("severity IN ('sev1', 'sev2', 'sev3', 'sev4')", name="incident_severity"),
            sa.CheckConstraint(
                "status IN ('investigating', 'identified', 'monitoring', 'resolved')", name="incident_status"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_incidents_started_at", TABLE, ["started_at"])
    op.execute(f"DROP POLICY IF EXISTS system_only ON {TABLE}")
    op.execute(f"CREATE POLICY system_only ON {TABLE} FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
