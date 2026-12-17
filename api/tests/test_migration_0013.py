"""Migration 0013 (TEMPA-063): e-mail sign-in requests, up and down.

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
def before_0013(database_url: str, engine: Engine) -> Iterator[str]:
    truncate(engine)
    cfg = alembic_config(database_url)
    previous = ScriptDirectory.from_config(cfg).get_revision("0013").down_revision
    assert isinstance(previous, str)
    command.downgrade(cfg, previous)
    yield previous
    truncate(engine)
    command.upgrade(cfg, "head")


def insert(engine: Engine, token_hash: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO email_logins (id, email_hash, token_hash, code_hash, expires_at) "
                "VALUES (gen_random_uuid(), 'h', :t, 'c', now())"
            ),
            {"t": token_hash},
        )


def test_upgrade_and_downgrade(before_0013: str, database_url: str, engine: Engine) -> None:
    cfg = alembic_config(database_url)
    command.upgrade(cfg, "0013")
    assert "email_logins" in set(inspect(engine).get_table_names())
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = 'email_logins'")
        ).one()
        policies = conn.execute(
            text("SELECT polname FROM pg_policy WHERE polrelid = 'email_logins'::regclass")
        ).scalars()
        assert (row.relrowsecurity, row.relforcerowsecurity, list(policies)) == (True, True, ["system_only"])
    insert(engine, "t1")
    with pytest.raises(IntegrityError, match="email_logins_token_hash_key"):
        insert(engine, "t1")  # a link token is unique
    with engine.connect() as conn:
        assert conn.execute(text("SELECT attempts FROM email_logins")).scalar_one() == 0

    command.upgrade(cfg, "0013")  # nothing to do
    command.downgrade(cfg, before_0013)
    assert "email_logins" not in set(inspect(engine).get_table_names())
