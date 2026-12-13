"""Migration 0039 (TEMPA-074): the plan change columns of `billing_accounts` come and go, keep their values
when the upgrade runs again, and start empty.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

from alembic import command
from sqlalchemy import Engine, inspect, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0039"
PREVIOUS = "0037"
COLUMNS = {"trial_end", "trial_used", "pending_plan", "pending_interval", "pending_at", "plan_until"}


def columns(engine: Engine) -> set[str]:
    return COLUMNS & {c["name"] for c in inspect(engine).get_columns("billing_accounts")}


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert columns(engine) == COLUMNS
        command.downgrade(cfg, PREVIOUS)
        assert columns(engine) == set()
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('zz-test-0039', 'Z', '{}')"))
            conn.execute(text("INSERT INTO billing_accounts (tenant_id) VALUES ('zz-test-0039')"))
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            row = conn.execute(text("SELECT trial_used, pending_plan FROM billing_accounts")).one()
            assert tuple(row) == (False, None)
            conn.execute(text("UPDATE billing_accounts SET pending_plan = 'team'"))
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            assert conn.execute(text("SELECT pending_plan FROM billing_accounts")).scalar() == "team"
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
