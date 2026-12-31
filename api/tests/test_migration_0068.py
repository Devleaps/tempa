"""Migration 0068: the session trail tables with forced row-level security and the trigger that keeps
parts immutable; the downgrade drops them and the upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0068"
PREVIOUS = "0067"
TABLES = {"decision_trail_sessions", "decision_trail_session_parts"}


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
                    "WHERE relname IN ('decision_trail_sessions', 'decision_trail_session_parts')"
                )
            ).all()
            assert sorted(forced) == [
                ("decision_trail_session_parts", True),
                ("decision_trail_sessions", True),
            ]
            # The owner meets the forced policies too: arrange the rows in the system context.
            conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('zz-test-0068', 'zz', '{}')"))
            conn.execute(
                text(
                    "INSERT INTO decision_trail_sessions (id, tenant_id, session_id, harness) VALUES "
                    "('00000000-0000-0000-0000-000000000068', 'zz-test-0068', 's', "
                    "'claude-code')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO decision_trail_session_parts (tenant_id, trail_id, position, seq, kind, "
                    "harness, entries, size_bytes, content, content_sha256, prev_hash, hash, created_by) "
                    "VALUES "
                    "('zz-test-0068', '00000000-0000-0000-0000-000000000068', 1, 1, 'content', "
                    "'claude-code', 1, 1, 'x', :h, :h, :h, 'zz')"
                ),
                {"h": "0" * 64},
            )
        with pytest.raises(DBAPIError, match="immutable"), engine.begin() as conn:
            conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
            conn.execute(text("UPDATE decision_trail_session_parts SET reason = 'other'"))
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
            # A delete (the retention purge, the tenant's deletion) stays possible.
            conn.execute(text("DELETE FROM decision_trail_session_parts"))
            conn.execute(text("DELETE FROM decision_trail_sessions"))
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
