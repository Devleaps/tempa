"""Migration 0041 (TEMPA-170): `tenants.billed_to` (every tenant starts `client`, checked) and the partner's
seat breakdown come and go, and the upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0041"
PREVIOUS = "0040"


def has(engine: Engine, table: str, column: str) -> bool:
    return column in {c["name"] for c in inspect(engine).get_columns(table)}


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert not has(engine, "tenants", "billed_to")
        assert not has(engine, "billing_seat_reports", "breakdown")
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('zz-test-0041', 'Z', '{}')"))
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            billed = conn.execute(text("SELECT billed_to FROM tenants WHERE id = 'zz-test-0041'")).scalar()
            assert billed == "client"
            conn.execute(text("UPDATE tenants SET billed_to = 'partner' WHERE id = 'zz-test-0041'"))
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text("UPDATE tenants SET billed_to = 'nobody' WHERE id = 'zz-test-0041'"))
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            billed = conn.execute(text("SELECT billed_to FROM tenants WHERE id = 'zz-test-0041'")).scalar()
            assert billed == "partner"
        assert has(engine, "billing_seat_reports", "breakdown")
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
