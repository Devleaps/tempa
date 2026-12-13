"""Migration 0034 (TEMPA-073): the billing tables come and go, keep their rows when the upgrade runs again,
and refuse a second tenant with the same Stripe customer or subscription.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL).
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0034"
PREVIOUS = "0033"
TABLES = {"billing_accounts", "billing_seat_reports"}


def tables(engine: Engine) -> set[str]:
    return TABLES & set(inspect(engine).get_table_names())


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        assert tables(engine) == TABLES
        command.downgrade(cfg, PREVIOUS)
        assert tables(engine) == set()
        command.upgrade(cfg, REVISION)
        assert tables(engine) == TABLES
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('zz-test-0034', 'Z', '{}')"))
            conn.execute(
                text(
                    "INSERT INTO billing_accounts (tenant_id, stripe_customer_id, subscription_id) "
                    "VALUES ('zz-test-0034', 'cus_zz', 'sub_zz')"
                )
            )
        # Re-running the upgrade over the existing tables is harmless and keeps the rows.
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            row = conn.execute(text("SELECT stripe_customer_id, cancel_at_period_end FROM billing_accounts"))
            assert row.one() == ("cus_zz", False)
            conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('zz-test-0034b', 'Z', '{}')"))
        for column, value in (("stripe_customer_id", "cus_zz"), ("subscription_id", "sub_zz")):
            with pytest.raises(IntegrityError), engine.begin() as conn:
                conn.execute(
                    text(f"INSERT INTO billing_accounts (tenant_id, {column}) VALUES ('zz-test-0034b', :v)"),
                    {"v": value},
                )
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
