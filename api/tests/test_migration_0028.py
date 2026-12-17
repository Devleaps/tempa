"""Migration 0028 (TEMPA-132): the device's account kind and attestation columns come and go, and the upgrade
runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

from alembic import command
from sqlalchemy import Engine, inspect

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0028"
PREVIOUS = "0027"
COLUMNS = {"account_kind", "account_signal", "training_attested_at", "training_attested_cli"}


def account_columns(engine: Engine) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns("devices")} & COLUMNS


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert account_columns(engine) == COLUMNS
        command.downgrade(cfg, PREVIOUS)
        assert account_columns(engine) == set()
        command.upgrade(cfg, REVISION)
        assert account_columns(engine) == COLUMNS
        # Re-running the upgrade over existing columns is harmless.
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        assert account_columns(engine) == COLUMNS
    finally:
        command.upgrade(cfg, "head")
