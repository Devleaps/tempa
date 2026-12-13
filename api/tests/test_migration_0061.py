"""Migration 0061: `user_sessions` gets `previous_refresh_jti` and `rotated_at`, a session from before keeps
its row with both empty, the downgrade drops them and the upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

from alembic import command
from sqlalchemy import Engine, inspect, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0061"
PREVIOUS = "0055"
COLUMNS = {"previous_refresh_jti", "rotated_at"}


def columns(engine: Engine) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns("user_sessions")}


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert not COLUMNS & columns(engine)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO user_sessions (sid, refresh_jti, expires_at) "
                    "VALUES ('zz-test-0061', 'zz-jti', now())"
                )
            )
        command.upgrade(cfg, REVISION)
        assert columns(engine) >= COLUMNS
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)  # again: keeps the columns and the rows
        with engine.begin() as conn:
            row = conn.execute(
                text("SELECT refresh_jti, previous_refresh_jti, rotated_at FROM user_sessions")
            ).one()
        assert tuple(row) == ("zz-jti", None, None)
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
