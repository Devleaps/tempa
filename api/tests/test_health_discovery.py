import logging

from fastapi.testclient import TestClient

from tempa_api.config import PublicKey, Settings, get_settings
from tempa_api.main import create_app
from tests.auth_helpers import PROD_KEK


def app_client(settings: Settings) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app)


def test_healthz() -> None:
    assert app_client(Settings()).get("/healthz").json() == {"status": "ok"}


def test_request_urls_are_not_logged() -> None:
    # GitHub's tarball redirect URL carries a download token.
    create_app()
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING


def test_readyz_with_database_says_nothing_about_the_roles(client: TestClient) -> None:
    """Public (TEMPA-232): no rls or db_role for anyone who asks."""
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "components": {"database": "ok"}}


def test_readyz_details_for_the_local_stack(client: TestClient, settings: Settings) -> None:
    settings.readyz_details = True
    # The tests connect as the app role (TEMPA-172): no owner, no BYPASSRLS, like dev and prd (TEMPA-051).
    assert client.get("/readyz").json() == {
        "status": "ready",
        "rls": "enforced",
        "db_role": "app",
        "components": {"database": "ok"},
    }


def test_readyz_without_database() -> None:
    settings = Settings(database_url="postgresql+psycopg://nobody@127.0.0.1:1/none")
    response = app_client(settings).get("/readyz")
    assert response.status_code == 503


def test_discovery_document() -> None:
    settings = Settings(
        public_url="https://tempa.devleaps.nl/",
        secrets_kek=PROD_KEK,
        otel_endpoint="https://otel.example.com",
        signing_public_keys=[PublicKey(key_id="k1", public_key="abc")],
    )
    doc = app_client(settings).get("/.well-known/tempa.json").json()
    assert doc["api_version"] == "v1"
    assert doc["api_url"] == "https://tempa.devleaps.nl/v1"
    assert doc["mcp_url"] == "https://tempa.devleaps.nl/mcp"
    assert doc["otel_endpoint"] == "https://otel.example.com"
    assert doc["device_authorization_endpoint"] == "https://tempa.devleaps.nl/v1/device/code"
    assert doc["signing_keys"] == [{"key_id": "k1", "alg": "Ed25519", "public_key": "abc"}]


def test_discovery_reports_the_released_version() -> None:
    doc = app_client(Settings(version="v0.4.9")).get("/.well-known/tempa.json").json()
    assert doc["server_version"] == "v0.4.9"
