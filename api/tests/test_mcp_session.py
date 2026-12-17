"""MCP sessions for the local tempa mcp proxy (TEMPA-020, server side)."""

import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session

from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, User
from tests.auth_helpers import auth, entra_token


@pytest.fixture
def device(client: TestClient, settings: Settings, db: Session, published: ConfigVersion) -> str:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    settings.mcp_credentials = {"company-docs": {"Authorization": SecretStr("Bearer orq-key")}}
    settings.mcp_urls = {"company-docs": "https://mcp.orq.ai/v1/devleaps/company-docs"}  # TEMPA-220
    me = client.get("/v1/me", headers=auth(entra_token("dev@example.com", ["grp-platform"]))).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    d = Device(user_id=user.id)
    db.add(d)
    db.commit()
    return issue_access_token(settings, user_id=user.id, device_id=d.id, tenant_id="devleaps")


def test_session_for_an_endpoint_in_the_profile(client: TestClient, device: str) -> None:
    response = client.post(
        "/v1/mcp/session",
        json={"endpoint": "company-docs", "repo": "github.com/devleaps/shop"},
        headers=auth(device),
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "endpoint": "company-docs",
        "url": "https://mcp.orq.ai/v1/devleaps/company-docs",
        "headers": {"Authorization": "Bearer orq-key"},
        "tools": ["search", "fetch"],
        "expires_in": 3600,
    }


def test_endpoint_outside_the_profile_is_refused(client: TestClient, device: str) -> None:
    response = client.post("/v1/mcp/session", json={"endpoint": "crm"}, headers=auth(device))
    assert response.status_code == 403
    assert "not in your profile" in response.json()["detail"]


def test_missing_credentials(client: TestClient, device: str, settings: Settings) -> None:
    settings.mcp_credentials = {}
    assert (
        client.post("/v1/mcp/session", json={"endpoint": "company-docs"}, headers=auth(device)).status_code
        == 503
    )


def test_needs_a_device(client: TestClient, device: str) -> None:
    entra = entra_token("dev@example.com", ["grp-platform"])
    assert (
        client.post("/v1/mcp/session", json={"endpoint": "company-docs"}, headers=auth(entra)).status_code
        == 400
    )
    assert client.post("/v1/mcp/session", json={"endpoint": "company-docs"}).status_code == 401
