"""Migration 0040 (TEMPA-108): the funnel counts table comes and goes, refuses an unknown step, and the
upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0040"
PREVIOUS = "0039"


def has_table(engine: Engine) -> bool:
    return "funnel_daily" in inspect(engine).get_table_names()


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert has_table(engine)
        command.downgrade(cfg, PREVIOUS)
        assert not has_table(engine)
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO funnel_daily (day, step, count) VALUES (current_date, 'visit_home', 4)")
            )
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(
                text("INSERT INTO funnel_daily (day, step, count) VALUES (current_date, 'visit_x', 1)")
            )
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            assert conn.execute(text("SELECT sum(count) FROM funnel_daily")).scalar() == 4
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
