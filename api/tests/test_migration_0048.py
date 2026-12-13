"""Migration 0048 (TEMPA-216): `users.pending_since`, backfilled for people whose domain join is still pending
or was denied and who hold no role; everyone else stays admitted. Runs twice without harm.

Runs the real migrations as the owner role, so it does not use the `db` fixture.
"""

from alembic import command
from sqlalchemy import Engine, inspect, text

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0048"
PREVIOUS = "0051"
TENANT = "zz-test-0048"


def test_backfill_marks_only_people_waiting_without_a_role(database_url: str, engine: Engine) -> None:
    truncate(engine)
    cfg = alembic_config(database_url)
    try:
        command.downgrade(cfg, PREVIOUS)
        assert "pending_since" not in {c["name"] for c in inspect(engine).get_columns("users")}
        people: dict[str, object] = {}
        with engine.begin() as conn:
            conn.execute(text(f"INSERT INTO tenants (id, name, settings) VALUES ('{TENANT}', 'Z', '{{}}')"))
            node = conn.execute(
                text(
                    "INSERT INTO nodes (id, tenant_id, key, kind, name, path) VALUES (gen_random_uuid(), :t, "
                    "'zz', 'tenant', 'Z', CAST('zz' AS ltree)) RETURNING id"
                ),
                {"t": TENANT},
            ).scalar()
            for name, request, role in (
                ("waiting", "pending", False),
                ("declined", "denied", False),
                ("approved", "approved", True),
                ("pending-with-role", "pending", True),
                ("member", None, False),
            ):
                user = conn.execute(
                    text(
                        "INSERT INTO users (id, tenant_id, subject, email) "
                        "VALUES (gen_random_uuid(), :t, :s, "
                        ":e) RETURNING id"
                    ),
                    {"t": TENANT, "s": name, "e": f"{name}@example.com"},
                ).scalar()
                people[name] = user
                if request is not None:
                    conn.execute(
                        text(
                            "INSERT INTO join_requests (id, tenant_id, user_id, email, node_id, status) "
                            "VALUES "
                            "(gen_random_uuid(), :t, :u, :e, :n, :s)"
                        ),
                        {"t": TENANT, "u": user, "e": f"{name}@example.com", "n": node, "s": request},
                    )
                if role:
                    conn.execute(
                        text(
                            "INSERT INTO members (user_id, node_id, role, source) "
                            "VALUES (:u, :n, 'developer', "
                            "'manual')"
                        ),
                        {"u": user, "n": node},
                    )
        command.upgrade(cfg, REVISION)
        command.stamp(cfg, PREVIOUS)
        command.upgrade(cfg, REVISION)  # again: nothing changes
        with engine.begin() as conn:
            pending = {
                row.email.split("@")[0]
                for row in conn.execute(
                    text("SELECT email FROM users WHERE tenant_id = :t AND pending_since IS NOT NULL"),
                    {"t": TENANT},
                )
            }
        assert pending == {"waiting", "declined"}
    finally:
        command.upgrade(cfg, "head")
        truncate(engine)
