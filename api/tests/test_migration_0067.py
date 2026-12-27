"""Migration 0067: the installation ID columns come and go, and the upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

from alembic import command
from sqlalchemy import Engine, inspect

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0067"
PREVIOUS = "0066"
TABLES = {"devices", "device_authorizations"}


def tables_with_the_column(engine: Engine) -> set[str]:
    columns = inspect(engine).get_columns
    return {t for t in TABLES if "installation_id" in {c["name"] for c in columns(t)}}


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert tables_with_the_column(engine) == TABLES
        command.downgrade(cfg, PREVIOUS)
        assert tables_with_the_column(engine) == set()
        command.upgrade(cfg, REVISION)
        assert tables_with_the_column(engine) == TABLES
        # Re-running the upgrade over existing columns is harmless.
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        assert tables_with_the_column(engine) == TABLES
    finally:
        command.upgrade(cfg, "head")
