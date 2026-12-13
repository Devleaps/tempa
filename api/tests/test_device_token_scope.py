"""Device tokens are scoped down (TEMPA-238): a token on a laptop (`tempa login`) never reads the tenant's
secrets, administers members, changes the tenant's settings or domains, exports the tenant, or acts as an
operator, whatever the person's roles. The same person signed in in the browser still can. What the CLI uses
keeps working."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tempa_api.auth.principal import DEVICE_WITHHELD, ROLE_PERMISSIONS, Binding, Permission, Principal
from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, User
from tests.auth_helpers import auth, entra_token

SECRET = "test-token-secret-0123456789abcdef-xyz"
OWNER_EMAIL = "owner@example.com"
OWNER = auth(entra_token(OWNER_EMAIL, ["grp-platform-owners"]))


@pytest.fixture
def owner_device(
    client: TestClient, settings: Settings, db: Session, published: ConfigVersion
) -> dict[str, str]:
    """The platform owner's device login, as `tempa login` would give it (the person is also an operator)."""
    settings.token_secret = SECRET
    settings.operators = [OWNER_EMAIL]
    me = client.get("/v1/me", headers=OWNER)
    assert me.status_code == 200, me.text
    user = db.get(User, uuid.UUID(me.json()["user_id"]))
    assert user is not None
    device = Device(user_id=user.id, name="owner-mbp", login_provider="entra")  # TEMPA-212
    db.add(device)
    db.commit()
    return auth(issue_access_token(settings, user_id=user.id, device_id=device.id, tenant_id="devleaps"))


def refused_for_the_device(response_status: int, detail: str) -> bool:
    return response_status == 403 and "device login (tempa login) cannot" in detail


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/v1/tenant/secrets", None),  # secrets
        ("PUT", "/v1/tenant/secrets/mcp_credential:crm", {"headers": {"Authorization": "Bearer x"}}),
        ("GET", "/v1/tenant/settings", None),  # tenant settings
        ("PATCH", "/v1/tenant/settings", {"login_policy": {"allowed_providers": ["entra"]}}),
        ("GET", "/v1/tenant/domains", None),  # domains
        ("GET", "/v1/tenant/export", None),  # a full export
        ("GET", "/v1/tenant/privacy", None),  # the Privacy page stays in the browser (TEMPA-292)
        # The evidence report and the DPIA starter: the evidence module's own tests (TEMPA-324).
    ],
)
def test_a_device_token_is_refused_on_tenant_administration(
    method: str, path: str, body: dict[str, object] | None, client: TestClient, owner_device: dict[str, str]
) -> None:
    response = client.request(method, path, json=body, headers=owner_device)
    assert refused_for_the_device(response.status_code, response.json()["detail"]), response.text
    # The same person, signed in in the browser:
    assert client.request("GET", path.split("/mcp_credential")[0], headers=OWNER).status_code == 200


def test_a_device_token_cannot_grant_roles_or_invite(
    client: TestClient, owner_device: dict[str, str], db: Session
) -> None:
    node = "team-platform"
    invite = {"email": "new@example.com", "role": "developer"}
    refused = client.post(f"/v1/nodes/{node}/invitations", json=invite, headers=owner_device)
    assert refused.status_code == 403, refused.text
    grant = {"email": OWNER_EMAIL, "role": "team_lead"}
    assert client.post(f"/v1/nodes/{node}/members", json=grant, headers=owner_device).status_code == 403
    # Reading who holds which role stays (member.read).
    assert client.get(f"/v1/nodes/{node}/members", headers=owner_device).status_code == 200
    assert client.post(f"/v1/nodes/{node}/invitations", json=invite, headers=OWNER).status_code == 201


def test_a_device_token_of_an_operator_is_no_operator(
    client: TestClient, owner_device: dict[str, str]
) -> None:
    assert client.get("/v1/operator/tenants", headers=OWNER).status_code == 200
    assert client.get("/v1/operator/tenants", headers=owner_device).status_code == 403


def test_what_the_cli_uses_keeps_working(client: TestClient, owner_device: dict[str, str]) -> None:
    """`tempa status`, `tempa login`, `tempa config token list` (config tokens can do no more than the device:
    their own permission, `config.tokens`) and reading the tree."""
    for path in (
        "/v1/me",
        "/v1/me/tenants",
        "/v1/tenant/config-tokens",
        "/v1/nodes",
    ):
        response = client.get(path, headers=owner_device)
        assert response.status_code == 200, (path, response.text)


def test_withheld_permissions_are_gone_from_every_check_of_a_device() -> None:
    owner = Principal(
        user_id=uuid.uuid4(),
        tenant_id="t",
        email="o@example.com",
        bindings=(Binding(("t",), "platform_owner"),),
    )
    device = Principal(**{**owner.__dict__, "via": "device"})
    for permission in DEVICE_WITHHELD:
        assert owner.can(permission, ("t",)) and not device.can(permission, ("t",))
        assert device.scopes(permission) == [] and device.withheld(permission)
    assert device.permissions_at(("t",)) == ROLE_PERMISSIONS["platform_owner"] - DEVICE_WITHHELD
    assert device.assignable_roles(("t",)) == [] and owner.assignable_roles(("t",)) != []
    assert device.can(Permission.CONFIG_PUBLISH, ("t",)) and device.can(Permission.PARTNER_MANAGE, ("t",))
