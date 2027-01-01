"""Migration 0069: the tables with the commits of sessions and pull requests, with forced row-level security
and the trigger that keeps them immutable; the downgrade drops them and the upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0069"
PREVIOUS = "0068"
TABLES = {"decision_trail_commits", "decision_trail_pull_commits"}
TENANT = "zz-test-0069"
TRAIL = "00000000-0000-0000-0000-000000000069"


def tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names()) & TABLES


def seed(engine: Engine) -> None:
    chain = {"t": TENANT, "trail": TRAIL, "h": "0" * 64, "sha": "a" * 40}
    statements = (
        "INSERT INTO tenants (id, name, settings) VALUES (:t, 'zz', '{}')",
        "INSERT INTO decision_trail_sessions (id, tenant_id, session_id, harness) "
        "VALUES (:trail, :t, 's', 'claude-code')",
        "INSERT INTO decision_trails (id, tenant_id, repo, pr_number, pr_url, harness) "
        "VALUES (:trail, :t, 'example.com/zz', 1, 'https://example.com/zz/1', 'claude-code')",
        "INSERT INTO decision_trail_commits (tenant_id, trail_id, position, repo, sha, how, prev_hash, hash, "
        "created_by) VALUES (:t, :trail, 1, 'example.com/zz', :sha, 'tool_call', :h, :h, 'zz')",
        "INSERT INTO decision_trail_pull_commits (tenant_id, trail_id, position, kind, head_sha, commits, "
        "prev_hash, hash, created_by) VALUES (:t, :trail, 1, 'commits', :sha, '[]', :h, :h, 'zz')",
    )
    with engine.begin() as conn:
        # The owner meets the forced policies too: arrange the rows in the system context.
        conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
        for statement in statements:
            conn.execute(text(statement), chain)


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert tables(engine) == set()
        command.upgrade(cfg, REVISION)
        assert tables(engine) == TABLES
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)  # again: the tables, policies and triggers stay
        seed(engine)
        for table in TABLES:
            with engine.begin() as conn:
                forced = text("SELECT relforcerowsecurity FROM pg_class WHERE relname = :table")
                assert conn.scalar(forced, {"table": table}) is True
            with pytest.raises(DBAPIError, match="immutable"), engine.begin() as conn:
                conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
                conn.execute(text(f"UPDATE {table} SET created_by = 'other'"))
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
            # A delete (the retention purge, the tenant's deletion) takes them along.
            conn.execute(text("DELETE FROM decision_trail_sessions"))
            conn.execute(text("DELETE FROM decision_trails"))
            for table in TABLES:
                assert conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
