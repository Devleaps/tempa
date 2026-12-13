"""notifications: an outbox of events, one row per mail per person, and each person's settings

Revision ID: 0060
Revises: 0058
Create Date: 2026-11-07

TEMPA-279 (docs/operations.md "Notifications").

- `notification_events` is the outbox: a change (a draft that may need approval, an approval, a publish, a
  discard, a join request) adds a row in the same transaction. The key `(tenant_id, kind, subject, period)` is
  unique, so the same event is never queued twice; a draft's "awaits approval" row is moved forward by every
  change (a quiet period) instead of adding one per edit.
- `notification_deliveries` holds one mail for one person. The key `(tenant_id, kind, subject, period,
  user_id)` is unique, so a retried job, a second replica or a redelivered event never sends a mail twice.
  The rendered subject and plain-text body are kept until the retention removes the row.
- `notification_settings` holds a person's choices: on or off per kind (absent: their roles' default) and
  the digest day (0 Monday to 6 Sunday; NULL: Monday).

Three tenant tables with the forced `tenant_isolation` policy, in the tenant export and delete. Idempotent (the
tables are created when missing, the policies dropped and created again). Downgrade drops the tables.
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0060"
down_revision: str | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLES = ("notification_events", "notification_deliveries", "notification_settings")


def _created(name: str) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "notification_events" not in existing:
        op.create_table(
            "notification_events",
            sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("subject", sa.Text(), nullable=False),
            sa.Column("period", sa.String(length=64), nullable=False),
            sa.Column(
                "payload",
                JSONB(),
                server_default=sa.text("'{}'::jsonb"),
                nullable=False,
            ),
            _created("not_before"),
            sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
            _created("created_at"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", "kind", "subject", "period", name="uq_notification_events_key"),
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_notification_events_due ON notification_events (tenant_id, not_before) "
        "WHERE processed_at IS NULL"
    )
    if "notification_deliveries" not in existing:
        op.create_table(
            "notification_deliveries",
            sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("subject", sa.Text(), nullable=False),
            sa.Column("period", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Uuid(), nullable=False),
            sa.Column("mail_subject", sa.Text(), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
            sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
            sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            _created("created_at"),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "status IN ('pending', 'sent', 'failed')", name="notification_delivery_status"
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "tenant_id", "kind", "subject", "period", "user_id", name="uq_notification_deliveries_key"
            ),
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_notification_deliveries_pending ON notification_deliveries (tenant_id) "
        "WHERE status = 'pending'"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_notification_deliveries_user_id ON notification_deliveries (user_id)"
    )
    if "notification_settings" not in existing:
        op.create_table(
            "notification_settings",
            sa.Column("user_id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("kinds", JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
            sa.Column("digest_day", sa.SmallInteger(), nullable=True),
            _created("updated_at"),
            sa.CheckConstraint(
                "digest_day IS NULL OR digest_day BETWEEN 0 AND 6", name="notification_settings_digest_day"
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("user_id"),
        )
    for table in TABLES:
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
