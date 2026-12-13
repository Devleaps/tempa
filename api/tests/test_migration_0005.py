"""Migration 0005 (TEMPA-051) on seeded data: two tenants' rows, RLS policies and the audit chain per tenant.

Runs the real migrations as the owner role between 0004 and head, so it does not use the `db` fixture (whose
open session would block the DDL).
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.db.models import Base
from tempa_api.db.rls import system_context
from tests.conftest import alembic_config

TENANTS = ("devleaps", "acme")


def truncate(admin: Engine) -> None:
    """Empty every table the schema has at its current revision (tables of later migrations may not exist)."""
    existing = set(inspect(admin).get_table_names())
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables if t.name in existing)
    with admin.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture
def at_0004(database_url: str, engine: Engine) -> Iterator[str]:
    """The schema at 0004 (empty), back at head afterwards."""
    truncate(engine)
    cfg = alembic_config(database_url)
    command.downgrade(cfg, "0004")
    yield database_url
    truncate(engine)
    command.upgrade(cfg, "head")


def seed(owner: Engine, audit_tenants: list[str]) -> None:
    """What 0004 holds: two tenants with users, nodes, devices, a config version and a member, a pending
    device authorization, and audit rows in one global chain (the pre-0005 layout) for `audit_tenants`."""
    now = datetime.now(UTC)
    with owner.begin() as conn:
        for tenant in TENANTS:
            conn.execute(
                text("INSERT INTO tenants (id, name, settings) VALUES (:t, :n, '{}')"),
                {"t": tenant, "n": tenant},
            )
            node = conn.execute(
                text(
                    "INSERT INTO nodes (id, tenant_id, key, kind, name, path) "
                    "VALUES (gen_random_uuid(), :t, :k, 'tenant', :n, CAST(:p AS ltree)) RETURNING id"
                ),
                {"t": tenant, "k": tenant, "n": tenant, "p": tenant},
            ).scalar()
            user = conn.execute(
                text(
                    "INSERT INTO users (id, tenant_id, subject, email) "
                    "VALUES (gen_random_uuid(), :t, :s, :e) RETURNING id"
                ),
                {"t": tenant, "s": tenant, "e": f"dev@{tenant}.example"},
            ).scalar()
            conn.execute(
                text(
                    "INSERT INTO members (user_id, node_id, role, source) "
                    "VALUES (:u, :n, 'developer', 'manual')"
                ),
                {"u": user, "n": node},
            )
            conn.execute(
                text("INSERT INTO devices (id, user_id, name) VALUES (gen_random_uuid(), :u, :t)"),
                {"u": user, "t": tenant},
            )
            conn.execute(
                text(
                    "INSERT INTO config_versions (id, tenant_id, git_sha, status, errors) "
                    "VALUES (gen_random_uuid(), :t, :s, 'live', '[]')"
                ),
                {"t": tenant, "s": tenant},
            )
        conn.execute(
            text(
                "INSERT INTO device_authorizations (id, tenant_id, device_code_hash, user_code, status, "
                "interval, expires_at) VALUES (gen_random_uuid(), NULL, 'dc', 'PEND-0001', 'pending', 5, :x)"
            ),
            {"x": now + timedelta(minutes=10)},
        )
        prev = audit.GENESIS
        for i, tenant in enumerate(audit_tenants):
            row = SimpleNamespace(
                tenant_id=tenant,
                at=now + timedelta(seconds=i),
                actor=f"a{i}",
                action="auth.login",
                target=None,
                node_path=None,
                channel="api",
                details={"i": i},
            )
            digest = audit.digest(prev, row)  # type: ignore[arg-type]
            conn.execute(
                text(
                    "INSERT INTO audit_log (tenant_id, at, actor, action, channel, details, prev_hash, hash) "
                    "VALUES (:t, :at, :actor, 'auth.login', 'api', CAST(:d AS jsonb), :p, :h)"
                ),
                {"t": tenant, "at": row.at, "actor": row.actor, "d": f'{{"i": {i}}}', "p": prev, "h": digest},
            )
            prev = digest


def audit_rows(admin: Engine) -> list[Any]:
    with admin.connect() as conn:
        return list(conn.execute(text("SELECT id, tenant_id, prev_hash, hash FROM audit_log ORDER BY id")))


def chains_ok(rows: list[Any], *, per_tenant: bool) -> bool:
    prev: dict[str | None, str] = {}
    for row in rows:
        key = row.tenant_id if per_tenant else None
        if row.prev_hash != prev.get(key, audit.GENESIS):
            return False
        prev[key] = row.hash
    return True


def rls_state(admin: Engine) -> set[tuple[str, bool, bool]]:
    with admin.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind = 'r' AND relname NOT LIKE 'alembic\\_version%' "
                # The cloud module's tables (TEMPA-346): their own migrations, which a core downgrade leaves.
                "AND relname NOT LIKE 'cloud\\_%'"
            )
        )
        return {(r.relname, r.relrowsecurity, r.relforcerowsecurity) for r in rows}


def visible_as(owner: Engine, tenant: str | None) -> dict[str, int]:
    with owner.begin() as conn:
        if tenant:
            conn.execute(text("SELECT set_config('tempa.tenant_id', :t, true)"), {"t": tenant})
        return {
            table: int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() or 0)
            for table in ("tenants", "users", "nodes", "members", "devices", "config_versions", "audit_log")
        }


def test_upgrade_rechains_per_tenant_enables_rls_and_downgrade_restores(
    at_0004: str, owner_engine: Engine, engine: Engine
) -> None:
    order = ["devleaps", "devleaps", "acme", "devleaps", "acme", "acme", "devleaps"]
    seed(owner_engine, order)
    before = audit_rows(engine)
    assert chains_ok(before, per_tenant=False) and not chains_ok(before, per_tenant=True)
    assert all(not forced for _, _, forced in rls_state(engine))
    cfg = alembic_config(at_0004)

    command.upgrade(cfg, "head")
    after = audit_rows(engine)
    assert [(r.id, r.tenant_id) for r in after] == [(r.id, r.tenant_id) for r in before]
    assert chains_ok(after, per_tenant=True)
    # The leading devleaps rows chained to their own tenant already and kept their hashes.
    assert [r.hash for r in after[:2]] == [r.hash for r in before[:2]]
    assert all(enabled and forced for _, enabled, forced in rls_state(engine))
    assert visible_as(owner_engine, None) == dict.fromkeys(visible_as(owner_engine, None), 0)
    for tenant in TENANTS:
        seen = visible_as(owner_engine, tenant)
        assert seen == {
            "tenants": 1,
            "users": 1,
            "nodes": 1,
            "members": 1,
            "devices": 1,
            "config_versions": 1,
            "audit_log": order.count(tenant),
        }

    with Session(owner_engine) as session, system_context(session, "test"):
        # The migration's frozen hash matches tempa_api.audit's: every tenant's chain verifies.
        result = audit.verify(session)
        assert (result.ok, result.checked, result.tenants) == (True, len(order), 2)

    command.downgrade(cfg, "0004")
    restored = audit_rows(engine)
    assert chains_ok(restored, per_tenant=False)
    assert [r.hash for r in restored] == [r.hash for r in before]  # the original global chain, exactly
    assert all(not enabled and not forced for _, enabled, forced in rls_state(engine))

    command.upgrade(cfg, "head")  # again: same per-tenant chain (deterministic)
    assert [r.hash for r in audit_rows(engine)] == [r.hash for r in after]


def test_one_tenant_in_the_log_rewrites_nothing(at_0004: str, owner_engine: Engine, engine: Engine) -> None:
    seed(owner_engine, ["devleaps"] * 4)
    before = audit_rows(engine)
    command.upgrade(alembic_config(at_0004), "head")
    assert audit_rows(engine) == before


def test_a_broken_chain_is_never_rechained(at_0004: str, owner_engine: Engine, engine: Engine) -> None:
    seed(owner_engine, ["devleaps", "acme", "devleaps"])
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text("UPDATE audit_log SET prev_hash = repeat('1', 64) WHERE id = 2"))
    before = audit_rows(engine)
    cfg = alembic_config(at_0004)
    with pytest.raises(RuntimeError, match="broken at row 2"):
        command.upgrade(cfg, "head")
    assert audit_rows(engine) == before  # rolled back, still at 0004
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0004"
