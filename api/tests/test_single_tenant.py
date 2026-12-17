"""Single-tenant installations (TEMPA-322, and TEMPA-059's dedicated installation): pinned to one tenant.

`TEMPA_MODE=single` pins the installation to its home tenant (`TEMPA_TENANT_ID`); the deprecated
`TEMPA_DEDICATED_TENANT` does the same. Unset, the mode is `multi` when a module provides the multi-tenant
lifecycle (the `cloud` module inside the core, so dev and prd need no new variable) and `single` without one.

`devleaps` is the pinned (home) tenant. `acme` is a second tenant left in the database, as a restore or a
mistake could leave one: the pin must keep every request out of it. `ops@example.com` is the operator.
"""

import logging
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api import main
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import Device, Tenant, User
from tempa_api.main import create_app
from tempa_api.modules import loader
from tempa_api.tenancy import ModeError, mode, pinned_tenant
from tests.auth_helpers import ACME_ENTRA_TENANT, ENTRA_TENANT, DirectoriesVerifier, auth, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_tenant_isolation import acme_config

SECRET = "test-token-secret-0123456789abcdef-xyz"
OPERATOR = auth(entra_token("ops@example.com", []))
HOME_OWNER = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
ACME_OWNER = auth(entra_token("owner@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT))


# --- the mode ---------------------------------------------------------------------------------------------


def test_the_cloud_module_makes_the_unset_mode_multi(monkeypatch: pytest.MonkeyPatch) -> None:
    """dev and prd set neither TEMPA_MODE nor TEMPA_DEDICATED_TENANT and run the cloud module: they stay the
    shared installation with many tenants, without a change to their environment."""
    monkeypatch.delenv("TEMPA_MODE", raising=False)
    monkeypatch.delenv("TEMPA_DEDICATED_TENANT", raising=False)
    settings = Settings()
    assert settings.mode is None
    # The cloud module; in the public core, the test suite's several tenants (tests/plugin.py).
    assert loader.tenant_lifecycle_module() in ("cloud", "test_tenants")
    assert mode(settings) == "multi"
    assert pinned_tenant(settings) is None


def test_without_modules_the_unset_mode_is_single(no_installed_modules: None) -> None:
    loader.install(loader.load_modules())
    settings = Settings(tenant_id="acme")
    assert loader.tenant_lifecycle_module() is None
    assert mode(settings) == "single"
    assert pinned_tenant(settings) == "acme"


def test_single_pins_the_home_tenant_even_with_the_cloud_module() -> None:
    settings = Settings(mode="single", tenant_id="acme")
    assert mode(settings) == "single"
    assert pinned_tenant(settings) == "acme"


def test_the_deprecated_alias_means_single() -> None:
    settings = Settings(dedicated_tenant="acme")
    assert mode(settings) == "single"
    assert pinned_tenant(settings) == "acme"


@pytest.fixture
def started_with(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Creates the app as `create_app` would with these settings from the environment."""

    def start(settings: Settings) -> FastAPI:
        monkeypatch.setattr(main, "get_settings", lambda: settings)
        return create_app()

    yield start


def test_multi_without_the_cloud_module_refuses_to_start(
    no_installed_modules: None, started_with: Any
) -> None:
    with pytest.raises(ModeError, match="TEMPA_MODE=multi needs a module that provides the multi-tenant"):
        started_with(Settings(mode="multi"))


def test_multi_with_the_cloud_module_starts(started_with: Any) -> None:
    assert started_with(Settings(mode="multi")).state.modules.modules


def test_the_deprecated_alias_is_logged(started_with: Any, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="tempa.tenancy"):
        started_with(Settings(dedicated_tenant="acme"))
    assert "TEMPA_DEDICATED_TENANT is deprecated" in caplog.text


def test_multi_and_the_alias_contradict_each_other() -> None:
    with pytest.raises(ValidationError, match="contradict"):
        Settings(mode="multi", dedicated_tenant="acme")


def test_an_unknown_mode_refuses_to_start() -> None:
    with pytest.raises(ValidationError):
        Settings(mode="several")


@pytest.fixture
def community(settings: Settings, db: Session, no_installed_modules: None) -> Iterator[TestClient]:
    """Without modules and without TEMPA_MODE: single-tenant on the home tenant, `acme` still in the
    database."""
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    verifier = DirectoriesVerifier(ENTRA_TENANT, ACME_ENTRA_TENANT)
    app.dependency_overrides[get_entra_verifier] = lambda: verifier
    db.add(Tenant(id="acme", name="acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.commit()
    with TestClient(app, base_url="https://testserver") as client:
        yield client


def test_community_is_single_tenant_by_default(community: TestClient, db: Session) -> None:
    discovery = community.get("/.well-known/tempa.json").json()
    assert discovery["mode"] == "single" and discovery["dedicated"] is True
    me = community.get("/v1/me", headers=HOME_OWNER)
    assert me.status_code == 200, me.text
    assert me.json()["mode"] == "single" and me.json()["tenant"] == "devleaps"
    refused = community.get("/v1/me", headers=ACME_OWNER)
    assert refused.status_code == 403
    assert "dedicated to tenant devleaps" in refused.json()["detail"]
    assert acme_users(db) == 0


def test_the_shared_installation_reports_multi(client: TestClient, settings: Settings) -> None:
    assert settings.mode is None and settings.dedicated_tenant is None
    discovery = client.get("/.well-known/tempa.json").json()
    assert discovery["mode"] == "multi" and discovery["dedicated"] is False


# --- the deprecated alias ----------------------------------------------------------------------------------


def test_the_dedicated_tenant_is_the_home_tenant() -> None:
    settings = Settings(dedicated_tenant="acme")
    assert settings.tenant_id == "acme"
    assert settings.dedicated_tenant == "acme"


def test_the_same_tenant_twice_is_fine() -> None:
    assert Settings(tenant_id="acme", dedicated_tenant="acme").tenant_id == "acme"


def test_a_different_home_tenant_refuses_to_start() -> None:
    with pytest.raises(ValidationError, match="TEMPA_DEDICATED_TENANT"):
        Settings(tenant_id="devleaps", dedicated_tenant="acme")


@pytest.mark.parametrize("value", ["", "a b", "-acme", "x" * 65])
def test_an_invalid_tenant_id_refuses_to_start(value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(dedicated_tenant=value)


def test_the_shared_installation_has_no_pin() -> None:
    assert Settings().dedicated_tenant is None


# --- requests ----------------------------------------------------------------------------------------------


@pytest.fixture(params=["mode", "alias"])
def dedicated(
    request: pytest.FixtureRequest,
    app: FastAPI,
    client: TestClient,
    settings: Settings,
    db: Session,
    tmp_path: Path,
) -> Settings:
    """The installation pinned to `devleaps`, with `acme` (and its directory) still in the database: by
    `TEMPA_MODE=single` and by the deprecated `TEMPA_DEDICATED_TENANT`, which must behave the same."""
    if request.param == "mode":
        settings.mode = "single"
    else:
        settings.dedicated_tenant = "devleaps"
    settings.token_secret = SECRET
    settings.operators = ["ops@example.com"]
    verifier = DirectoriesVerifier(ENTRA_TENANT, ACME_ENTRA_TENANT)
    app.dependency_overrides[get_entra_verifier] = lambda: verifier
    db.add(Tenant(id="acme", name="acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.add(Tenant(id="devleaps", name="devleaps", platform_settings={}))
    db.commit()
    publish_config(db, CONFIG_FIXTURE, sha="devleaps-1")
    publish_config(db, acme_config(tmp_path), sha="acme-1")
    return settings


def acme_users(db: Session) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(User).where(User.tenant_id == "acme")) or 0


def test_the_pinned_tenant_works_as_before(client: TestClient, dedicated: Settings) -> None:
    me = client.get("/v1/me", headers=HOME_OWNER)
    assert me.status_code == 200, me.text
    assert me.json()["tenant"] == "devleaps"
    assert me.json()["dedicated"] is True


def test_the_shared_installation_says_so(client: TestClient, published: Any) -> None:
    me = client.get("/v1/me", headers=HOME_OWNER)
    assert me.status_code == 200, me.text
    assert me.json()["dedicated"] is False
    assert client.get("/.well-known/tempa.json").json()["dedicated"] is False


def test_discovery_names_the_mode(client: TestClient, dedicated: Settings) -> None:
    assert client.get("/.well-known/tempa.json").json()["dedicated"] is True


def test_a_sign_in_to_another_tenant_is_refused_before_anything_is_created(
    client: TestClient, dedicated: Settings, db: Session
) -> None:
    response = client.get("/v1/me", headers=ACME_OWNER)
    assert response.status_code == 403
    assert "devleaps" in response.json()["detail"]
    assert acme_users(db) == 0


def test_naming_another_tenant_is_refused(client: TestClient, dedicated: Settings) -> None:
    response = client.get("/v1/me", headers=HOME_OWNER | {"X-Tempa-Tenant": "acme"})
    assert response.status_code == 403
    assert "devleaps" in response.json()["detail"]
    named = client.get("/v1/me", headers=HOME_OWNER | {"X-Tempa-Tenant": "devleaps"})
    assert named.status_code == 200


def test_a_device_token_of_another_tenant_is_refused(
    client: TestClient, dedicated: Settings, db: Session
) -> None:
    user = User(tenant_id="acme", subject="dev-acme", email="dev@acme.example")
    db.add(user)
    db.flush()
    device = Device(user_id=user.id, name="acme-laptop")
    db.add(device)
    db.commit()
    token = issue_access_token(dedicated, user_id=user.id, device_id=device.id, tenant_id="acme")
    response = client.get("/v1/me", headers=auth(token))
    assert response.status_code == 403


def test_a_cli_login_for_another_tenant_is_refused(client: TestClient, dedicated: Settings) -> None:
    refused = client.post("/v1/device/code", data={"tenant": "acme"})
    assert refused.status_code == 400
    assert "dedicated to tenant devleaps" in refused.json()["error_description"]
    assert client.post("/v1/device/code", data={"tenant": "devleaps"}).status_code == 200
    assert client.post("/v1/device/code").status_code == 200


def test_my_tenants_lists_the_pinned_tenant_only(
    client: TestClient, dedicated: Settings, db: Session
) -> None:
    me = client.get("/v1/me", headers=HOME_OWNER).json()
    home_user = db.get(User, uuid.UUID(me["user_id"]))
    assert home_user is not None and home_user.account_id is not None
    db.add(User(tenant_id="acme", account_id=home_user.account_id, subject="x", email=home_user.email))
    db.commit()
    tenants = client.get("/v1/me/tenants", headers=HOME_OWNER).json()
    assert [t["id"] for t in tenants["tenants"]] == ["devleaps"]


# --- multi-tenant features ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/v1/operator/tenants", {"id": "globex", "name": "Globex"}),
        ("PATCH", "/v1/operator/tenants/devleaps/partner", {"kind": "partner"}),
        ("GET", "/v1/operator/directory-requests", None),
        ("POST", f"/v1/operator/directory-requests/{uuid.uuid4()}/approve", None),
        ("POST", f"/v1/operator/directory-requests/{uuid.uuid4()}/deny", None),
        ("PUT", "/v1/operator/signup/allowance", {"email": "a@example.com", "tenants": 2}),
    ],
)
def test_operator_multi_tenant_features_are_off(
    client: TestClient, dedicated: Settings, method: str, path: str, body: dict[str, Any] | None
) -> None:
    response = client.request(method, path, json=body, headers=OPERATOR)
    assert response.status_code in (404, 405), response.text  # 405: the POST is the cloud module's


def test_the_rest_of_the_operator_console_works(client: TestClient, dedicated: Settings) -> None:
    tenants = client.get("/v1/operator/tenants", headers=OPERATOR)
    assert tenants.status_code == 200, tenants.text
    assert tenants.json()["dedicated"] is True
    detail = client.get("/v1/operator/tenants/devleaps", headers=OPERATOR)
    assert detail.status_code == 200, detail.text
    assert detail.json()["dedicated"] is True
    assert client.get("/v1/operator/health", headers=OPERATOR).status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/partner/clients"),
        ("POST", "/v1/partner/clients"),
        ("GET", "/v1/partner/library/packs"),
        ("GET", "/v1/partner/billing"),
    ],
)
def test_partner_features_are_off(client: TestClient, dedicated: Settings, method: str, path: str) -> None:
    response = client.request(method, path, json={}, headers=HOME_OWNER)
    assert response.status_code == 404, response.text


def test_signup_is_off(client: TestClient, dedicated: Settings) -> None:
    """Without the cloud module there is no signup at all; with it, it says it is off (its tests)."""
    signup = client.get("/v1/signup")
    assert signup.status_code == 404 or signup.json()["enabled"] is False
    assert client.get("/v1/signup/check", params={"id": "globex"}).status_code == 404
