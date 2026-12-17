"""Shared fixtures, a pytest plugin (tests/conftest.py loads it): the modules' tests (../modules/<id>/tests,
TEMPA-324) load it too, so they get the same database, app and client.

Database tests need TEMPA_TEST_DATABASE_URL pointing at a throwaway Postgres (CI provides one), as a
superuser. The public schema is recreated for a non-superuser owner role, rebuilt from the migrations as that
role once per session, and every table is emptied after each test. The app and `db` connect as the app role
(TEMPA-172): no owner, so row-level security applies and the schema cannot change, as on dev and prd.
"""

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, make_url, text
from sqlalchemy.orm import Session
from starlette.responses import Response

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import Base, ConfigVersion, Tenant
from tempa_api.db.rls import system_context
from tempa_api.main import create_app
from tempa_api.modules import API_VERSION, Module, loader
from tempa_api.providers import TenantAction
from tempa_api.services import config_store
from tempa_api.services.tree import sync_tree
from tempa_api.telemetry_store.clickhouse.client import RESULT_CACHE
from tempa_api.telemetry_store.postgres import store as postgres_store
from tempa_api.tenancy import pinned_tenant
from tempa_config import load_and_validate
from tests import auth_helpers
from tests.sharding import assign, file_seconds, parse_shard, recorded_durations

API_DIR = Path(__file__).parents[1]
TEST_DATABASE_URL = os.environ.get("TEMPA_TEST_DATABASE_URL")
CONFIG_FIXTURE = Path(__file__).parent / "fixtures" / "config" / "valid"


OWNER_ROLE = "tempa_owner"
"""The role the migrations run as in tests: owns the schema, not a superuser, no BYPASSRLS, like the owner
role on dev and prd."""

APP_ROLE = "tempa_app"
"""The role tempa-api connects as in tests (TEMPA-172): no owner, only the grants `tempa_grant_app_role`
gives (migration 0044), so row-level security applies and the schema cannot be changed, as on dev and prd."""


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """With TEMPA_TEST_SHARD=<i>/<n> (CI), keep only this shard's files (tests/sharding.py)."""
    value = os.environ.get("TEMPA_TEST_SHARD")
    if not value:
        return
    index, shards = parse_shard(value)
    files = [item.nodeid.split("::")[0] for item in items]
    counts: dict[str, tuple[int, int]] = {}
    for item, file in zip(items, files, strict=True):
        db, pure = counts.get(file, (0, 0))
        uses_db = "db" in getattr(item, "fixturenames", ())
        counts[file] = (db + 1, pure) if uses_db else (db, pure + 1)
    placed = assign(file_seconds(counts, recorded_durations()), shards)
    keep = [item for item, file in zip(items, files, strict=True) if placed[file] == index]
    dropped = [item for item, file in zip(items, files, strict=True) if placed[file] != index]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = keep


_durations: dict[str, float] = {}


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """With TEMPA_TEST_DURATIONS=<path>, add up each file's setup, call and teardown time."""
    if os.environ.get("TEMPA_TEST_DURATIONS"):
        file = report.nodeid.split("::")[0]
        _durations[file] = _durations.get(file, 0.0) + report.duration


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """...and write them for the shards (tests/sharding.py)."""
    path = os.environ.get("TEMPA_TEST_DURATIONS")
    if path and _durations:
        times = {name: round(seconds, 2) for name, seconds in sorted(_durations.items())}
        Path(path).write_text(json.dumps(times, indent=1) + "\n")


def alembic_config(url: str) -> Config:
    """Migrations as in the init container: every upgrade also grants the app role (migrations/env.py)."""
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(API_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["app_role"] = APP_ROLE
    return cfg


def role_url(admin_url: str, role: str) -> str:
    return make_url(admin_url).set(username=role, password=role).render_as_string(hide_password=False)


def owner_url(admin_url: str) -> str:
    return role_url(admin_url, OWNER_ROLE)


def _ensure_role(conn: Connection, role: str) -> None:
    exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar()
    if not exists:
        conn.execute(text(f"CREATE ROLE {role} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{role}'"))


def reset_schema(admin: Engine) -> None:
    """A fresh public schema owned by the owner role, and the app role (the test database is throwaway)."""
    database = admin.url.database
    with admin.begin() as conn:
        _ensure_role(conn, OWNER_ROLE)
        _ensure_role(conn, APP_ROLE)
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text(f"CREATE SCHEMA public AUTHORIZATION {OWNER_ROLE}"))
        conn.execute(text(f'GRANT CREATE, CONNECT ON DATABASE "{database}" TO {OWNER_ROLE}'))
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{database}" TO {APP_ROLE}'))


@pytest.fixture(scope="session")
def admin_engine() -> Iterator[Engine]:
    """Superuser connection: test setup, cleanup and simulated tampering only (it bypasses RLS)."""
    if not TEST_DATABASE_URL:
        pytest.skip("TEMPA_TEST_DATABASE_URL is not set")
    engine = create_engine(TEST_DATABASE_URL)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def database_url(admin_engine: Engine) -> Iterator[str]:
    """The owner role's URL, with the schema built from the migrations (as that role, like dev's init
    container), which also grant the app role."""
    reset_schema(admin_engine)
    url = owner_url(admin_engine.url.render_as_string(hide_password=False))
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    with admin_engine.begin() as conn:
        # The cleanup after each test DELETEs (see `db`); without vacuum reusing the space, new rows go at the
        # end of the table as they did after a TRUNCATE, so a test that reads rows without ORDER BY still sees
        # them in insertion order. The dead rows of one run are a few thousand.
        conn.exec_driver_sql(
            ";".join(
                f'ALTER TABLE "{t.name}" SET (autovacuum_enabled = false)'
                for t in Base.metadata.sorted_tables
            )
        )
    yield url


@pytest.fixture(scope="session")
def engine(admin_engine: Engine, database_url: str) -> Engine:
    """The superuser engine (bypasses RLS and the append-only triggers' replica mode)."""
    return admin_engine


@pytest.fixture(scope="session")
def owner_engine(database_url: str) -> Iterator[Engine]:
    """The schema owner, under FORCE ROW LEVEL SECURITY: what the migrations run as."""
    engine = create_engine(database_url)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def app_database_url(admin_engine: Engine, database_url: str) -> str:
    """What tempa-api connects as (TEMPA-172): the app role."""
    return role_url(admin_engine.url.render_as_string(hide_password=False), APP_ROLE)


@pytest.fixture(scope="session")
def app_engine(app_database_url: str) -> Iterator[Engine]:
    """tempa-api's role: rows only, no schema changes, row-level security applies."""
    engine = create_engine(app_database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def db(app_engine: Engine, admin_engine: Engine) -> Iterator[Session]:
    """A session for arranging and inspecting test data across tenants: the system context (TEMPA-051), as the
    app role.

    Requests made through the app get their own sessions bound to the caller's tenant; tests about isolation
    open sessions without the system context (see tests/test_rls.py).
    """
    with Session(app_engine, expire_on_commit=False) as session, system_context(session, "test fixtures"):
        yield session
        session.rollback()  # whatever the test left uncommitted (perhaps a failed transaction)
    with admin_engine.begin() as conn:
        # audit_log is append-only through triggers, and foreign keys are triggers too; replica mode skips
        # them for test cleanup (superuser), so the tables empty in any order.
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        # DELETE, not TRUNCATE: a test leaves a few rows, and TRUNCATE gives every table and index new files
        # (fsynced at commit), several times slower per test. The sequences restart as TRUNCATE ... RESTART
        # IDENTITY would.
        conn.exec_driver_sql(CLEANUP_SQL)


CLEANUP_SQL = ";".join(
    [f'DELETE FROM "{t.name}"' for t in Base.metadata.sorted_tables]
    + [
        "DO $$ DECLARE s record; BEGIN FOR s IN SELECT sequencename FROM pg_sequences "
        "WHERE schemaname = 'public' LOOP EXECUTE 'ALTER SEQUENCE public.' || quote_ident(s.sequencename) "
        "|| ' RESTART'; END LOOP; END $$"
    ]
)
"""Empties every table and restarts every sequence, in one round trip."""


class SeveralTenantsForTests:
    """A multi-tenant lifecycle for the core's own tests across several tenants (tenant isolation, row-level
    security, the audit chain per tenant, a person in two tenants), where no installed module provides one:
    the public core, which runs without the cloud module (TEMPA-325). It lives in the test suite only, never
    in the package: an installation without the cloud module serves one tenant (TEMPA-322)."""

    def refusal(self, settings: Settings, action: TenantAction) -> str | None:
        """As Tempa Cloud's: a single-tenant installation (`TEMPA_MODE=single`) creates no tenant."""
        pinned = pinned_tenant(settings)
        if action != "create" or pinned is None:
            return None
        return (
            f"Not on a single-tenant installation: this one serves tenant {pinned} only, without tenant "
            "creation, signup or partner tenants."
        )

    def signup_open(self, settings: Settings) -> bool:
        return False  # signup is the cloud module's

    def offer_signup(
        self, session: Session, settings: Settings, pending: dict[str, Any], identity: "ProviderIdentity"
    ) -> "Response | None":
        return None


TEST_TENANTS = Module(
    id="test_tenants", version="test", api_version=API_VERSION, tenants=SeveralTenantsForTests()
)


def several_tenants_without_a_module() -> bool:
    """Whether the suite needs TEST_TENANTS: no installed module provides the tenant lifecycle."""
    return not any(module.tenants is not None for module in loader._entry_point_modules())


@pytest.fixture(scope="session", autouse=True)
def several_tenants() -> Iterator[None]:
    """The core's tests run with several tenants, as with the cloud module (see SeveralTenantsForTests)."""
    if not several_tenants_without_a_module():
        yield
        return
    loader.register(TEST_TENANTS)
    loader.install(loader.load_modules())
    yield
    loader.unregister(TEST_TENANTS.id)


@pytest.fixture
def no_installed_modules(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No installed module, not even the cloud module (TEMPA-321, TEMPA-325): an app created now runs
    as Community (nor the test suite's several tenants). Afterwards the installed modules' providers are back
    for the tests that follow."""
    monkeypatch.setattr(loader, "entry_points", lambda group: [])
    monkeypatch.setattr(loader, "_registered", {})
    loader._entry_point_modules.cache_clear()
    yield
    monkeypatch.undo()
    loader._entry_point_modules.cache_clear()
    loader.install(loader.load_modules())


@pytest.fixture(autouse=True)
def fresh_result_cache() -> None:
    """Every test starts with an empty dashboard cache: one test's fake store never answers another's."""
    RESULT_CACHE.clear()
    postgres_store.RESULT_CACHE.clear()


@pytest.fixture
def settings(app_database_url: str) -> Settings:
    return Settings(
        database_url=app_database_url,
        public_url="https://tempa.test",
        tenant_id="devleaps",
        config_repo="Devleaps/tempa-config-example",
        entra_tenant_id=auth_helpers.ENTRA_TENANT,
        entra_audiences=[auth_helpers.AUDIENCE],
    )


@pytest.fixture
def app(settings: Settings, db: Session) -> FastAPI:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
    return app


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # https, like the public URL: the device page's binding cookie (TEMPA-211) and the sign-in cookie are
    # Secure there, and a browser sends them back over https only.
    with TestClient(app, base_url="https://testserver") as c:
        yield c


def publish_config(db: Session, path: Path = CONFIG_FIXTURE, sha: str = "fixture1") -> ConfigVersion:
    """Make a config repo the live version, without going through the webhook."""
    model, issues = load_and_validate(path)
    assert model is not None, issues
    sync_tree(db, model)
    bundle = config_store.save(db, model.tenant.id, config_store.bundle_from_dir(path), "test")
    version = ConfigVersion(
        tenant_id=model.tenant.id,
        git_sha=sha,
        source="github",
        source_ref=sha,
        bundle_id=bundle.id,
        status="live",
        snapshot=model.model_dump(mode="json"),
        validated_at=datetime.now(UTC),
        published_at=datetime.now(UTC),
    )
    db.add(version)
    db.flush()
    tenant = db.get(Tenant, model.tenant.id)
    assert tenant is not None
    tenant.live_config_version_id = version.id
    db.commit()
    return version


@pytest.fixture
def published(db: Session) -> ConfigVersion:
    return publish_config(db)
