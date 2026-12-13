"""tempa-api connects as a non-owner app role (TEMPA-172, threat model T-DB-9).

The schema owner runs the migrations; tempa-api connects as `TEMPA_DB_APP_ROLE`, which may read and write rows
but not change the schema. So a SQL injection or a compromised pod cannot switch off row-level security, drop
the audit log's append-only triggers or rewrite the audit log. The whole suite connects as this role
(tests/conftest.py), so every other test proves the grants are enough.
"""

from collections.abc import Iterator

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tempa_api.config import Settings, get_settings
from tempa_api.db.models import Base
from tempa_api.main import create_app
from tests.conftest import APP_ROLE, OWNER_ROLE, alembic_config

APPEND_ONLY = {"audit_log"}
READ_ONLY = {"alembic_version"}


def refused(engine: Engine, sql: str, match: str) -> None:
    with engine.connect() as conn:
        with pytest.raises(DBAPIError, match=match):
            conn.execute(text(sql))
        conn.rollback()


def test_the_app_connects_as_the_app_role(app_engine: Engine) -> None:
    with app_engine.connect() as conn:
        assert conn.scalar(text("SELECT current_user")) == APP_ROLE
        owner = conn.scalar(text("SELECT tableowner FROM pg_tables WHERE tablename = 'tenants'"))
    assert owner == OWNER_ROLE


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE tenants DISABLE ROW LEVEL SECURITY",
        "ALTER TABLE audit_log NO FORCE ROW LEVEL SECURITY",
        "DROP POLICY tenant_isolation ON users",
        "DROP TRIGGER audit_log_no_update_delete ON audit_log",
        "ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_update_delete",
        "DROP TABLE audit_log",
    ],
)
def test_the_app_role_cannot_change_the_schema(app_engine: Engine, sql: str) -> None:
    refused(app_engine, sql, "must be owner")


def test_the_app_role_cannot_create_tables(app_engine: Engine) -> None:
    refused(app_engine, "CREATE TABLE sneaky (id int)", "permission denied")


@pytest.mark.parametrize(
    "sql",
    ["UPDATE audit_log SET actor = 'mallory'", "DELETE FROM audit_log", "TRUNCATE audit_log"],
)
def test_the_app_role_cannot_change_the_audit_log(app_engine: Engine, sql: str) -> None:
    refused(app_engine, sql, "permission denied")


def test_the_grants_are_exactly_what_tempa_api_needs(app_engine: Engine) -> None:
    tables = {t.name for t in Base.metadata.sorted_tables} | READ_ONLY
    with app_engine.connect() as conn:
        for table in sorted(tables):
            granted = {
                p
                for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                if conn.scalar(text("SELECT has_table_privilege(current_user, :t, :p)"), {"t": table, "p": p})
            }
            if table in APPEND_ONLY:
                assert granted == {"SELECT", "INSERT"}, table
            elif table in READ_ONLY:
                assert granted == {"SELECT"}, table
            else:
                assert granted == {"SELECT", "INSERT", "UPDATE", "DELETE"}, table
        # The audit purge is the purge job's, which runs as the owner (TEMPA-227).
        for fn in ("purge_tenant_audit_log(text)", "purge_deleted_tenants(interval)"):
            can = conn.scalar(text("SELECT has_function_privilege(current_user, :f, 'EXECUTE')"), {"f": fn})
            assert can is False, fn


def test_every_table_is_granted(app_engine: Engine) -> None:
    """A table a new migration adds gets its grants from the next `alembic upgrade` (migrations/env.py)."""
    with app_engine.connect() as conn:
        missing = conn.scalars(
            text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                "AND NOT has_table_privilege(current_user, format('%I.%I', schemaname, tablename), 'SELECT')"
            )
        ).all()
    assert missing == []


@pytest.fixture
def other_role(engine: Engine) -> Iterator[str]:
    role = "zz_test_app_role_other"
    with engine.begin() as conn:
        conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        conn.execute(text(f"CREATE ROLE {role} NOLOGIN"))
    yield role
    with engine.begin() as conn:
        conn.execute(text(f"DROP OWNED BY {role}"))
        conn.execute(text(f"DROP ROLE {role}"))


def test_granting_is_idempotent(owner_engine: Engine, other_role: str) -> None:
    for _ in range(2):
        with owner_engine.begin() as conn:
            conn.execute(text("SELECT tempa_grant_app_role(:r)"), {"r": other_role})
    with owner_engine.connect() as conn:
        can = "SELECT has_table_privilege(:r, 'audit_log', :p)"
        assert conn.scalar(text(can), {"r": other_role, "p": "INSERT"}) is True
        assert conn.scalar(text(can), {"r": other_role, "p": "UPDATE"}) is False


@pytest.mark.parametrize(
    ("make", "match"),
    [
        (None, "does not exist"),
        ("CREATE ROLE {r} NOLOGIN BYPASSRLS", "BYPASSRLS"),
        ("CREATE ROLE {r} NOLOGIN IN ROLE " + OWNER_ROLE, "schema owner"),
    ],
)
def test_a_role_that_would_bypass_rls_is_refused(
    owner_engine: Engine, engine: Engine, make: str | None, match: str
) -> None:
    role = "zz_test_app_role_bad"
    with engine.begin() as conn:
        conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        if make:
            conn.execute(text(make.format(r=role)))
    try:
        with owner_engine.connect() as conn, pytest.raises(DBAPIError, match=match):
            conn.execute(text("SELECT tempa_grant_app_role(:r)"), {"r": role})
        refused(owner_engine, f"SELECT tempa_grant_app_role('{OWNER_ROLE}')", "schema owner")
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP ROLE IF EXISTS {role}"))


def test_the_migration_goes_down_and_up_and_the_grants_come_back(
    database_url: str, app_engine: Engine
) -> None:
    cfg = alembic_config(database_url)
    command.downgrade(cfg, "0043")  # 0044's parent: the function is gone, the grants stay
    with app_engine.connect() as conn:
        assert conn.scalar(text("SELECT to_regprocedure('tempa_grant_app_role(name)')")) is None
    command.upgrade(cfg, "head")
    test_the_grants_are_exactly_what_tempa_api_needs(app_engine)


def test_readyz_says_whether_tempa_api_connects_as_the_schema_owner(
    settings: Settings, database_url: str, db: Session
) -> None:
    for url, role in [(settings.database_url, "app"), (database_url, "owner")]:
        app = create_app()
        chosen = settings.model_copy(update={"database_url": url, "readyz_details": True})
        app.dependency_overrides[get_settings] = lambda chosen=chosen: chosen
        with TestClient(app) as client:
            body = client.get("/readyz").json()
        assert body["db_role"] == role, url
        assert body["rls"] == "enforced"
