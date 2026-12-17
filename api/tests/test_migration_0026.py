"""Migration 0026 (TEMPA-118): library subscriptions and the drafts' description, on a database with data.

Runs the real migrations as the owner role, so it does not use the `db` fixture (whose open session would
block the DDL); the data is seeded and checked through the superuser engine.
"""

from alembic import command
from sqlalchemy import Engine, inspect, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0026"
PREVIOUS = "0024"


def security(engine: Engine) -> tuple[bool, bool, list[str]] | None:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT c.relrowsecurity, c.relforcerowsecurity, "
                "array(SELECT polname::text FROM pg_policy WHERE polrelid = c.oid) AS policies "
                "FROM pg_class c WHERE c.relname = 'library_subscriptions'"
            )
        ).first()
    return (row[0], row[1], list(row[2])) if row else None


def seed(engine: Engine) -> None:
    """A tenant with a draft, as before 0026."""
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO tenants (id, name, settings) VALUES ('acme', 'Acme', '{}')"))
        conn.execute(
            text(
                "INSERT INTO config_drafts (id, tenant_id, title, bundle_id, revision, status, valid, "
                "issues) "
                "VALUES ('6b0f1f43-6c43-4c1e-9d55-0d3c4b1c2a01', 'acme', 'Tidy up', 'sha256:x', 3, 'open', "
                "true, '[]')"
            )
        )


def test_up_down_and_up_again_with_data(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert "library_subscriptions" not in inspect(engine).get_table_names()
        assert "description" not in {c["name"] for c in inspect(engine).get_columns("config_drafts")}
        seed(engine)
        command.upgrade(cfg, REVISION)
        assert security(engine) == (True, True, ["tenant_isolation"])
        with engine.connect() as conn:
            draft = conn.execute(text("SELECT title, revision, description FROM config_drafts")).one()
            assert tuple(draft) == ("Tidy up", 3, None)
            conn.execute(
                text(
                    "INSERT INTO library_subscriptions (id, tenant_id, node_id, pack_id, version, status, "
                    "draft_id, created_by) VALUES ('0b9d6f0e-1f43-4c1e-9d55-0d3c4b1c2a02', 'acme', 'acme', "
                    "'web-basics', '1.0.0', 'pending', '6b0f1f43-6c43-4c1e-9d55-0d3c4b1c2a01', 'x')"
                )
            )
            proposals = conn.execute(text("SELECT proposals FROM library_subscriptions")).scalar()
            assert proposals is True
            conn.rollback()
        # Down again keeps the drafts (without their description) and drops the subscriptions.
        command.downgrade(cfg, PREVIOUS)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM config_drafts")).scalar() == 1
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
