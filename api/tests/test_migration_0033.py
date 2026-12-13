"""Migration 0033 (TEMPA-071): the tenant's plan column comes and goes, keeps what was set, and the upgrade
runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

from alembic import command
from sqlalchemy import Engine, inspect, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0033"
PREVIOUS = "0032"


def has_plan(engine: Engine) -> bool:
    return "plan" in {c["name"] for c in inspect(engine).get_columns("tenants")}


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert has_plan(engine)
        command.downgrade(cfg, PREVIOUS)
        assert not has_plan(engine)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('zz-test-0033', 'Z', '{}')"))
        command.upgrade(cfg, REVISION)
        assert has_plan(engine)
        with engine.begin() as conn:
            # An existing tenant is on the catalogue's default plan (NULL) until someone sets one.
            assert conn.execute(text("SELECT plan FROM tenants WHERE id = 'zz-test-0033'")).scalar() is None
            conn.execute(text("UPDATE tenants SET plan = 'team' WHERE id = 'zz-test-0033'"))
        # Re-running the upgrade over the existing column is harmless and keeps the value.
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            assert conn.execute(text("SELECT plan FROM tenants WHERE id = 'zz-test-0033'")).scalar() == "team"
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
