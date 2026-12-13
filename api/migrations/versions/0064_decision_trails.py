"""decision trails: the agent's complete history per pull request, as hash-chained segments

Revision ID: 0064
Revises: 0063
Create Date: 2026-11-29

#678 (docs/telemetry.md, "Decision trail").

- `decision_trails` is one record per (tenant, repo, pull request): the pull request's number and URL, the
  work item, the node, the harness and who captured it first. `updated_at` moves with every segment; the
  retention purge deletes a trail whose last segment is older than the tenant's
  `decision_trail_retention_days`.
- `decision_trail_segments` holds the transcript, one segment per capture (the pull request's creation, then
  every push to its branch): the redacted JSONL, gzip-compressed (`content`), with its sha256
  (`content_sha256`), and `prev_hash` and `hash`, a hash chain per trail like the audit log's. Segments are
  never changed: a trigger refuses UPDATE (a DELETE is the retention purge or the tenant's deletion). One
  segment per (trail, content), so a retried upload adds nothing.

Two tenant tables with the forced `tenant_isolation` policy, in the tenant export (the transcripts too) and
delete. Idempotent (the tables are created when missing, the policies and trigger dropped and created again).
Downgrade drops the tables and the trigger function.
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0064"
down_revision: str | None = "0063"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLES = ("decision_trails", "decision_trail_segments")

APPEND_ONLY = """
CREATE OR REPLACE FUNCTION decision_trail_segments_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'decision_trail_segments are immutable (UPDATE is not allowed)'
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""


def _created(name: str) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "decision_trails" not in existing:
        op.create_table(
            "decision_trails",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("repo", sa.Text(), nullable=False),
            sa.Column("pr_number", sa.Integer(), nullable=False),
            sa.Column("pr_url", sa.Text(), nullable=False),
            sa.Column("branch", sa.Text(), nullable=True),
            sa.Column("work_item", sa.Text(), nullable=True),
            sa.Column("node", sa.Text(), nullable=True),
            sa.Column("harness", sa.String(length=32), nullable=False),
            sa.Column("user_id", sa.Uuid(), nullable=True),
            sa.Column("segments", sa.Integer(), server_default=sa.text("0"), nullable=False),
            sa.Column("size_bytes", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
            _created("created_at"),
            _created("updated_at"),
            sa.CheckConstraint("pr_number > 0", name="ck_decision_trails_pr_number"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", "repo", "pr_number", name="uq_decision_trails_pull_request"),
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_decision_trails_work_item ON decision_trails (tenant_id, work_item)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_decision_trails_updated ON decision_trails (tenant_id, updated_at)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_decision_trails_user_id ON decision_trails (user_id)")
    if "decision_trail_segments" not in existing:
        op.create_table(
            "decision_trail_segments",
            sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("trail_id", sa.Uuid(), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("trigger", sa.String(length=16), nullable=False),
            sa.Column("session_id", sa.Text(), nullable=False),
            sa.Column("harness", sa.String(length=32), nullable=False),
            sa.Column("profile_version", sa.Text(), nullable=True),
            sa.Column("head_sha", sa.String(length=64), nullable=True),
            sa.Column("entries", sa.Integer(), nullable=False),
            sa.Column("size_bytes", sa.BigInteger(), nullable=False),
            sa.Column("redactions", sa.Integer(), server_default=sa.text("0"), nullable=False),
            sa.Column("content", sa.LargeBinary(), nullable=False),
            sa.Column("content_sha256", sa.String(length=64), nullable=False),
            sa.Column("prev_hash", sa.String(length=64), nullable=False),
            sa.Column("hash", sa.String(length=64), nullable=False),
            sa.Column("created_by", sa.Text(), nullable=False),
            _created("created_at"),
            sa.CheckConstraint(
                "trigger IN ('pull_request', 'push')", name="ck_decision_trail_segments_trigger"
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["trail_id"], ["decision_trails.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("trail_id", "seq", name="uq_decision_trail_segments_seq"),
            sa.UniqueConstraint("trail_id", "content_sha256", name="uq_decision_trail_segments_content"),
        )
    op.execute(APPEND_ONLY)
    op.execute("DROP TRIGGER IF EXISTS decision_trail_segments_immutable ON decision_trail_segments")
    op.execute(
        "CREATE TRIGGER decision_trail_segments_immutable BEFORE UPDATE ON decision_trail_segments "
        "FOR EACH ROW EXECUTE FUNCTION decision_trail_segments_immutable()"
    )
    for table in TABLES:
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP FUNCTION IF EXISTS decision_trail_segments_immutable()")
