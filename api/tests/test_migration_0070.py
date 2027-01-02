"""Migration 0070: the tables of the decision trail check, with forced row-level security and the trigger that
keeps results and declarations immutable, and the secret kind for its token; the downgrade takes them away and
the upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0070"
PREVIOUS = "0069"
IMMUTABLE = {"trail_check_results", "trail_declarations"}
TABLES = {"git_connections", "trail_check_repos", "trail_check_pulls"} | IMMUTABLE
TENANT = "zz-test-0070"
ROW = "00000000-0000-0000-0000-000000000070"
SECRET = (
    "INSERT INTO tenant_secrets (id, tenant_id, name, kind, ciphertext, wrapped_key, kek_id, created_by) "
    "VALUES (gen_random_uuid(), :t, :kind, :kind, '', '', 'k', 'zz')"
)


def tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names()) & TABLES


def system(conn: Connection) -> None:
    """The owner meets the forced policies too: arrange rows in the system context."""
    conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))


def seed(engine: Engine) -> None:
    values = {"t": TENANT, "id": ROW, "sha": "a" * 40}
    statements = (
        "INSERT INTO tenants (id, name, settings) VALUES (:t, 'zz', '{}')",
        "INSERT INTO trail_check_pulls (id, tenant_id, host_repo, repo, number, url, status, node) "
        "VALUES (:id, :t, '{}', 'example.com/zz', 1, 'https://example.com/zz/1', 'open', 'zz')",
        "INSERT INTO trail_check_results (tenant_id, pull_id, head_sha, iteration, state, description, "
        "value, commits) VALUES (:t, :id, :sha, 1, 'passed', 'zz', 'warn', '{}')",
        "INSERT INTO trail_declarations (id, tenant_id, repo, number, kind, reason, commits, created_by) "
        "VALUES (:id, :t, 'example.com/zz', 1, 'no_agent', 'zz', '[]', 'zz')",
    )
    with engine.begin() as conn:
        system(conn)
        for statement in statements:
            conn.execute(text(statement), values)
        for kind in ("pull_request_token", "webhook_secret"):
            conn.execute(text(SECRET), {"t": TENANT, "kind": kind})


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert tables(engine) == set()
        command.upgrade(cfg, REVISION)
        assert tables(engine) == TABLES
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)  # again: the tables, policies and triggers stay
        seed(engine)
        for table in TABLES:
            with engine.begin() as conn:
                forced = text("SELECT relforcerowsecurity FROM pg_class WHERE relname = :table")
                assert conn.scalar(forced, {"table": table}) is True
        for table in IMMUTABLE:
            with pytest.raises(DBAPIError, match="immutable"), engine.begin() as conn:
                system(conn)
                conn.execute(text(f"UPDATE {table} SET created_at = now()"))  # noqa: S608 (a constant)
        command.downgrade(cfg, PREVIOUS)
        with engine.begin() as conn:
            system(conn)
            kinds = conn.scalars(text("SELECT kind FROM tenant_secrets WHERE tenant_id = :t"), {"t": TENANT})
            assert kinds.all() == ["webhook_secret"]
        with pytest.raises(IntegrityError, match="tenant_secret_kind"), engine.begin() as conn:
            system(conn)
            conn.execute(text(SECRET), {"t": TENANT, "kind": "pull_request_token"})
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
