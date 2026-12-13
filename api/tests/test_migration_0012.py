"""Migration 0012 (TEMPA-065): verified domains and join requests, up and down.

Runs the real migrations as the owner role between the previous revision and head, so it does not use the `db`
fixture (whose open session would block the DDL).
"""

from collections.abc import Iterator

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate


@pytest.fixture
def before_0012(database_url: str, engine: Engine) -> Iterator[str]:
    truncate(engine)
    cfg = alembic_config(database_url)
    previous = ScriptDirectory.from_config(cfg).get_revision("0012").down_revision
    assert isinstance(previous, str)
    command.downgrade(cfg, previous)
    with engine.begin() as conn:
        for tenant in ("devleaps", "acme"):
            conn.execute(
                text("INSERT INTO tenants (id, name, settings) VALUES (:t, :n, '{}')"),
                {"t": tenant, "n": tenant},
            )
    yield previous
    truncate(engine)
    command.upgrade(cfg, "head")


def insert_domain(engine: Engine, tenant: str, status: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tenant_domains (id, tenant_id, domain, token, status, created_by) "
                "VALUES (gen_random_uuid(), :t, 'acme.com', :token, :s, 'x')"
            ),
            {"t": tenant, "token": f"token-{tenant}", "s": status},
        )


def test_upgrade_and_downgrade(before_0012: str, database_url: str, engine: Engine) -> None:
    cfg = alembic_config(database_url)
    command.upgrade(cfg, "0012")
    tables = set(inspect(engine).get_table_names())
    assert {"tenant_domains", "join_requests"} <= tables
    with engine.connect() as conn:
        forced = conn.execute(
            text(
                "SELECT relname, relforcerowsecurity FROM pg_class "
                "WHERE relname IN ('tenant_domains', 'join_requests')"
            )
        ).all()
    assert {(r.relname, r.relforcerowsecurity) for r in forced} == {
        ("tenant_domains", True),
        ("join_requests", True),
    }
    # Claims may be pending in several tenants; verified in one only.
    insert_domain(engine, "devleaps", "pending")
    insert_domain(engine, "acme", "verified")
    with pytest.raises(IntegrityError, match="uq_tenant_domains_verified"), engine.begin() as conn:
        conn.execute(text("UPDATE tenant_domains SET status = 'verified' WHERE tenant_id = 'devleaps'"))
    with pytest.raises(IntegrityError, match="tenant_domain_join_policy"), engine.begin() as conn:
        conn.execute(text("UPDATE tenant_domains SET join_policy = 'always'"))

    command.upgrade(cfg, "0012")  # nothing to do
    command.downgrade(cfg, before_0012)
    tables = set(inspect(engine).get_table_names())
    assert not {"tenant_domains", "join_requests"} & tables
