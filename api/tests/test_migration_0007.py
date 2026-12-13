"""Migration 0007 (TEMPA-060) on seeded data: an account per person and an identity per legacy subject.

Runs the real migrations as the owner role between the previous revision and head, so it does not use the
`db` fixture (whose open session would block the DDL).
"""

from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text
from sqlalchemy.orm import Session

from tempa_api.auth.entra import EntraClaims, entra_identity
from tempa_api.db.rls import system_context
from tempa_api.services.accounts import sign_in
from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

HOME_DIRECTORY = "Home-Dir"
ACME_DIRECTORY = "acme-dir"


def previous(database_url: str) -> str:
    """The revision 0007 builds on."""
    revision = ScriptDirectory.from_config(alembic_config(database_url)).get_revision("0007")
    assert revision is not None and isinstance(revision.down_revision, str)
    return revision.down_revision


@pytest.fixture
def before_0007(database_url: str, engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The schema just before 0007 (empty), back at head afterwards. The installation's own Entra directory
    belongs to the home tenant, as on dev and prd."""
    monkeypatch.setenv("TEMPA_TENANT_ID", "devleaps")
    monkeypatch.setenv("TEMPA_ENTRA_TENANT_ID", HOME_DIRECTORY)
    truncate(engine)
    cfg = alembic_config(database_url)
    command.downgrade(cfg, previous(database_url))
    yield database_url
    truncate(engine)
    command.upgrade(cfg, "head")


USERS = [
    # tenant, subject, email
    ("devleaps", "oid-ann", "ann@example.com"),
    ("devleaps", "demo:anna", "anna@demo.tempa.invalid"),
    ("devleaps", "devtools:dev@example.com", "dev@example.com"),
    ("acme", "oid-bob", "bob@acme.example"),
    ("acme-eu", "oid-bob", "bob@acme.example"),  # the same directory in a second tenant: the same person
    ("lost", "oid-cas", "cas@lost.example"),  # no Entra directory known: an account without an identity
    ("twice", "oid-dan", "dan@twice.example"),  # two directories: which one is unknown
]
TENANT_SETTINGS = {
    "devleaps": "{}",
    "acme": f'{{"entra_tenant_ids": ["{ACME_DIRECTORY}"]}}',
    "acme-eu": f'{{"entra_tenant_ids": ["{ACME_DIRECTORY}"]}}',
    "lost": "{}",
    "twice": '{"entra_tenant_ids": ["d1", "d2"]}',
}


def seed(owner: Engine) -> None:
    with owner.begin() as conn, system_context(conn, "test seed"):
        for tenant, settings in TENANT_SETTINGS.items():
            conn.execute(
                text("INSERT INTO tenants (id, name, settings) VALUES (:t, :n, CAST(:s AS jsonb))"),
                {"t": tenant, "n": tenant, "s": settings},
            )
        for tenant, subject, email in USERS:
            conn.execute(
                text(
                    "INSERT INTO users (id, tenant_id, subject, email, name) "
                    "VALUES (gen_random_uuid(), :t, :s, :e, :n)"
                ),
                {"t": tenant, "s": subject, "e": email, "n": email.split("@")[0]},
            )


def rows(admin: Engine, sql: str) -> list[Any]:
    with admin.connect() as conn:
        return list(conn.execute(text(sql)))


def test_upgrade_backfills_accounts_and_identities(
    before_0007: str, owner_engine: Engine, engine: Engine
) -> None:
    seed(owner_engine)
    cfg = alembic_config(before_0007)
    command.upgrade(cfg, "head")

    users = rows(
        engine,
        "SELECT u.tenant_id, u.subject, u.account_id, a.email AS account_email, i.provider, "
        "i.subject AS identity, "
        "i.email_verified FROM users u JOIN accounts a ON a.id = u.account_id "
        "LEFT JOIN identities i ON i.account_id = a.id ORDER BY u.tenant_id, u.subject",
    )
    found = {
        (u.tenant_id, u.subject): (u.provider, u.identity, u.email_verified, u.account_email) for u in users
    }
    assert found == {
        ("devleaps", "oid-ann"): ("entra", "home-dir/oid-ann", False, "ann@example.com"),
        ("devleaps", "demo:anna"): ("demo", "anna", False, "anna@demo.tempa.invalid"),
        ("devleaps", "devtools:dev@example.com"): ("devtools", "dev@example.com", False, "dev@example.com"),
        ("acme", "oid-bob"): ("entra", "acme-dir/oid-bob", False, "bob@acme.example"),
        ("acme-eu", "oid-bob"): ("entra", "acme-dir/oid-bob", False, "bob@acme.example"),
        ("lost", "oid-cas"): (None, None, None, "cas@lost.example"),
        ("twice", "oid-dan"): (None, None, None, "dan@twice.example"),
    }
    by_user = {(u.tenant_id, u.subject): u.account_id for u in users}
    assert by_user[("acme", "oid-bob")] == by_user[("acme-eu", "oid-bob")]  # one person, one account
    assert len(set(by_user.values())) == len(USERS) - 1
    assert rows(engine, "SELECT count(*) FROM users WHERE account_id IS NULL")[0][0] == 0
    assert rows(engine, "SELECT count(*) FROM accounts")[0][0] == len(USERS) - 1
    assert rows(engine, "SELECT count(*) FROM identities")[0][0] == 4

    # After the backfill the Entra sign-in finds the same users and accounts.
    for tenant, directory, oid in [
        ("devleaps", HOME_DIRECTORY, "oid-ann"),
        ("acme-eu", ACME_DIRECTORY, "oid-bob"),
        ("lost", "lost-dir", "oid-cas"),  # attaches the identity to the backfilled account
    ]:
        claims = EntraClaims(oid, directory, "x@example.com", None, frozenset())
        with Session(owner_engine) as session:
            result = sign_in(session, entra_identity(claims), tenant)
            session.commit()
            assert (result.account.id, result.user.subject) == (by_user[(tenant, oid)], oid)
    assert rows(engine, "SELECT count(*) FROM users")[0][0] == len(USERS)
    assert rows(engine, "SELECT count(*) FROM identities")[0][0] == 5

    command.downgrade(cfg, previous(before_0007))
    tables = set(inspect(engine).get_table_names())
    assert {"accounts", "identities"}.isdisjoint(tables)
    assert "account_id" not in {c["name"] for c in inspect(engine).get_columns("users")}
    assert rows(engine, "SELECT count(*) FROM users")[0][0] == len(USERS)

    command.upgrade(cfg, "head")  # again, from the same users: the same shape
    assert rows(engine, "SELECT count(*) FROM accounts")[0][0] == len(USERS) - 1
    assert rows(engine, "SELECT count(*) FROM identities")[0][0] == 4


def test_upgrade_without_users_creates_empty_tables(before_0007: str, engine: Engine) -> None:
    command.upgrade(alembic_config(before_0007), "head")
    assert rows(engine, "SELECT count(*) FROM accounts")[0][0] == 0
    assert rows(engine, "SELECT count(*) FROM identities")[0][0] == 0
