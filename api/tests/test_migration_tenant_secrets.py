"""The tenant_secrets migration (TEMPA-053): the table and its forced policy come and go.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

from alembic import command
from sqlalchemy import Engine, inspect, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0014"
PREVIOUS = "0013"


def policy(admin: Engine) -> tuple[bool, bool, list[str]] | None:
    with admin.connect() as conn:
        row = conn.execute(
            text(
                "SELECT c.relrowsecurity, c.relforcerowsecurity, "
                "array(SELECT polname::text FROM pg_policy WHERE polrelid = c.oid) "
                "FROM pg_class c WHERE c.relname = 'tenant_secrets'"
            )
        ).one_or_none()
    return (row[0], row[1], list(row[2])) if row else None


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert policy(engine) == (True, True, ["tenant_isolation"])
        command.downgrade(cfg, PREVIOUS)
        assert "tenant_secrets" not in inspect(engine).get_table_names()
        assert policy(engine) is None
        command.upgrade(cfg, REVISION)
        assert policy(engine) == (True, True, ["tenant_isolation"])
        command.downgrade(cfg, PREVIOUS)
    finally:
        command.upgrade(cfg, "head")
    assert policy(engine) == (True, True, ["tenant_isolation"])
