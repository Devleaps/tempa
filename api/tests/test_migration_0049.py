"""Migration 0049 (TEMPA-229): `user_sessions` and `spent_login_codes` come and go, are system-only under
forced row-level security, and the upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

from alembic import command
from sqlalchemy import Engine, inspect, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0049"
PREVIOUS = "0048"
TABLES = {"user_sessions", "spent_login_codes"}


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert not TABLES & set(inspect(engine).get_table_names())
        command.upgrade(cfg, REVISION)
        assert set(inspect(engine).get_table_names()) >= TABLES
        with engine.begin() as conn:
            forced = conn.execute(
                text(
                    "SELECT relname, relforcerowsecurity FROM pg_class "
                    "WHERE relname IN ('user_sessions', 'spent_login_codes')"
                )
            ).all()
            conn.execute(text("INSERT INTO user_sessions (sid, expires_at) VALUES ('zz-test-0049', now())"))
        assert {(r.relname, r.relforcerowsecurity) for r in forced} == {(t, True) for t in TABLES}
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)  # again: keeps the table and its rows
        with engine.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM user_sessions")).scalar() == 1
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
