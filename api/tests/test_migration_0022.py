"""The partner tenants migration (TEMPA-168): its columns, checks, table and forced policy come and go.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0022"
PREVIOUS = "0021"


def state(admin: Engine) -> dict[str, object]:
    inspector = inspect(admin)
    with admin.connect() as conn:
        policy = conn.execute(
            text(
                "SELECT c.relrowsecurity, c.relforcerowsecurity, "
                "array(SELECT polname::text FROM pg_policy WHERE polrelid = c.oid) "
                "FROM pg_class c WHERE c.relname = 'directory_requests' AND c.relkind = 'r'"
            )
        ).one_or_none()
    return {
        "tenant_columns": {c["name"] for c in inspector.get_columns("tenants")}
        & {"kind", "partner_id", "suspended_by"},
        "policy": tuple(policy) if policy else None,
    }


UP: dict[str, object] = {
    "tenant_columns": {"kind", "partner_id", "suspended_by"},
    "policy": (True, True, ["tenant_isolation"]),
}
DOWN: dict[str, object] = {"tenant_columns": set(), "policy": None}


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert state(engine) == UP
        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO tenants (id, name, settings, kind) VALUES ('p', 'P', '{}', 'partner')")
            )
            conn.execute(
                text("INSERT INTO tenants (id, name, settings, partner_id) VALUES ('c', 'C', '{}', 'p')")
            )
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text("UPDATE tenants SET partner_id = id WHERE id = 'c'"))
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text("UPDATE tenants SET kind = 'other' WHERE id = 'c'"))
        command.downgrade(cfg, PREVIOUS)
        assert state(engine) == DOWN
        command.upgrade(cfg, REVISION)
        assert state(engine) == UP
        with engine.connect() as conn:
            assert conn.execute(text("SELECT kind FROM tenants WHERE id = 'c'")).scalar() == "standard"
        command.downgrade(cfg, PREVIOUS)
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
    assert state(engine) == UP
