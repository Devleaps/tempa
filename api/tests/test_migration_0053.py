"""Migration 0053 (TEMPA-227) on seeded data: the purge moves to the owner's job, and runs twice cleanly.

Runs the real migrations as the owner role between the previous revision and head, so it does not use the `db`
fixture (whose open session would block the DDL).
"""

from collections.abc import Iterator

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, text

from tempa_api import audit
from tests.conftest import APP_ROLE, alembic_config
from tests.test_migration_0005 import truncate

TENANTS = {"zz-test-m53-live": "active", "zz-test-m53-gone": "deleting", "zz-test-m53-paused": "suspended"}


@pytest.fixture
def before_0053(database_url: str, engine: Engine) -> Iterator[str]:
    """The schema just before 0053 with three tenants (one `deleting` without a time, as a delete before 0053
    left it) and a chained audit row each; back at head afterwards."""
    truncate(engine)
    cfg = alembic_config(database_url)
    previous = ScriptDirectory.from_config(cfg).get_revision("0053").down_revision
    assert isinstance(previous, str)
    command.downgrade(cfg, previous)
    with engine.begin() as conn:  # the superuser: seeding is not what this test is about
        for tenant, status in TENANTS.items():
            conn.execute(
                text("INSERT INTO tenants (id, name, settings, status) VALUES (:t, :n, '{}', :s)"),
                {"t": tenant, "n": tenant, "s": status},
            )
            conn.execute(
                text(
                    "INSERT INTO audit_log (tenant_id, at, actor, action, channel, details, prev_hash, hash) "
                    "VALUES (:t, now(), 'a', 'auth.login', 'api', '{}', :g, :h)"
                ),
                {"t": tenant, "g": audit.GENESIS, "h": f"hash-{tenant}"},
            )
    yield previous
    truncate(engine)
    command.upgrade(cfg, "head")


def can_purge(engine: Engine, role: str) -> bool:
    with engine.connect() as conn:
        return bool(
            conn.scalar(
                text("SELECT has_function_privilege(:r, 'purge_tenant_audit_log(text)', 'EXECUTE')"),
                {"r": role},
            )
        )


def test_upgrade_revokes_the_app_roles_purge_and_keeps_every_row(
    before_0053: str, database_url: str, engine: Engine
) -> None:
    cfg = alembic_config(database_url)
    assert can_purge(engine, APP_ROLE)  # 0011 and 0044 gave it
    command.upgrade(cfg, "head")
    command.downgrade(cfg, before_0053)
    command.upgrade(cfg, "head")  # re-runnable

    assert not can_purge(engine, APP_ROLE)
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT id, status, status_changed_at FROM tenants ORDER BY id")).all()
        assert {r.id: r.status for r in rows} == TENANTS
        stamped = {r.id for r in rows if r.status_changed_at is not None}
        assert stamped == {
            "zz-test-m53-gone"
        }  # a deleting tenant gets a time, so the job's minimum age applies
        assert conn.scalar(text("SELECT count(*) FROM audit_log")) == len(TENANTS)


def test_downgrade_restores_0044s_grants(before_0053: str, database_url: str, engine: Engine) -> None:
    cfg = alembic_config(database_url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, before_0053)
    assert can_purge(engine, APP_ROLE)
    with engine.connect() as conn:
        gone = "SELECT to_regprocedure('purge_deleted_tenants(interval)')"
        assert conn.scalar(text(gone)) is None
