"""decision trails: which commits a session made, and which commits a pull request has

Revision ID: 0069
Revises: 0068
Create Date: 2027-01-01

docs/telemetry.md, "From a commit to its sessions".

- `decision_trail_commits` links a session to a commit: the repo, the commit, how the link was established
  (`tool_call`, `content`, `same_change`) and the commit's patch id, which stays the same when the commit is
  rebased. `part_seq` is the session's last part when the link was made. One row per (session, repo, commit,
  way).
- `decision_trail_pull_commits` is what is known of a pull request's commits, in the order it was reported: the
  commits on its branch (`commits`, a row per state of the branch) and the commits it was merged as (`merged`).
  The commits are a JSON list, with an index to find a row by a commit in it.

Both are hash-chained per trail and a trigger refuses UPDATE. Two tenant tables with the forced
`tenant_isolation` policy. Idempotent. Downgrade drops the tables and the trigger function.
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0069"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLES = ("decision_trail_commits", "decision_trail_pull_commits")

APPEND_ONLY = """
CREATE OR REPLACE FUNCTION decision_trail_commits_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% are immutable (UPDATE is not allowed)', TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""


def _chain() -> list[sa.Column[Any]]:
    return [
        sa.Column("prev_hash", sa.String(length=64), nullable=False),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    ]


def _create_commits() -> None:
    op.create_table(
        "decision_trail_commits",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("trail_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("repo", sa.Text(), nullable=False),
        sa.Column("sha", sa.String(length=64), nullable=False),
        sa.Column("branch", sa.Text(), nullable=True),
        sa.Column("how", sa.String(length=16), nullable=False),
        sa.Column("source_sha", sa.String(length=64), nullable=True),
        sa.Column("patch_id", sa.String(length=64), nullable=True),
        sa.Column("files_matched", sa.Integer(), nullable=True),
        sa.Column("files_changed", sa.Integer(), nullable=True),
        sa.Column("part_seq", sa.Integer(), nullable=True),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        *_chain(),
        sa.CheckConstraint(
            "how IN ('tool_call', 'content', 'same_change')", name="ck_decision_trail_commits_how"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["trail_id"], ["decision_trail_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("trail_id", "repo", "sha", "how", name="uq_decision_trail_commits_link"),
        sa.UniqueConstraint("trail_id", "position", name="uq_decision_trail_commits_position"),
    )


def _create_pull_commits() -> None:
    op.create_table(
        "decision_trail_pull_commits",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("trail_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("head_sha", sa.String(length=64), nullable=False),
        sa.Column("base", sa.Text(), nullable=True),
        sa.Column("how", sa.String(length=16), nullable=True),
        sa.Column("truncated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("commits", JSONB(), nullable=False),
        *_chain(),
        sa.CheckConstraint("kind IN ('commits', 'merged')", name="ck_decision_trail_pull_commits_kind"),
        sa.CheckConstraint(
            "(kind = 'merged') = (how IS NOT NULL)", name="ck_decision_trail_pull_commits_merged"
        ),
        sa.CheckConstraint("how IN ('merge', 'squash', 'rebase')", name="ck_decision_trail_pull_commits_how"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["trail_id"], ["decision_trails.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("trail_id", "position", name="uq_decision_trail_pull_commits_position"),
    )


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "decision_trail_commits" not in existing:
        _create_commits()
    if "decision_trail_pull_commits" not in existing:
        _create_pull_commits()
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_decision_trail_commits_sha "
        "ON decision_trail_commits (tenant_id, sha varchar_pattern_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_decision_trail_commits_patch "
        "ON decision_trail_commits (tenant_id, patch_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_decision_trail_pull_commits_commits "
        "ON decision_trail_pull_commits USING gin (commits jsonb_path_ops)"
    )
    op.execute(APPEND_ONLY)
    for table in TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_immutable ON {table}")
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION decision_trail_commits_immutable()"
        )
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP FUNCTION IF EXISTS decision_trail_commits_immutable()")
