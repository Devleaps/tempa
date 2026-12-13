"""An MCP endpoint's url is set per environment (TEMPA_MCP_URLS)."""

import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy.orm import Session

from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, User
from tempa_api.modules import loader
from tempa_api.profile.signing import verify_profile
from tempa_api.services import tenant_settings
from tests.auth_helpers import auth, entra_token

KEY = json.loads((Path(__file__).parents[2] / "schema/examples/signing-test-key.json").read_text())
PRD = "https://docs.example.org/mcp"
REPO_URL = "https://mcp.orq.ai/v1/devleaps/company-docs"  # what the fixture config repo says


@pytest.mark.parametrize(
    "urls",
    [{"Company Docs": "https://docs.example.org/mcp"}, {"company-docs": "http://docs.example.org/mcp"}],
)
def test_an_invalid_environment_url_stops_the_start(urls: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="TEMPA_MCP_URLS"):
        Settings(mcp_urls=urls)


def test_the_environment_urls_are_tempa_mcp_urls_without_modules(no_installed_modules: None) -> None:
    """The deprecated `TEMPA_SECOND_BRAIN_MCP_URL` is the cloud module's (TEMPA-325, its tests)."""
    loader.install(loader.load_modules())
    assert tenant_settings.environment_mcp_urls(Settings(mcp_urls={"company-docs": PRD})) == {
        "company-docs": PRD
    }
    assert tenant_settings.environment_mcp_urls(Settings()) == {}


@pytest.fixture
def device(client: TestClient, settings: Settings, db: Session, published: ConfigVersion) -> str:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    settings.signing_private_key = KEY["private_seed"]
    settings.signing_key_id = KEY["key_id"]
    settings.mcp_credentials = {"company-docs": {"Authorization": SecretStr("Bearer atlas-key")}}
    me = client.get("/v1/me", headers=auth(entra_token("dev@example.com", ["grp-platform"]))).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    d = Device(user_id=user.id)
    db.add(d)
    db.commit()
    return issue_access_token(settings, user_id=user.id, device_id=d.id, tenant_id="devleaps")


def brain(profile: dict) -> str:  # type: ignore[type-arg]
    return next(m["url"] for m in profile["mcp"] if m["name"] == "company-docs")


def test_config_repo_url_without_the_setting(client: TestClient, device: str) -> None:
    profile = client.get("/v1/profile", params={"harness": "claude-code"}, headers=auth(device)).json()
    assert brain(profile) == REPO_URL


def test_environment_url_in_signed_profile_and_session(
    client: TestClient, device: str, settings: Settings
) -> None:
    settings.mcp_urls = {"company-docs": PRD}
    profile = client.get("/v1/profile", params={"harness": "claude-code"}, headers=auth(device)).json()
    assert brain(profile) == PRD
    assert verify_profile(profile, {KEY["key_id"]: KEY["public_key"]})
    session = client.post("/v1/mcp/session", json={"endpoint": "company-docs"}, headers=auth(device)).json()
    assert session["url"] == PRD
    assert session["headers"] == {"Authorization": "Bearer atlas-key"}


def test_environment_url_in_the_admin_view(client: TestClient, device: str, settings: Settings) -> None:
    settings.mcp_urls = {"company-docs": "https://docs.dev.example.org/mcp"}
    owner = entra_token("owner@example.com", ["grp-platform-owners"])
    body = client.get("/v1/nodes/team-platform/effective", headers=auth(owner)).json()
    assert brain(body["profile"]) == "https://docs.dev.example.org/mcp"
