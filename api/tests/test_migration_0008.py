"""Migration 0008 (TEMPA-052) on seeded data: the Entra directory claims move to `platform_settings`.

Runs the real migrations as the owner role between 0007 and head, so it does not use the `db` fixture (whose
open session would block the DDL).
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

CONFIG_KEYS = {
    "profile_ttl_seconds": 604800,
    "retention_days": {"events": 90},
    "default_node": "team-platform",
}
ACME, GLOBEX = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "99999999-8888-7777-6666-555555555555"
SEEDED: dict[str, dict[str, Any]] = {
    "devleaps": CONFIG_KEYS,
    "acme": CONFIG_KEYS | {"entra_tenant_ids": [ACME]},
    "globex": {"entra_tenant_ids": [GLOBEX]},
}


@pytest.fixture
def at_0007(database_url: str, engine: Engine) -> Iterator[str]:
    """The schema at 0007 (empty), back at head afterwards."""
    truncate(engine)
    cfg = alembic_config(database_url)
    command.downgrade(cfg, "0007")
    yield database_url
    truncate(engine)
    command.upgrade(cfg, "head")


def tenants(admin: Engine) -> dict[str, tuple[dict[str, Any], dict[str, Any] | None]]:
    with admin.connect() as conn:
        has_platform = conn.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'tenants' AND column_name = 'platform_settings'"
            )
        ).scalar()
        column = "platform_settings" if has_platform else "NULL"
        rows = conn.execute(text(f"SELECT id, settings, {column} FROM tenants"))
        return {r[0]: (r[1], r[2]) for r in rows}


def test_upgrade_moves_the_directory_claims_and_downgrade_restores_them(at_0007: str, engine: Engine) -> None:
    with engine.begin() as conn:  # the superuser: seeding is not what this test is about
        for tenant, settings in SEEDED.items():
            conn.execute(
                text("INSERT INTO tenants (id, name, settings) VALUES (:t, :n, CAST(:s AS jsonb))"),
                {"t": tenant, "n": tenant, "s": json.dumps(settings)},
            )
    cfg = alembic_config(at_0007)

    command.upgrade(cfg, "0008")
    after = tenants(engine)
    assert after["devleaps"] == (CONFIG_KEYS, {})
    assert after["acme"] == (CONFIG_KEYS, {"entra_tenant_ids": [ACME]})
    assert after["globex"] == ({}, {"entra_tenant_ids": [GLOBEX]})

    with engine.begin() as conn:  # a platform key the old code does not know is dropped on downgrade
        conn.execute(
            text("UPDATE tenants SET platform_settings = platform_settings || '{\"feature_flags\": {}}'")
        )
    command.downgrade(cfg, "0007")
    assert tenants(engine) == {tenant: (settings, None) for tenant, settings in SEEDED.items()}

    command.upgrade(cfg, "head")
    assert tenants(engine) == after
