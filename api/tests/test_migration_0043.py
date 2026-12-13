"""Migration 0043 (TEMPA-088): `config_draft_approvals` and `config_drafts.editors` come and go, existing
drafts get their author and last editor, one live approval per draft, revision and approver is enforced, and
the upgrade runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0043"
PREVIOUS = "0042"
TENANT = "zz-test-0043"


def columns(engine: Engine, table: str) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns(table)}


def test_up_down_and_up_again(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert "editors" not in columns(engine, "config_drafts")
        assert "config_draft_approvals" not in inspect(engine).get_table_names()
        with engine.begin() as conn:
            conn.execute(text(f"INSERT INTO tenants (id, name, settings) VALUES ('{TENANT}', 'Z', '{{}}')"))
            draft = conn.execute(
                text(
                    "INSERT INTO config_drafts (id, tenant_id, title, bundle_id, revision, status, valid, "
                    "issues, created_by, updated_by) VALUES (gen_random_uuid(), :t, 'd', 'sha256:x', 1, "
                    "'open', true, '[]', 'ann@example.com', 'bob@example.com') RETURNING id"
                ),
                {"t": TENANT},
            ).scalar()
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            editors = conn.execute(
                text("SELECT editors FROM config_drafts WHERE id = :d"), {"d": draft}
            ).scalar()
            assert sorted(editors or []) == ["ann@example.com", "bob@example.com"]
        approval = (
            "INSERT INTO config_draft_approvals (id, tenant_id, draft_id, revision, approver) VALUES "
            f"(gen_random_uuid(), '{TENANT}', '{draft}', 1, 'cy@example.com')"
        )
        with engine.begin() as conn:
            conn.execute(text(approval))
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(approval))
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM config_draft_approvals")).scalar() == 1
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
