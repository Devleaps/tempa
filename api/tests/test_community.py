"""Community (TEMPA-321): tempa-api without any module, not even the cloud module. The core asks its
interfaces and gets Community's defaults: no plans or limits, one tenant, no billing. With the cloud module
installed (every other test file; its own tests are modules/cloud/tests) the same calls answer as before."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tempa_api import main, providers
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import ConfigVersion
from tempa_api.main import create_app
from tests import auth_helpers
from tests.auth_helpers import auth, entra_token

OWNER = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
OPERATOR = auth(entra_token("ops@example.com", []))


def with_operators(settings: Settings) -> Settings:
    return settings.model_copy(update={"operators": ["ops@example.com"]})


STRIPE_AND_SIGNUP = {
    "TEMPA_STRIPE_SECRET_KEY": "sk_test_fake",
    "TEMPA_STRIPE_WEBHOOK_SECRET": "whsec_fake",
    "TEMPA_SIGNUP_ENABLED": "true",
}
"""The cloud module's settings (TEMPA-325): in the environment of an installation without it, nothing reads
them."""


@pytest.fixture
def community(
    settings: Settings, db: Session, no_installed_modules: None, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    """The app without modules, on an installation whose environment would have Stripe, signup and
    operators."""
    for name, value in STRIPE_AND_SIGNUP.items():
        monkeypatch.setenv(name, value)
    app = create_app()
    configured = with_operators(settings)
    app.dependency_overrides[get_settings] = lambda: configured
    app.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
    return app


@pytest.fixture
def community_client(
    community: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    # The lifespan reads the settings itself.
    monkeypatch.setattr(main, "get_settings", lambda: with_operators(settings))
    with TestClient(community, base_url="https://testserver") as client:
        yield client


def test_without_modules_the_community_defaults_apply(community: FastAPI) -> None:
    assert community.state.modules.modules == ()
    assert providers.active() == providers.COMMUNITY


def test_no_billing_loop_starts(community_client: TestClient, community: FastAPI) -> None:
    community_client.get("/healthz")
    assert community.state.background_loops == []


def test_no_plan_and_no_retention_cap(community_client: TestClient, published: ConfigVersion) -> None:
    body = community_client.get("/v1/tenant/settings", headers=OWNER).json()
    assert body["plan"] is None
    assert body["retention"]["plan"] is None and body["retention"]["plan_days"] is None


def test_a_long_retention_is_not_refused_by_a_plan(
    community_client: TestClient, published: ConfigVersion
) -> None:
    response = community_client.patch(
        "/v1/tenant/settings",
        json={"telemetry_retention": {"events_days": 3000, "aggregates_days": 3000}},
        headers=OWNER,
    )
    assert response.status_code == 200, response.text


def test_the_decision_trail_needs_no_plan(community_client: TestClient, published: ConfigVersion) -> None:
    assert community_client.get("/v1/decision-trails", headers=OWNER).status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/v1/operator/tenants/acme/suspend"),
        ("POST", "/v1/operator/tenants/acme/reactivate"),
        ("DELETE", "/v1/operator/tenants/acme"),
    ],
)
def test_one_tenant_suspension_and_deletion_are_refused(
    community_client: TestClient, published: ConfigVersion, method: str, path: str
) -> None:
    response = community_client.request(method, path, json={}, headers=OPERATOR)
    assert response.status_code == 404
    assert response.json()["detail"] == providers.ONE_TENANT


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/v1/operator/tenants"),
        ("GET", "/v1/partner/clients"),
        ("GET", "/v1/operator/directory-requests"),
        ("GET", "/v1/signup"),
        ("GET", "/v1/plans"),
        ("GET", "/v1/tenant/billing"),
    ],
)
def test_tempa_clouds_routes_are_not_there(
    community_client: TestClient, published: ConfigVersion, method: str, path: str
) -> None:
    """Creating tenants, partners, signup, plans and billing are the cloud module's (TEMPA-325)."""
    response = community_client.request(method, path, json={"id": "acme", "name": "Acme"}, headers=OPERATOR)
    # 405: the core has `GET /v1/operator/tenants`, not the cloud module's POST.
    assert response.status_code in (404, 405)


@pytest.mark.parametrize(
    "path",
    [
        "/v1/me",
        "/v1/nodes",
        "/v1/overview",
        "/v1/me/profile",
        "/v1/tenant/settings",
        "/v1/tenant/privacy",
        "/v1/nodes/devleaps/members",
        "/v1/config/versions",
        "/v1/devices",
    ],
)
def test_the_core_serves_without_modules(
    community_client: TestClient, published: ConfigVersion, path: str
) -> None:
    response = community_client.get(path, headers=OWNER)
    assert response.status_code == 200, (path, response.text)
