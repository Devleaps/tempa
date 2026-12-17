"""Migration 0027 (TEMPA-123): the policy modules cache, on a database with data.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL); the data is seeded and checked through the superuser engine.
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0027"
PREVIOUS = "0026"


def security(engine: Engine) -> tuple[bool, bool, list[str]] | None:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT c.relrowsecurity, c.relforcerowsecurity, "
                "array(SELECT polname::text FROM pg_policy WHERE polrelid = c.oid) AS policies "
                "FROM pg_class c WHERE c.relname = 'policy_modules'"
            )
        ).first()
    return (row[0], row[1], list(row[2])) if row else None


INSERT = text(
    "INSERT INTO policy_modules (tenant_id, source_hash, sha256, size, abi, opa, entrypoints, error, data) "
    "VALUES ('acme', :key, :sha, :size, '1.3', '1.22.0', '[]', :error, :data)"
)


def test_up_down_and_up_again_with_data(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert "policy_modules" not in inspect(engine).get_table_names()
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('acme', 'Acme', '{}')"))
        command.upgrade(cfg, REVISION)
        command.upgrade(cfg, REVISION)  # idempotent
        assert security(engine) == (True, True, ["tenant_isolation"])
        with engine.begin() as conn:
            conn.execute(
                INSERT, {"key": "a" * 64, "sha": "b" * 64, "size": 4, "error": None, "data": b"wasm"}
            )
            conn.execute(INSERT, {"key": "c" * 64, "sha": None, "size": None, "error": "nope", "data": None})
        # A row is a module or a failed build, never both nor neither.
        for values in (
            {"key": "d" * 64, "sha": "e" * 64, "size": 4, "error": "nope", "data": b"wasm"},
            {"key": "f" * 64, "sha": None, "size": None, "error": None, "data": None},
        ):
            with pytest.raises(IntegrityError), engine.begin() as conn:
                conn.execute(INSERT, values)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM policy_modules")).scalar() == 2
        # Down drops the cache (the modules are rebuilt from the config store on first use); the tenant stays.
        command.downgrade(cfg, PREVIOUS)
        assert "policy_modules" not in inspect(engine).get_table_names()
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM tenants WHERE id = 'acme'")).scalar() == 1
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
