"""decision trail check: the pull requests of a Git host, what the check said, and declarations

Revision ID: 0070
Revises: 0069
Create Date: 2027-01-01

docs/trail-check.md.

- `git_connections`: a tenant's access to an organisation on a Git host; the token is a tenant secret.
- `trail_check_repos`: the repos of a connection where the check applies, as last seen, and whether the host
  requires the status there.
- `trail_check_pulls`: the pull requests in them, with their commits as the host lists them. Kept when the
  connection is removed: they are evidence.
- `trail_check_results`: what the check said, a row per change, with the setting's value and the node that set it.
- `trail_declarations`: a person's statement about named commits.

A trigger refuses UPDATE on the last two. Five tenant tables with the forced `tenant_isolation` policy.
The tenant secrets get the kind `pull_request_token`. Idempotent. Downgrade drops the tables and the trigger function.
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0070"
down_revision: str | None = "0069"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
IMMUTABLE = ("trail_check_results", "trail_declarations")
OLD_KINDS = (
    "git_token",
    "git_ssh_key",
    "webhook_secret",
    "mcp_credential",
    "audit_webhook_secret",
    "audit_otlp_credential",
)
NEW_KIND = "pull_request_token"

REFUSE_UPDATE = """
CREATE OR REPLACE FUNCTION trail_check_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% are immutable (UPDATE is not allowed)', TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""


def _time(name: str, *, now: bool = False) -> sa.Column[Any]:
    default = sa.text("now()") if now else None
    return sa.Column(name, sa.DateTime(timezone=True), server_default=default, nullable=not now)


def _tenant() -> list[Any]:
    return [
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
    ]


def _connections() -> list[Any]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        *_tenant(),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("organization", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("failures", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        _time("last_success_at"),
        _time("next_attempt_at"),
        _time("running_until"),
        sa.Column("updated_by", sa.Text(), nullable=False),
        _time("created_at", now=True),
        _time("updated_at", now=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "kind", "organization", name="uq_git_connections_organization"),
        sa.CheckConstraint("kind IN ('azure_devops')", name="ck_git_connections_kind"),
    ]


def _repos() -> list[Any]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        *_tenant(),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("host_id", sa.Text(), nullable=False),
        sa.Column("repo", sa.Text(), nullable=False),
        sa.Column("default_branch", sa.Text(), nullable=True),
        sa.Column("node", sa.Text(), nullable=False),
        sa.Column("value", sa.String(length=8), nullable=False),
        sa.Column("set_by", sa.Text(), nullable=True),
        sa.Column("required", sa.Boolean(), nullable=True),
        _time("required_checked_at"),
        _time("seen_at", now=True),
        sa.ForeignKeyConstraint(["connection_id"], ["git_connections.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("connection_id", "host_id", name="uq_trail_check_repos_host_id"),
    ]


def _pulls() -> list[Any]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        *_tenant(),
        sa.Column("connection_id", sa.Uuid(), nullable=True),
        sa.Column("host_repo", JSONB(), nullable=False),
        sa.Column("repo", sa.Text(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("base", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("node", sa.Text(), nullable=False),
        sa.Column("head_sha", sa.String(length=64), nullable=True),
        sa.Column("iteration", sa.Integer(), nullable=True),
        sa.Column("commits", JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("truncated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _time("head_seen_at"),
        _time("refreshed_at"),
        sa.Column("posted", sa.Text(), nullable=True),
        sa.Column("bypassed", sa.Boolean(), nullable=True),
        _time("closed_at"),
        _time("checked_at", now=True),
        _time("created_at", now=True),
        sa.ForeignKeyConstraint(["connection_id"], ["git_connections.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "repo", "number", name="uq_trail_check_pulls_number"),
        sa.CheckConstraint(
            "status IN ('open', 'merged', 'abandoned', 'off')", name="ck_trail_check_pulls_status"
        ),
    ]


def _results() -> list[Any]:
    return [
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        *_tenant(),
        sa.Column("pull_id", sa.Uuid(), nullable=False),
        sa.Column("head_sha", sa.String(length=64), nullable=False),
        sa.Column("iteration", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("value", sa.String(length=8), nullable=False),
        sa.Column("set_by", sa.Text(), nullable=True),
        sa.Column("commits", JSONB(), nullable=False),
        _time("created_at", now=True),
        sa.ForeignKeyConstraint(["pull_id"], ["trail_check_pulls.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "state IN ('pending', 'passed', 'failed', 'off')", name="ck_trail_check_results_state"
        ),
        sa.CheckConstraint("value IN ('block', 'warn', 'off')", name="ck_trail_check_results_value"),
    ]


def _declarations() -> list[Any]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        *_tenant(),
        sa.Column("repo", sa.Text(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("commits", JSONB(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.Text(), nullable=False),
        _time("created_at", now=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("kind IN ('no_agent', 'trail_missing')", name="ck_trail_declarations_kind"),
    ]


TABLES = {
    "git_connections": _connections,
    "trail_check_repos": _repos,
    "trail_check_pulls": _pulls,
    "trail_check_results": _results,
    "trail_declarations": _declarations,
}
INDEXES = (
    "ix_trail_check_pulls_open ON trail_check_pulls (connection_id) WHERE status = 'open'",
    "ix_trail_check_results_pull ON trail_check_results (pull_id, id)",
    "ix_trail_declarations_commits ON trail_declarations USING gin (commits jsonb_path_ops)",
)


def _secret_kinds(kinds: Sequence[str]) -> None:
    op.execute("ALTER TABLE tenant_secrets DROP CONSTRAINT IF EXISTS tenant_secret_kind")
    listed = ", ".join(repr(kind) for kind in kinds)
    op.execute(f"ALTER TABLE tenant_secrets ADD CONSTRAINT tenant_secret_kind CHECK (kind IN ({listed}))")


def upgrade() -> None:
    _secret_kinds((*OLD_KINDS, NEW_KIND))
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for table, columns in TABLES.items():
        if table not in existing:
            op.create_table(table, *columns())
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    for index in INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {index}")
    op.execute(REFUSE_UPDATE)
    for table in IMMUTABLE:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_immutable ON {table}")
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION trail_check_immutable()"
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP FUNCTION IF EXISTS trail_check_immutable()")
    # Every tenant's rows: row-level security is forced on tenant_secrets, for the owner too.
    op.execute("SELECT set_config('tempa.system', 'on', true)")
    op.execute(f"DELETE FROM tenant_secrets WHERE kind = '{NEW_KIND}'")
    _secret_kinds(OLD_KINDS)
