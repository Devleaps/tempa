"""billing events: Stripe webhooks once per event, dunning, notices, paid invoices, suspension by billing

Revision ID: 0037
Revises: 0036
Create Date: 2026-11-02

TEMPA-077.

- `billing_events`: every Stripe webhook event by its id (the primary key), so an event is processed once. Global
  and system-only like `telemetry_deletions`: the tenant is known only after the event is read. Ids, type and
  outcome only.
- `billing_accounts`: the dunning state (`ok`, `past_due`, `final_notice`, `suspended`), since when a payment is
  past due, and the failed attempts.
- `billing_notices`: a dunning step's notice and e-mail draft per tenant (unique per kind and reference).
- `billing_invoices`: the tenant's paid invoices (amounts in minor units), the revenue in the cost console.
- `tenants.suspended_by` may be `billing` (a suspension after non-payment, lifted by the next paid invoice).
  The constraint is dropped before it is added again, so the change is re-runnable.

The two new tenant tables have the forced `tenant_isolation` policy and are in the tenant export and delete.
Additive and idempotent; downgrade drops the tables and columns, and turns a billing suspension into an
operator's one (so no tenant is reactivated by a downgrade).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
SYSTEM = "current_setting('tempa.system', true) = 'on'"
SUSPENDERS = "suspended_by IS NULL OR suspended_by IN ('operator', 'partner', 'billing')"
OLD_SUSPENDERS = "suspended_by IS NULL OR suspended_by IN ('operator', 'partner')"
DUNNING = "dunning_state IN ('ok', 'past_due', 'final_notice', 'suspended')"


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _replace_check(table: str, name: str, condition: str) -> None:
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    op.create_check_constraint(name, table, condition)


def _force(table: str, policy: str, condition: str) -> None:
    op.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")
    op.execute(f"CREATE POLICY {policy} ON {table} FOR ALL USING ({condition}) WITH CHECK ({condition})")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def upgrade() -> None:
    _replace_check("tenants", "tenant_suspended_by", SUSPENDERS)

    columns = _columns("billing_accounts")
    if "dunning_state" not in columns:
        op.add_column(
            "billing_accounts",
            sa.Column("dunning_state", sa.String(16), nullable=False, server_default=sa.text("'ok'")),
        )
    if "past_due_since" not in columns:
        op.add_column(
            "billing_accounts", sa.Column("past_due_since", sa.DateTime(timezone=True), nullable=True)
        )
    if "failed_payments" not in columns:
        op.add_column(
            "billing_accounts",
            sa.Column("failed_payments", sa.Integer(), nullable=False, server_default=sa.text("0")),
        )
    _replace_check("billing_accounts", "billing_account_dunning_state", DUNNING)

    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "billing_events" not in tables:
        op.create_table(
            "billing_events",
            sa.Column("id", sa.String(length=255), nullable=False),
            sa.Column("type", sa.String(length=100), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=True),
            sa.Column("livemode", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            sa.Column("outcome", sa.String(length=16), nullable=False),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("attempts", sa.Integer(), server_default=sa.text("1"), nullable=False),
            sa.Column(
                "received_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "outcome IN ('received', 'applied', 'ignored', 'failed')", name="billing_event_outcome"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_billing_events_tenant_id", "billing_events", ["tenant_id"])
    _force("billing_events", "system_only", SYSTEM)

    if "billing_notices" not in tables:
        op.create_table(
            "billing_notices",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("reference", sa.String(length=255), nullable=False),
            sa.Column("subject", sa.Text(), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint(
                "kind IN ('payment_failed', 'final_notice', 'suspended', 'payment_recovered')",
                name="billing_notice_kind",
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ux_billing_notices_once", "billing_notices", ["tenant_id", "kind", "reference"], unique=True
        )
    if "billing_invoices" not in tables:
        op.create_table(
            "billing_invoices",
            sa.Column("id", sa.String(length=255), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("subscription_id", sa.String(length=255), nullable=True),
            sa.Column("currency", sa.String(length=8), nullable=False),
            sa.Column("amount_paid", sa.BigInteger(), nullable=False),
            sa.Column("revenue", sa.BigInteger(), nullable=False),
            sa.Column("tax", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
            sa.Column("paid_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("period_start", sa.DateTime(timezone=True), nullable=True),
            sa.Column("period_end", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_billing_invoices_paid_at", "billing_invoices", ["paid_at"])
    for table in ("billing_notices", "billing_invoices"):
        _force(table, POLICY, CONDITION)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS billing_invoices")
    op.execute("DROP TABLE IF EXISTS billing_notices")
    op.execute("DROP TABLE IF EXISTS billing_events")
    op.execute("ALTER TABLE billing_accounts DROP CONSTRAINT IF EXISTS billing_account_dunning_state")
    for column in ("failed_payments", "past_due_since", "dunning_state"):
        op.execute(f"ALTER TABLE billing_accounts DROP COLUMN IF EXISTS {column}")
    op.execute("ALTER TABLE tenants DROP CONSTRAINT IF EXISTS tenant_suspended_by")
    op.execute("UPDATE tenants SET suspended_by = 'operator' WHERE suspended_by = 'billing'")
    op.create_check_constraint("tenant_suspended_by", "tenants", OLD_SUSPENDERS)
