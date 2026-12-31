"""decision trails per session: every agent session's transcript in numbered, hash-chained parts

Revision ID: 0068
Revises: 0067
Create Date: 2026-12-31

docs/telemetry.md, "Decision trail".

- `decision_trail_sessions` is one record per (tenant, person, session): the harness, the repo, the node, and the
  counters its status is derived from (`last_seq`, `parts`, `gaps`, `end_seq`). `linked_at` is set when the
  session is known to belong to a pull request; a session without it is deleted after the shorter
  `decision_trail_unlinked_retention_days`.
- `decision_trail_session_parts` holds what the CLI sent, one row per part: `content` (redacted JSONL, gzip),
  a `gap` (something is not there, and why) or an `end` (the session ended). `seq` is the CLI's number, `position`
  the order of arrival, which `prev_hash` and `hash` chain, so parts may arrive out of order. A trigger refuses
  UPDATE.
- An index on the pull request trails' segments by session, to find whether a session has one.

The pull request trails (0064) are not changed. Two tenant tables with the forced `tenant_isolation` policy.
Idempotent. Downgrade drops the tables, the trigger function and the index.
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0068"
down_revision: str | None = "0067"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLES = ("decision_trail_sessions", "decision_trail_session_parts")

APPEND_ONLY = """
CREATE OR REPLACE FUNCTION decision_trail_session_parts_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'decision_trail_session_parts are immutable (UPDATE is not allowed)'
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""


def _created(name: str) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def _count(name: str, type_: sa.types.TypeEngine[Any] | None = None) -> sa.Column[Any]:
    return sa.Column(name, type_ or sa.Integer(), server_default=sa.text("0"), nullable=False)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "decision_trail_sessions" not in existing:
        op.create_table(
            "decision_trail_sessions",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Uuid(), nullable=True),
            sa.Column("session_id", sa.Text(), nullable=False),
            sa.Column("harness", sa.String(length=32), nullable=False),
            sa.Column("repo", sa.Text(), nullable=True),
            sa.Column("branch", sa.Text(), nullable=True),
            sa.Column("work_item", sa.Text(), nullable=True),
            sa.Column("node", sa.Text(), nullable=True),
            _count("last_seq"),
            _count("parts"),
            _count("gaps"),
            sa.Column("end_seq", sa.Integer(), nullable=True),
            _count("size_bytes", sa.BigInteger()),
            sa.Column("linked_at", sa.DateTime(timezone=True), nullable=True),
            _created("created_at"),
            _created("updated_at"),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "tenant_id", "user_id", "session_id", name="uq_decision_trail_sessions_session"
            ),
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_decision_trail_sessions_updated "
        "ON decision_trail_sessions (tenant_id, updated_at)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_decision_trail_sessions_work_item "
        "ON decision_trail_sessions (tenant_id, work_item)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_decision_trail_sessions_user_id ON decision_trail_sessions (user_id)"
    )
    if "decision_trail_session_parts" not in existing:
        op.create_table(
            "decision_trail_session_parts",
            sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("trail_id", sa.Uuid(), nullable=False),
            sa.Column("position", sa.Integer(), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(length=16), nullable=False),
            sa.Column("reason", sa.String(length=32), nullable=True),
            sa.Column("agent_id", sa.Text(), nullable=True),
            sa.Column("agent_type", sa.Text(), nullable=True),
            sa.Column("harness", sa.String(length=32), nullable=False),
            sa.Column("repo", sa.Text(), nullable=True),
            sa.Column("branch", sa.Text(), nullable=True),
            sa.Column("head_sha", sa.String(length=64), nullable=True),
            sa.Column("profile_version", sa.Text(), nullable=True),
            _count("entries"),
            _count("size_bytes", sa.BigInteger()),
            _count("redactions"),
            _count("lost_bytes", sa.BigInteger()),
            sa.Column("content", sa.LargeBinary(), nullable=True),
            sa.Column("content_sha256", sa.String(length=64), nullable=False),
            sa.Column("captured_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("prev_hash", sa.String(length=64), nullable=False),
            sa.Column("hash", sa.String(length=64), nullable=False),
            sa.Column("created_by", sa.Text(), nullable=False),
            _created("created_at"),
            sa.CheckConstraint(
                "kind IN ('content', 'gap', 'end')", name="ck_decision_trail_session_parts_kind"
            ),
            sa.CheckConstraint("seq > 0", name="ck_decision_trail_session_parts_seq"),
            sa.CheckConstraint(
                "(kind = 'content') = (content IS NOT NULL)", name="ck_decision_trail_session_parts_content"
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["trail_id"], ["decision_trail_sessions.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("trail_id", "seq", name="uq_decision_trail_session_parts_seq"),
            sa.UniqueConstraint("trail_id", "position", name="uq_decision_trail_session_parts_position"),
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_decision_trail_segments_session "
        "ON decision_trail_segments (tenant_id, session_id)"
    )
    op.execute(APPEND_ONLY)
    op.execute(
        "DROP TRIGGER IF EXISTS decision_trail_session_parts_immutable ON decision_trail_session_parts"
    )
    op.execute(
        "CREATE TRIGGER decision_trail_session_parts_immutable BEFORE UPDATE ON decision_trail_session_parts "
        "FOR EACH ROW EXECUTE FUNCTION decision_trail_session_parts_immutable()"
    )
    for table in TABLES:
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_decision_trail_segments_session")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP FUNCTION IF EXISTS decision_trail_session_parts_immutable()")
