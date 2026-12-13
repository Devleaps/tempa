"""Migration 0018 (TEMPA-067): the device's login columns come and go.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

from alembic import command
from sqlalchemy import Engine, inspect

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0018"
PREVIOUS = "0017"
COLUMNS = {"login_provider", "login_mfa"}


def login_columns(engine: Engine, table: str) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns(table)} & COLUMNS


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        for table in ("devices", "device_authorizations"):
            assert login_columns(engine, table) == COLUMNS
        command.downgrade(cfg, PREVIOUS)
        for table in ("devices", "device_authorizations"):
            assert login_columns(engine, table) == set()
        command.upgrade(cfg, REVISION)
        for table in ("devices", "device_authorizations"):
            assert login_columns(engine, table) == COLUMNS
    finally:
        command.upgrade(cfg, "head")
