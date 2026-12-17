"""Migration 0021 (TEMPA-084): the config drafts table comes and goes, with its forced row-level security.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

from alembic import command
from sqlalchemy import Engine, inspect, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0021"
PREVIOUS = "0020"


def security(engine: Engine) -> tuple[bool, bool, list[str]] | None:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT c.relrowsecurity, c.relforcerowsecurity, "
                "array(SELECT polname::text FROM pg_policy WHERE polrelid = c.oid) AS policies "
                "FROM pg_class c WHERE c.relname = 'config_drafts'"
            )
        ).first()
    return (row[0], row[1], list(row[2])) if row else None


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert security(engine) == (True, True, ["tenant_isolation"])
        command.downgrade(cfg, PREVIOUS)
        assert "config_drafts" not in inspect(engine).get_table_names()
        command.upgrade(cfg, REVISION)
        assert security(engine) == (True, True, ["tenant_isolation"])
        columns = {c["name"] for c in inspect(engine).get_columns("config_drafts")}
        assert {
            "base_version_id",
            "bundle_id",
            "revision",
            "status",
            "issues",
            "published_version_id",
        } <= columns
    finally:
        command.upgrade(cfg, "head")
