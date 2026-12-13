"""Migration 0024 (TEMPA-082): config drafts gain a nullable `origin`; existing drafts keep null.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

from alembic import command
from sqlalchemy import Engine, inspect, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0024"
PREVIOUS = "0023"


def origin_column(engine: Engine) -> bool:
    return "origin" in {c["name"] for c in inspect(engine).get_columns("config_drafts")}


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert origin_column(engine)
        command.downgrade(cfg, PREVIOUS)
        assert not origin_column(engine)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('t1', 'T1', '{}')"))
            conn.execute(
                text(
                    "INSERT INTO config_drafts "
                    "(id, tenant_id, title, bundle_id, revision, status, valid, issues) "
                    "VALUES (gen_random_uuid(), 't1', 'old', 'sha256:x', 1, 'open', true, '[]')"
                )
            )
        command.upgrade(cfg, REVISION)
        assert origin_column(engine)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT origin FROM config_drafts")).scalar_one() is None
    finally:
        truncate(engine)
        command.upgrade(cfg, "head")
