"""billing accounts: a tenant's Stripe customer and subscription, and the seats reported per month

Revision ID: 0034
Revises: 0033
Create Date: 2026-11-02

TEMPA-073. `billing_accounts`: one row per tenant that started billing: its Stripe customer, the subscription as
tempa-api last saw it (status, the catalogue plan and price it maps to, interval, seats, period end) and the
plan billing put it on. `billing_seat_reports`: per tenant and month the active developers and the quantity
reported to Stripe, so the seat job reports a month once (the primary key) however often it runs. Both are
tenant tables with the forced `tenant_isolation` policy, in the tenant export and delete. No secret is stored:
Stripe ids only.

Additive only and idempotent; downgrade drops both tables (Stripe keeps the customers and subscriptions; the
audit log keeps what billing changed).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "billing_accounts" not in tables:
        op.create_table(
            "billing_accounts",
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("stripe_customer_id", sa.String(length=255), nullable=True),
            sa.Column("subscription_id", sa.String(length=255), nullable=True),
            sa.Column("subscription_status", sa.String(length=32), nullable=True),
            sa.Column("plan", sa.String(length=32), nullable=True),
            sa.Column("price", sa.String(length=255), nullable=True),
            sa.Column("interval", sa.String(length=8), nullable=True),
            sa.Column("seats", sa.Integer(), nullable=True),
            sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
            sa.Column("cancel_at_period_end", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("tenant_id"),
        )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_billing_accounts_customer ON billing_accounts "
        "(stripe_customer_id) WHERE stripe_customer_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_billing_accounts_subscription ON billing_accounts "
        "(subscription_id) WHERE subscription_id IS NOT NULL"
    )
    if "billing_seat_reports" not in tables:
        op.create_table(
            "billing_seat_reports",
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("month", sa.Date(), nullable=False),
            sa.Column("active_developers", sa.Integer(), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("subscription_id", sa.String(length=255), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
            sa.Column(
                "claimed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column("reported_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "status IN ('pending', 'reported', 'failed')", name="billing_seat_report_status"
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("tenant_id", "month"),
        )
    for table in ("billing_accounts", "billing_seat_reports"):
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS billing_seat_reports")
    op.execute("DROP TABLE IF EXISTS billing_accounts")
