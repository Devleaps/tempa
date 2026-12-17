"""Migration 0058 (TEMPA-278): `exception_requests` comes and goes, one open request per requester, rule and
node is enforced (closed ones do not count), a status outside the list is refused, and the upgrade runs twice
without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0058"
PREVIOUS = "0049"
TENANT = "zz-test-0058"


def insert(status: str, user: str) -> str:
    return (
        "INSERT INTO exception_requests (id, tenant_id, requester_id, decision_id, decided_at, tool, "
        "verdict, policy_ids, rule_key, node, reason, status) VALUES (gen_random_uuid(), "
        f"'{TENANT}', '{user}', 'd1', now(), 'Bash', 'deny', '[\"universal\"]', 'Bash:universal', "
        f"'team-platform', 'r', '{status}')"
    )


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert "exception_requests" not in inspect(engine).get_table_names()
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            conn.execute(text(f"INSERT INTO tenants (id, name, settings) VALUES ('{TENANT}', 'Z', '{{}}')"))
            user = conn.execute(
                text(
                    "INSERT INTO users (id, tenant_id, subject, email) VALUES "
                    "(gen_random_uuid(), :t, 'zz-sub', 'zz@example.com') RETURNING id"
                ),
                {"t": TENANT},
            ).scalar()
            conn.execute(text(insert("open", str(user))))
            conn.execute(text(insert("declined", str(user))))
            conn.execute(text(insert("withdrawn", str(user))))
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(insert("open", str(user))))
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(insert("approved", str(user))))
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM exception_requests")).scalar() == 3
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
