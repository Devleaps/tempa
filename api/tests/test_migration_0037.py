"""Migration 0037 (TEMPA-077): the billing event, notice and invoice tables and the dunning columns come and
go, a billing suspension is allowed and survives a downgrade as an operator's one, and the upgrade runs twice
without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0037"
PREVIOUS = "0036"
TABLES = {"billing_events", "billing_notices", "billing_invoices"}


def tables(engine: Engine) -> set[str]:
    return TABLES & set(inspect(engine).get_table_names())


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert tables(engine) == TABLES
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO tenants (id, name, settings, status, suspended_by) "
                    "VALUES ('zz-test-0037', 'Z', '{}', 'suspended', 'billing')"
                )
            )
            conn.execute(text("INSERT INTO billing_accounts (tenant_id) VALUES ('zz-test-0037')"))
            state = conn.execute(text("SELECT dunning_state FROM billing_accounts")).scalar()
            assert state == "ok"
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text("UPDATE billing_accounts SET dunning_state = 'angry'"))
        command.downgrade(cfg, PREVIOUS)
        assert tables(engine) == set()
        with engine.begin() as conn:
            # Nobody is reactivated by a downgrade: the billing suspension becomes an operator's.
            by = conn.execute(text("SELECT suspended_by FROM tenants WHERE id = 'zz-test-0037'")).scalar()
            assert by == "operator"
        columns = {c["name"] for c in inspect(engine).get_columns("billing_accounts")}
        assert "dunning_state" not in columns
        command.upgrade(cfg, REVISION)
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)  # again over what is there
        assert tables(engine) == TABLES
        with engine.begin() as conn:
            conn.execute(text("UPDATE tenants SET suspended_by = 'billing' WHERE id = 'zz-test-0037'"))
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
