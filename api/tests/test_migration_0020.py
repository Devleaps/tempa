"""Migration 0020 (TEMPA-079) on seeded data: config versions from a `git` source, and the downgrade.

Runs the real migrations as the owner role between the previous revision and head, so it does not use the `db`
fixture (whose open session would block the DDL).
"""

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0020"
LIVE = uuid.uuid4()
SHA = "3f786850e387550fdab836ed7e6dc881de23001b"


@pytest.fixture
def before(database_url: str, engine: Engine) -> Iterator[str]:
    """The schema just before 0020 with a live GitHub version; back at head afterwards."""
    truncate(engine)
    cfg = alembic_config(database_url)
    previous = ScriptDirectory.from_config(cfg).get_revision(REVISION).down_revision
    assert isinstance(previous, str)
    command.downgrade(cfg, previous)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('acme', 'acme', '{}')"))
        conn.execute(
            text(
                "INSERT INTO config_versions (id, tenant_id, source, source_ref, git_sha, status, errors) "
                "VALUES (:id, 'acme', 'github', 'good1', 'good1', 'superseded', '[]')"
            ),
            {"id": uuid.uuid4()},
        )
    yield previous
    truncate(engine)
    command.upgrade(cfg, "head")


def insert_git_version(engine: Engine, vid: uuid.UUID, ref: str, status: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO config_versions (id, tenant_id, source, source_ref, status, errors, snapshot) "
                "VALUES (:id, 'acme', 'git', :ref, :status, '[]', '{\"tenant\": {}}')"
            ),
            {"id": vid, "ref": ref, "status": status},
        )


def test_upgrade_on_seeded_data_and_downgrade(before: str, database_url: str, engine: Engine) -> None:
    with pytest.raises(DBAPIError):  # before 0020: no git source
        insert_git_version(engine, uuid.uuid4(), "x", "invalid")

    cfg = alembic_config(database_url)
    command.upgrade(cfg, REVISION)
    insert_git_version(engine, LIVE, SHA, "live")
    with engine.begin() as conn:
        conn.execute(text("UPDATE tenants SET live_config_version_id = :id WHERE id = 'acme'"), {"id": LIVE})
    with pytest.raises(DBAPIError), engine.begin() as conn:  # still only the known sources
        conn.execute(
            text(
                "INSERT INTO config_versions (id, tenant_id, source, source_ref, status, errors) "
                "VALUES (gen_random_uuid(), 'acme', 'svn', 'x', 'valid', '[]')"
            )
        )

    command.downgrade(cfg, before)
    with engine.connect() as conn:
        rows = {r[0]: r[1] for r in conn.execute(text("SELECT source_ref, source FROM config_versions"))}
        live = conn.execute(text("SELECT live_config_version_id FROM tenants WHERE id = 'acme'")).scalar()
    # The git version stays (an `import` for the previous release), and stays live.
    assert rows == {"good1": "github", SHA: "import"}
    assert live == LIVE

    # Up again, idempotently.
    command.upgrade(cfg, REVISION)
    command.upgrade(cfg, "head")
    insert_git_version(engine, uuid.uuid4(), "4" * 40, "invalid")
