"""Migration 0042 (TEMPA-091): `config_rollouts` and `config_kill_switches` come and go, one active rollout
and one engaged switch per tenant and node are enforced by the database, and the upgrade runs twice without
harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0042"
PREVIOUS = "0041"
TENANT = "zz-test-0042"


def tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def seed(engine: Engine) -> str:
    with engine.begin() as conn:
        conn.execute(text(f"INSERT INTO tenants (id, name, settings) VALUES ('{TENANT}', 'Z', '{{}}')"))
        return str(
            conn.execute(
                text(
                    "INSERT INTO config_versions (id, tenant_id, source, source_ref, status, errors) VALUES "
                    f"(gen_random_uuid(), '{TENANT}', 'ui', 'v1', 'valid', '[]') RETURNING id"
                )
            ).scalar()
        )


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert not tables(engine) & {"config_rollouts", "config_kill_switches"}
        command.upgrade(cfg, REVISION)
        version = seed(engine)
        rollout = (
            "INSERT INTO config_rollouts (id, tenant_id, version_id, nodes, status, created_by) VALUES "
            f"(gen_random_uuid(), '{TENANT}', '{version}', '[\"team-a\"]', 'active', 'x')"
        )
        with engine.begin() as conn:
            conn.execute(text(rollout))
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(rollout))  # a second active rollout
        switch = (
            "INSERT INTO config_kill_switches (id, tenant_id, node, mode, reason, created_by) VALUES "
            f"(gen_random_uuid(), '{TENANT}', NULL, 'minimal', 'r', 'x')"
        )
        with engine.begin() as conn:
            conn.execute(text(switch))
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(switch))  # the tenant's switch engaged twice
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(switch.replace("NULL, 'minimal'", "'team-a', 'last_good'")))  # no fallback
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM config_rollouts")).scalar() == 1
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
