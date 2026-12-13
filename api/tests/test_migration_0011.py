"""Migration 0011 (TEMPA-055) on seeded data: tenant statuses, telemetry deletions, the audit log purge.

Runs the real migrations as the owner role between the previous revision and head, so it does not use the `db`
fixture (whose open session would block the DDL).
"""

from collections.abc import Iterator

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

GENESIS = "0" * 64


@pytest.fixture
def before_0011(database_url: str, engine: Engine) -> Iterator[str]:
    """The schema just before 0011, with two tenants and an audit row each; back at head afterwards."""
    truncate(engine)
    cfg = alembic_config(database_url)
    previous = ScriptDirectory.from_config(cfg).get_revision("0011").down_revision
    assert isinstance(previous, str)
    command.downgrade(cfg, previous)
    with engine.begin() as conn:  # the superuser: seeding is not what this test is about
        for tenant in ("devleaps", "acme"):
            conn.execute(
                text("INSERT INTO tenants (id, name, settings) VALUES (:t, :n, '{}')"),
                {"t": tenant, "n": tenant},
            )
            conn.execute(
                text(
                    "INSERT INTO audit_log (tenant_id, at, actor, action, channel, details, prev_hash, hash) "
                    "VALUES (:t, now(), 'a', 'auth.login', 'api', '{}', :g, :h)"
                ),
                {"t": tenant, "g": GENESIS, "h": f"hash-{tenant}"},
            )
    yield previous
    truncate(engine)
    command.upgrade(cfg, "head")


def purge(url: str, tenant: str) -> int:
    """Mark the tenant deleting and purge its audit log, as the owner role in the system context."""
    owner = create_engine(url)
    try:
        with owner.begin() as conn:
            conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
            conn.execute(text("UPDATE tenants SET status = 'deleting' WHERE id = :t"), {"t": tenant})
            return int(conn.execute(text("SELECT purge_tenant_audit_log(:t)"), {"t": tenant}).scalar_one())
    finally:
        owner.dispose()


def test_upgrade_and_downgrade(before_0011: str, database_url: str, engine: Engine) -> None:
    cfg = alembic_config(database_url)
    command.upgrade(cfg, "0011")
    with engine.connect() as conn:
        statuses = {r.id: r.status for r in conn.execute(text("SELECT id, status FROM tenants"))}
        assert statuses == {"devleaps": "active", "acme": "active"}
        with pytest.raises(DBAPIError, match="tenant_status"):
            conn.execute(text("UPDATE tenants SET status = 'gone'"))
        conn.rollback()
    assert "telemetry_deletions" in inspect(engine).get_table_names()
    assert purge(database_url, "acme") == 1
    with engine.connect() as conn:
        assert conn.execute(text("SELECT tenant_id FROM audit_log")).scalars().all() == ["devleaps"]

    command.downgrade(cfg, before_0011)
    assert "telemetry_deletions" not in inspect(engine).get_table_names()
    assert "status" not in {c["name"] for c in inspect(engine).get_columns("tenants")}
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM pg_proc WHERE proname = 'purge_tenant_audit_log'")
            ).scalar()
            == 0
        )
        # 0002's trigger again: no exception for a marked tenant.
        conn.execute(text("SELECT set_config('tempa.audit_purge', 'devleaps', true)"))
        with pytest.raises(DBAPIError, match="append-only"):
            conn.execute(text("DELETE FROM audit_log WHERE tenant_id = 'devleaps'"))
        conn.rollback()
