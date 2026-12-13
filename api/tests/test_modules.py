"""The module system (TEMPA-318, docs/modules.md): the sample module in tests/sample_module registers every
kind of addition; broken modules stop the start, modules for another interface are left out with one log
line."""

import logging
import os
from collections.abc import Iterator
from importlib.metadata import EntryPoint

import pytest
from alembic import command
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import Engine, text

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import ConfigVersion
from tempa_api.environment import settings_out_of_environment
from tempa_api.main import create_app
from tempa_api.mcp_server import McpTools
from tempa_api.modules import API_VERSION, ENTRY_POINT_GROUP, Module, ModuleError, loader
from tempa_api.modules.loader import discover, load_modules, registered
from tests import auth_helpers
from tests.auth_helpers import auth
from tests.conftest import alembic_config
from tests.sample_module import LOOP_STARTS, MENU, SAMPLE, SampleSettings
from tests.test_mcp_server import OWNER, call, rpc


@pytest.fixture(autouse=True)
def only_these_modules(no_installed_modules: None) -> Iterator[None]:
    """Only the modules a test registers or hands as entry points: not even the cloud provider (TEMPA-321)."""
    LOOP_STARTS.clear()
    yield


def entry_point(name: str, value: str) -> EntryPoint:
    return EntryPoint(name=name, value=value, group=ENTRY_POINT_GROUP)


def module(module_id: str, **fields: object) -> Module:
    return Module(**{"id": module_id, "version": "1.0.0", "api_version": API_VERSION, **fields})  # type: ignore[arg-type]


def test_no_modules_means_none_load() -> None:
    active = load_modules()
    assert active.modules == () and active.menu() == () and active.settings_classes() == ()


def test_a_module_is_found_through_its_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        loader, "entry_points", lambda group: [entry_point("sample", "tests.sample_module:SAMPLE")]
    )
    assert discover() == (SAMPLE,)


def test_an_entry_point_may_name_a_function_that_returns_the_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        loader, "entry_points", lambda group: [entry_point("sample", "tests.test_modules:sample")]
    )
    assert discover() == (SAMPLE,)


def sample() -> Module:
    return SAMPLE


def test_modules_load_in_the_order_of_their_ids() -> None:
    with registered(module("zeta"), module("alpha"), module("mid")):
        assert [m.id for m in load_modules().modules] == ["alpha", "mid", "zeta"]


def test_the_module_settings_and_menu_load(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEMPA_SAMPLE_GREETING", "hi")
    with registered(SAMPLE):
        active = load_modules()
    settings = active.settings_of("sample")
    assert isinstance(settings, SampleSettings) and settings.greeting == "hi"
    assert active.settings_classes() == (SampleSettings,)
    assert active.menu() == (MENU,)


def test_module_settings_leave_the_environment_while_the_app_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEMPA_SAMPLE_GREETING", "hi")
    with settings_out_of_environment((SampleSettings,)):
        assert "TEMPA_SAMPLE_GREETING" not in os.environ
    assert os.environ["TEMPA_SAMPLE_GREETING"] == "hi"


@pytest.mark.parametrize("api_version", ["2.0", "0.9", f"{API_VERSION.split('.')[0]}.99"])
def test_a_module_for_another_interface_is_left_out_with_one_log_line(
    api_version: str, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        caplog.at_level(logging.INFO, logger="tempa.modules"),
        registered(module("old", api_version=api_version)),
    ):
        assert load_modules().modules == ()
    errors = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(errors) == 1
    assert errors[0].getMessage() == (
        f"module old 1.0.0 is not loaded: built for module interface {api_version}, this tempa-api has "
        f"{API_VERSION}"
    )


class BadPrefix(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SAMPLE_")
    greeting: str = "hello"


class CoreClash(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TEMPA_")
    database_url: str = "postgresql://example.com/x"


class Required(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TEMPA_REQUIRED_")
    secret: int


@pytest.mark.parametrize(
    ("broken", "message"),
    [
        (module("Not-An-Id"), "must be lowercase"),
        (module("vague", api_version="one"), "is not major.minor"),
        (module("prefix", settings=BadPrefix), "must start with TEMPA_"),
        (module("clash", settings=CoreClash), "tempa_database_url are taken already"),
        (module("required", settings=Required), "settings are not valid: secret: Field required"),
    ],
)
def test_a_broken_module_stops_the_start(broken: Module, message: str) -> None:
    with registered(broken), pytest.raises(ModuleError, match=message):
        create_app()


def test_a_module_settings_error_never_shows_the_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEMPA_REQUIRED_SECRET", "s3cret-not-a-number")
    with registered(module("required", settings=Required)), pytest.raises(ModuleError) as error:
        load_modules()
    assert "s3cret" not in str(error.value)


def test_an_entry_point_that_does_not_load_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loader, "entry_points", lambda group: [entry_point("gone", "tests.no_such_module:X")])
    with pytest.raises(ModuleError, match="module entry point gone .* does not load"):
        create_app()


def test_an_entry_point_that_is_no_module_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        loader, "entry_points", lambda group: [entry_point("odd", "tests.sample_module:MENU")]
    )
    with pytest.raises(ModuleError, match="is not a tempa_api Module"):
        create_app()


def test_two_modules_with_one_id_stop_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        loader, "entry_points", lambda group: [entry_point("sample", "tests.sample_module:SAMPLE")]
    )
    with registered(module("sample")), pytest.raises(ModuleError, match="two modules have the id sample"):
        create_app()


def test_a_module_cannot_take_a_core_tool_name() -> None:
    def tools(kit: McpTools) -> None:
        @kit.server.tool(name="list_nodes")
        async def mine() -> str:
            return "mine"

    with registered(module("greedy", mcp_tools=tools)), pytest.raises(ModuleError, match="list_nodes exists"):
        create_app()


def test_a_module_route_never_replaces_a_core_route() -> None:
    router = APIRouter()

    @router.get("/.well-known/tempa.json")
    def fake() -> dict[str, str]:
        return {"fake": "yes"}

    with registered(module("shadow", routers=(router,))):
        app = create_app()
    # Without the lifespan: the discovery route needs no database.
    assert "issuer" in TestClient(app).get("/.well-known/tempa.json").json()


@pytest.fixture
def app(settings: Settings, db: object) -> FastAPI:
    """The app with the sample module, as an installed module would run."""
    with registered(SAMPLE):
        app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
    return app


def test_a_module_route_runs_as_the_caller_with_its_settings(
    client: TestClient, published: ConfigVersion
) -> None:
    assert client.get("/v1/sample/greeting").status_code == 401
    response = client.get("/v1/sample/greeting", headers=auth(OWNER))
    assert response.status_code == 200
    assert response.json() == {"greeting": "hello", "email": "owner@example.com", "loop_starts": 1}


def test_a_module_loop_starts_with_the_app(client: TestClient) -> None:
    client.get("/healthz")
    assert LOOP_STARTS == ["hello"]


def test_a_module_mcp_tool_calls_its_route_as_the_caller(
    client: TestClient, published: ConfigVersion
) -> None:
    tools = {t["name"]: t for t in rpc(client, OWNER, "tools/list")["result"]["tools"]}
    assert tools["get_sample_greeting"]["annotations"]["readOnlyHint"] is True
    ok, result = call(client, OWNER, "get_sample_greeting")
    assert ok and result["greeting"] == "hello" and result["email"] == "owner@example.com"


def test_without_the_module_its_route_and_tool_are_absent(
    published: ConfigVersion, settings: Settings
) -> None:
    plain = create_app()
    plain.dependency_overrides[get_settings] = lambda: settings
    plain.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
    with TestClient(plain, base_url="https://testserver") as client:
        assert client.get("/v1/sample/greeting", headers=auth(OWNER)).status_code == 404
        tools = {t["name"] for t in rpc(client, OWNER, "tools/list")["result"]["tools"]}
    assert "get_sample_greeting" not in tools


def version_rows(engine: Engine, table: str) -> list[str]:
    with engine.connect() as conn:
        return list(conn.scalars(text(f"SELECT version_num FROM {table}")))


def test_module_migrations_run_in_their_own_version_table(
    admin_engine: Engine, app_engine: Engine, database_url: str
) -> None:
    core = version_rows(admin_engine, "alembic_version")
    try:
        with registered(SAMPLE):
            command.upgrade(alembic_config(database_url), "head")
            command.upgrade(alembic_config(database_url), "heads")  # again: nothing to do
        assert version_rows(admin_engine, "alembic_version_sample") == ["sample_0001"]
        assert version_rows(admin_engine, "alembic_version") == core
        # The app role reaches the module's table: every upgrade grants it after the modules' revisions.
        with app_engine.begin() as conn:
            conn.execute(text("INSERT INTO zz_sample_module_notes (body) VALUES ('note')"))
        # Without the module the core's upgrade still works: its version table names no module revision.
        command.upgrade(alembic_config(database_url), "head")
        assert version_rows(admin_engine, "alembic_version") == core
    finally:
        with admin_engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS zz_sample_module_notes"))
            conn.execute(text("DROP TABLE IF EXISTS alembic_version_sample"))


def test_an_upgrade_to_a_core_revision_runs_no_module_revision(
    admin_engine: Engine, database_url: str
) -> None:
    core = version_rows(admin_engine, "alembic_version")
    with registered(SAMPLE):
        command.upgrade(alembic_config(database_url), core[0])
    with admin_engine.connect() as conn:
        assert conn.scalar(text("SELECT to_regclass('alembic_version_sample')")) is None
