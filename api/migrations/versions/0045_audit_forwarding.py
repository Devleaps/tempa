"""audit forwarding: where a tenant's audit log goes, and how far it got

Revision ID: 0045
Revises: 0044
Create Date: 2026-11-04

TEMPA-133. `audit_forwarding` holds one destination per tenant (a webhook signed with HMAC, or an OTLP/HTTP logs
endpoint), the name of its secret in `tenant_secrets` (never a value), and the delivery state: the id of the last
audit row the destination acknowledged (`cursor`), the failures in a row and when to try again. A tenant table
with the forced `tenant_isolation` policy, in the tenant export and delete.

`tenant_secrets.kind` gains `audit_webhook_secret` (the webhook's HMAC key) and `audit_otlp_credential` (an OTLP
endpoint's headers): the `CHECK` is dropped and added again with the new kinds (re-runnable).

Additive only; downgrade drops the table, the two kinds' secrets (useless without it) and restores the check.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLE = "audit_forwarding"
OLD_KINDS = ("git_token", "git_ssh_key", "webhook_secret", "mcp_credential")
NEW_KINDS = ("audit_webhook_secret", "audit_otlp_credential")


def _secret_kinds(kinds: Sequence[str]) -> None:
    op.execute("ALTER TABLE tenant_secrets DROP CONSTRAINT IF EXISTS tenant_secret_kind")
    listed = ", ".join(repr(k) for k in kinds)
    op.execute(f"ALTER TABLE tenant_secrets ADD CONSTRAINT tenant_secret_kind CHECK (kind IN ({listed}))")


def upgrade() -> None:
    _secret_kinds((*OLD_KINDS, *NEW_KINDS))
    inspector = sa.inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("kind", sa.String(length=16), nullable=False),
            sa.Column("url", sa.Text(), nullable=False),
            sa.Column("secret_name", sa.String(length=128), nullable=False),
            sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
            sa.Column("cursor", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
            sa.Column("failures", sa.Integer(), server_default=sa.text("0"), nullable=False),
            sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_by", sa.Text(), nullable=False),
            sa.Column("updated_by", sa.Text(), nullable=False),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint("kind IN ('webhook', 'otlp')", name="audit_forwarding_kind"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.PrimaryKeyConstraint("tenant_id"),
        )
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {TABLE}")
    op.execute(f"CREATE POLICY {POLICY} ON {TABLE} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
    # Every tenant's rows: row-level security is forced on tenant_secrets, for the owner too.
    op.execute("SELECT set_config('tempa.system', 'on', true)")
    op.execute("DELETE FROM tenant_secrets WHERE kind IN ('audit_webhook_secret', 'audit_otlp_credential')")
    _secret_kinds(OLD_KINDS)
