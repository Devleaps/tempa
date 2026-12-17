"""Migration 0036 (TEMPA-105): the signups table and the per-account allowance come and go, keep what was
there, and the upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0036"
PREVIOUS = "0034"
ACCOUNT = "00000000-0000-0000-0000-00000000a105"


def shape(engine: Engine) -> tuple[bool, bool]:
    inspector = inspect(engine)
    has_table = "signups" in inspector.get_table_names()
    has_column = "signup_limit" in {c["name"] for c in inspector.get_columns("accounts")}
    return has_table, has_column


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert shape(engine) == (True, True)
        command.downgrade(cfg, PREVIOUS)
        assert shape(engine) == (False, False)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('zz-test-0036', 'Z', '{}')"))
            conn.execute(
                text("INSERT INTO accounts (id, email) VALUES (:id, 'lea@example.com')"), {"id": ACCOUNT}
            )
        command.upgrade(cfg, REVISION)
        assert shape(engine) == (True, True)
        with engine.begin() as conn:
            # An existing account has the installation's default allowance (NULL) until an operator sets one.
            limit = conn.execute(text("SELECT signup_limit FROM accounts WHERE id = :id"), {"id": ACCOUNT})
            assert limit.scalar() is None
            conn.execute(text("UPDATE accounts SET signup_limit = 2 WHERE id = :id"), {"id": ACCOUNT})
            conn.execute(
                text(
                    "INSERT INTO signups (id, account_id, tenant_id) "
                    "VALUES (gen_random_uuid(), :a, 'zz-test-0036')"
                ),
                {"a": ACCOUNT},
            )
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text("UPDATE accounts SET signup_limit = -1 WHERE id = :id"), {"id": ACCOUNT})
        # Re-running the upgrade over the existing table and column is harmless and keeps the rows.
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM signups")).scalar() == 1
            limit = conn.execute(text("SELECT signup_limit FROM accounts WHERE id = :id"), {"id": ACCOUNT})
            assert limit.scalar() == 2
            # A signup goes with its tenant.
            conn.execute(text("DELETE FROM tenants WHERE id = 'zz-test-0036'"))
            assert conn.execute(text("SELECT count(*) FROM signups")).scalar() == 0
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
