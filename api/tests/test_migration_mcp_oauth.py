"""The MCP OAuth migration (TEMPA-092): its three tables and their forced policies come and go.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

from alembic import command
from sqlalchemy import Engine, inspect, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0019"
PREVIOUS = "0018"
EXPECTED = {
    "mcp_clients": (True, True, ["system_only"]),
    "mcp_grants": (True, True, ["tenant_isolation"]),
    "mcp_refresh_tokens": (True, True, ["tenant_isolation"]),
}


def policies(admin: Engine) -> dict[str, tuple[bool, bool, list[str]]]:
    with admin.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
                "array(SELECT polname::text FROM pg_policy WHERE polrelid = c.oid) "
                "FROM pg_class c WHERE c.relname LIKE 'mcp\\_%' AND c.relkind = 'r'"
            )
        ).all()
    return {r[0]: (r[1], r[2], list(r[3])) for r in rows if r[0] in EXPECTED}  # not later mcp_ tables


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert policies(engine) == EXPECTED
        command.downgrade(cfg, PREVIOUS)
        assert not {"mcp_clients", "mcp_grants", "mcp_refresh_tokens"} & set(
            inspect(engine).get_table_names()
        )
        command.upgrade(cfg, REVISION)
        assert policies(engine) == EXPECTED
        command.downgrade(cfg, PREVIOUS)
    finally:
        command.upgrade(cfg, "head")
    assert policies(engine) == EXPECTED
