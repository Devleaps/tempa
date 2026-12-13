"""exception requests: a developer asks for an exception from a denied tool call

Revision ID: 0058
Revises: 0049
Create Date: 2026-11-07

TEMPA-278. `exception_requests` keeps one row per request: who asked (`requester_id`), the decision as the
decision log has it (its id, time, tool, verdict, policy ids, node, team, harness and session; never a command,
which the log does not keep either), the requester's reason and the command they propose (their own words),
and how it ended: `open`, `drafted` (an approver made a config draft with a policy exception, `draft_id`),
`declined` (with the approver's reason) or `withdrawn` by the requester.

Dedupe: at most one open request per requester, rule (tool and policy ids, `rule_key`) and node, a partial unique
index over the open rows. A tenant table with the forced `tenant_isolation` policy, in the tenant export and
delete; the app role's grants come from `tempa_grant_app_role` (0044) after every upgrade.

Additive only and idempotent; downgrade drops the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0058"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLE = "exception_requests"
STATUSES = "status IN ('open', 'drafted', 'declined', 'withdrawn')"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("requester_id", sa.Uuid(), nullable=False),
            sa.Column("decision_id", sa.String(length=64), nullable=False),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("tool", sa.Text(), nullable=False),
            sa.Column("verdict", sa.Text(), nullable=False),
            sa.Column(
                "policy_ids", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False
            ),
            sa.Column("rule_key", sa.Text(), nullable=False),
            sa.Column("node", sa.Text(), nullable=False),
            sa.Column("team", sa.Text(), nullable=True),
            sa.Column("harness", sa.Text(), nullable=True),
            sa.Column("session_id", sa.Text(), nullable=True),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("command", sa.Text(), nullable=True),
            sa.Column("status", sa.Text(), server_default="open", nullable=False),
            sa.Column("decided_by", sa.Text(), nullable=True),
            sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decline_reason", sa.Text(), nullable=True),
            sa.Column("draft_id", sa.Uuid(), nullable=True),
            sa.Column("draft_node", sa.Text(), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.CheckConstraint(STATUSES, name="ck_exception_requests_status"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["requester_id"], ["users.id"]),
            sa.ForeignKeyConstraint(["draft_id"], ["config_drafts.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
    op.execute(
        f"CREATE INDEX IF NOT EXISTS ix_exception_requests_tenant ON {TABLE} (tenant_id, status, created_at)"
    )
    op.execute(
        f"CREATE INDEX IF NOT EXISTS ix_exception_requests_requester ON {TABLE} (requester_id, created_at)"
    )
    op.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS uq_exception_requests_open ON {TABLE} "
        "(tenant_id, requester_id, rule_key, node) WHERE status = 'open'"
    )
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {TABLE}")
    op.execute(f"CREATE POLICY {POLICY} ON {TABLE} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
