"""Migration 0064 (#678): the decision trail tables with forced row-level security and the trigger that keeps
segments immutable; the downgrade drops them and the upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0064"
PREVIOUS = "0063"
TABLES = {"decision_trails", "decision_trail_segments"}


def tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names()) & TABLES


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert tables(engine) == set()
        command.upgrade(cfg, REVISION)
        assert tables(engine) == TABLES
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)  # again: the tables, policies and trigger stay
        with engine.begin() as conn:
            forced = conn.execute(
                text(
                    "SELECT relname, relforcerowsecurity FROM pg_class "
                    "WHERE relname IN ('decision_trails', 'decision_trail_segments')"
                )
            ).all()
            assert sorted(forced) == [("decision_trail_segments", True), ("decision_trails", True)]
            # The owner meets the forced policies too: arrange the rows in the system context.
            conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('zz-test-0064', 'zz', '{}')"))
            conn.execute(
                text(
                    "INSERT INTO decision_trails (id, tenant_id, repo, pr_number, pr_url, harness) VALUES "
                    "('00000000-0000-0000-0000-000000000064', 'zz-test-0064', 'github.com/zz/app', 1, "
                    "'https://github.com/zz/app/pull/1', 'claude-code')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO decision_trail_segments (tenant_id, trail_id, seq, trigger, session_id, "
                    "harness, entries, size_bytes, content, content_sha256, prev_hash, hash, created_by) "
                    "VALUES "
                    "('zz-test-0064', '00000000-0000-0000-0000-000000000064', 1, 'pull_request', 's', "
                    "'claude-code', 1, 1, 'x', :h, :h, :h, 'zz')"
                ),
                {"h": "0" * 64},
            )
        with pytest.raises(DBAPIError, match="immutable"), engine.begin() as conn:
            conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
            conn.execute(text("UPDATE decision_trail_segments SET session_id = 'other'"))
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
            # A delete (the retention purge, the tenant's deletion) stays possible.
            conn.execute(text("DELETE FROM decision_trail_segments"))
            conn.execute(text("DELETE FROM decision_trails"))
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
