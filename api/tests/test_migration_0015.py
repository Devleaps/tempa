"""Migration 0015 (TEMPA-113): the requested tenant on device authorizations.

Runs the real migrations as the owner role, so it does not use the `db` fixture (its open session would block
the DDL).
"""

from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, inspect

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate


def columns(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return {c["name"] for c in inspect(engine).get_columns("device_authorizations")}
    finally:
        engine.dispose()


def test_upgrade_and_downgrade(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    previous = ScriptDirectory.from_config(cfg).get_revision("0015").down_revision
    assert isinstance(previous, str)
    try:
        command.downgrade(cfg, previous)
        assert "requested_tenant" not in columns(database_url)
        command.upgrade(cfg, "0015")
        assert "requested_tenant" in columns(database_url)
    finally:
        command.upgrade(cfg, "head")
