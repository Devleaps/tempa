"""Migration 0009 (TEMPA-064) on seeded data: config and manual roles side by side, the invitations table.

Runs the real migrations as the owner role between the previous revision and head, so it does not use the
`db` fixture (whose open session would block the DDL).
"""

from collections.abc import Iterator

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import DBAPIError

from tempa_api.db.rls import system_context
from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate


def previous(database_url: str) -> str:
    revision = ScriptDirectory.from_config(alembic_config(database_url)).get_revision("0009")
    assert revision is not None and isinstance(revision.down_revision, str)
    return revision.down_revision


@pytest.fixture
def before_0009(database_url: str, engine: Engine) -> Iterator[str]:
    truncate(engine)
    cfg = alembic_config(database_url)
    command.downgrade(cfg, previous(database_url))
    yield database_url
    truncate(engine)
    command.upgrade(cfg, "head")


def members(owner: Engine) -> set[tuple[str, str]]:
    with owner.begin() as conn, system_context(conn, "test"):
        return {(r.role, r.source) for r in conn.execute(text("SELECT role, source FROM members"))}


def add_member(owner: Engine, role: str, source: str) -> None:
    with owner.begin() as conn, system_context(conn, "test"):
        conn.execute(
            text(
                "INSERT INTO members (user_id, node_id, role, source) "
                "VALUES ('00000000-0000-0000-0000-000000000001', "
                "'00000000-0000-0000-0000-000000000002', :r, :s)"
            ),
            {"r": role, "s": source},
        )


def test_upgrade_and_downgrade(before_0009: str) -> None:
    owner = create_engine(before_0009)
    try:
        with owner.begin() as conn, system_context(conn, "test seed"):
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('t', 't', '{}')"))
            conn.execute(
                text(
                    "INSERT INTO nodes (id, tenant_id, key, kind, name, path) VALUES "
                    "('00000000-0000-0000-0000-000000000002', 't', 't', 'tenant', 't', 't')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO users (id, tenant_id, subject, email) VALUES "
                    "('00000000-0000-0000-0000-000000000001', 't', 's', 'a@t.example')"
                )
            )
        add_member(owner, "developer", "config")
        with pytest.raises(DBAPIError):  # before 0009: one row per role, whatever the source
            add_member(owner, "developer", "manual")

        cfg = alembic_config(before_0009)
        command.upgrade(cfg, "0009")
        add_member(owner, "developer", "manual")
        add_member(owner, "auditor", "manual")
        assert members(owner) == {("developer", "config"), ("developer", "manual"), ("auditor", "manual")}
        with pytest.raises(DBAPIError):
            add_member(owner, "auditor", "somewhere")
        tables = set(inspect(owner).get_table_names())
        assert "invitations" in tables
        with owner.connect() as conn:
            forced = conn.execute(
                text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = 'invitations'")
            ).one()
        assert tuple(forced) == (True, True)

        # Downgrade: the manual duplicate of a config role goes (the role stays, from config); others stay.
        command.downgrade(cfg, previous(before_0009))
        assert members(owner) == {("developer", "config"), ("auditor", "manual")}
        assert "invitations" not in set(inspect(owner).get_table_names())
        command.upgrade(cfg, "0009")
        command.upgrade(cfg, "0009")  # idempotent at head
        assert members(owner) == {("developer", "config"), ("auditor", "manual")}
    finally:
        owner.dispose()
