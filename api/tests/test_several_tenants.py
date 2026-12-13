"""One person in several tenants (TEMPA-066).

A consultant signs in through the Devleaps directory (tenant `devleaps`) and joins the client tenant `acme`
by invite. From then on the same login reaches both: `GET /v1/me/tenants` lists them, `X-Tempa-Tenant`
switches a request to acme (only because the account has a user there; row-level security follows the
switch), and `tempa login --tenant acme` gives the laptop a device in acme. A device token stays in its
tenant.
"""

import html
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.config import Settings
from tempa_api.db.models import (
    AuditLog,
    ConfigVersion,
    Device,
    DeviceAuthorization,
    Invitation,
    Member,
    Tenant,
    User,
)
from tempa_api.routes.device import DEVICE_GRANT, get_code_exchanger
from tempa_api.services.accounts import member_in, tenants_of
from tempa_api.services.tenant_status import SUSPENDED_MESSAGE
from tests.auth_helpers import (
    ACME_ENTRA_TENANT,
    ENTRA_TENANT,
    DirectoriesVerifier,
    auth,
    confirmed,
    entra_token,
)
from tests.conftest import publish_config
from tests.test_device_auth import FakeEntra, approve, start
from tests.test_mcp_server import HEADERS
from tests.test_tenant_isolation import acme_config

SECRET = "test-token-secret-0123456789abcdef-xyz"
CONSULTANT = entra_token("consultant@example.com", ["grp-platform-owners"], oid="oid-dev")
"""Platform owner of devleaps, about to join acme; FakeEntra signs the device page in with its oid."""
ACME_OWNER = entra_token("owner@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT)
OUTSIDER = entra_token("someone@example.com", ["grp-platform"])
"""A devleaps developer who never joined acme."""


def in_tenant(tenant: str) -> dict[str, str]:
    return {"X-Tempa-Tenant": tenant}


def get(client: TestClient, path: str, token: str, tenant: str | None = None, **kwargs: Any) -> Any:
    return client.get(path, headers=auth(token) | (in_tenant(tenant) if tenant else {}), **kwargs)


@pytest.fixture
def two(app: FastAPI, client: TestClient, db: Session, published: ConfigVersion, tmp_path: Path) -> None:
    """devleaps (the home tenant) and acme, each with a live config; the acme owner and the consultant (and an
    outsider) have signed in to their own tenants."""
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT
    )
    db.add(Tenant(id="acme", name="Acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.commit()
    publish_config(db, acme_config(tmp_path), sha="acme-1")
    for token in (ACME_OWNER, CONSULTANT, OUTSIDER):
        assert get(client, "/v1/me", token).status_code == 200


def invite(client: TestClient, role: str = "team_lead", email: str = "consultant@example.com") -> str:
    """acme's owner invites the consultant to team-data; the accept token from the link."""
    response = client.post(
        "/v1/nodes/team-data/invitations", json={"email": email, "role": role}, headers=auth(ACME_OWNER)
    )
    assert response.status_code == 201, response.text
    return str(response.json()["accept_url"].rsplit("/", 1)[1])


def accept(client: TestClient, token: str, invite_token: str, tenant: str | None = None) -> Any:
    headers = auth(token) | (in_tenant(tenant) if tenant else {})
    return client.post("/v1/invitations/accept", json={"token": invite_token}, headers=headers)


def joined(client: TestClient) -> None:
    response = accept(client, CONSULTANT, invite(client))
    assert response.status_code == 200, response.text


def users_of(db: Session, email: str) -> dict[str, User]:
    db.expire_all()
    return {u.tenant_id: u for u in db.scalars(select(User).where(User.email == email))}


# --- joining by invite -------------------------------------------------------------------------------------


def test_an_invite_brings_someone_signed_in_elsewhere_into_its_tenant(
    client: TestClient, two: None, db: Session
) -> None:
    token = invite(client)
    assert set(users_of(db, "consultant@example.com")) == {"devleaps"}

    response = accept(client, CONSULTANT, token)
    assert response.status_code == 200, response.text
    assert response.json()["tenant"] == "acme"
    assert response.json()["accepted"] == {
        "node": "team-data",
        "path": "acme.opco-nl.team-data",
        "role": "team_lead",
        "granted": True,
    }
    users = users_of(db, "consultant@example.com")
    assert set(users) == {"devleaps", "acme"}
    # One person: the acme user belongs to the same account as the devleaps one.
    assert users["acme"].account_id is not None and users["acme"].account_id == users["devleaps"].account_id
    member = db.scalar(select(Member).where(Member.user_id == users["acme"].id))
    assert member is not None and (member.role, member.source) == ("team_lead", "manual")
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "member.invite_accept"))
    assert entry is not None and entry.tenant_id == "acme" and entry.actor == "consultant@example.com"
    # Single use, also across tenants.
    assert accept(client, CONSULTANT, token).status_code == 410


def test_the_token_selects_the_tenant_whatever_the_session_works_in(client: TestClient, two: None) -> None:
    joined(client)
    second = client.post(
        "/v1/nodes/team-platform/invitations",
        json={"email": "consultant@example.com", "role": "developer"},
        headers=auth(CONSULTANT),
    )
    assert second.status_code == 201
    devleaps_token = str(second.json()["accept_url"].rsplit("/", 1)[1])
    # Working in acme in tempa-web, accepting a devleaps invite: it lands in devleaps.
    response = accept(client, CONSULTANT, devleaps_token, tenant="acme")
    assert response.status_code == 200, response.text
    assert response.json()["tenant"] == "devleaps"


def test_a_spent_invite_never_makes_anyone_a_member(client: TestClient, two: None, db: Session) -> None:
    expired, withdrawn = invite(client), invite(client, role="developer")
    db.execute(
        update(Invitation)
        .where(Invitation.role == "team_lead")
        .values(expires_at=datetime.now(UTC) - timedelta(days=1))
    )
    db.commit()
    withdrawn_id = db.scalar(select(Invitation.id).where(Invitation.role == "developer"))
    assert client.post(f"/v1/invitations/{withdrawn_id}/revoke", headers=auth(ACME_OWNER)).status_code == 200

    assert accept(client, CONSULTANT, expired).status_code == 410
    assert accept(client, CONSULTANT, withdrawn).status_code == 410
    assert set(users_of(db, "consultant@example.com")) == {"devleaps"}
    # An unknown token is looked for in the person's own tenant, as before.
    assert accept(client, CONSULTANT, "tinv_" + "x" * 43).status_code == 404
    assert client.post("/v1/invitations/accept", json={"token": expired}).status_code == 401


def test_a_device_token_cannot_join_another_tenant(
    client: TestClient, two: None, entra: FakeEntra, db: Session
) -> None:
    device = cli_login(client, db)
    response = accept(client, device["access_token"], invite(client))
    assert response.status_code == 403
    assert "tempa login --tenant acme" in response.json()["detail"]
    assert set(users_of(db, "consultant@example.com")) == {"devleaps"}


# --- which tenants a person has ----------------------------------------------------------------------------


def test_me_tenants_lists_the_account_own_tenants_only(client: TestClient, two: None, db: Session) -> None:
    alone = get(client, "/v1/me/tenants", CONSULTANT).json()
    assert [t["id"] for t in alone["tenants"]] == ["devleaps"]

    joined(client)
    body = get(client, "/v1/me/tenants", CONSULTANT).json()
    assert body["current"] == "devleaps" and body["signin"] == "devleaps"
    active = {"status": "active"}
    assert body["tenants"] == [
        {"id": "acme", "name": "Acme", "roles": ["team_lead"], "current": False, "signin": False} | active,
        {"id": "devleaps", "name": "Devleaps", "roles": ["platform_owner"], "current": True, "signin": True}
        | active,
    ]
    in_acme = get(client, "/v1/me/tenants", CONSULTANT, tenant="acme").json()
    assert (in_acme["current"], in_acme["signin"]) == ("acme", "devleaps")
    # Nothing about other people: acme's owner sees acme only, and the outsider devleaps only.
    assert [t["id"] for t in get(client, "/v1/me/tenants", ACME_OWNER).json()["tenants"]] == ["acme"]
    assert [t["id"] for t in get(client, "/v1/me/tenants", OUTSIDER).json()["tenants"]] == ["devleaps"]


def test_the_account_lookups_stay_with_one_account(client: TestClient, two: None, db: Session) -> None:
    joined(client)
    users = users_of(db, "consultant@example.com")
    account = users["devleaps"].account_id
    assert account is not None
    assert [t.tenant_id for t in tenants_of(db, account)] == ["acme", "devleaps"]
    found = member_in(db, "acme", user_id=users["devleaps"].id)
    assert found is not None and found.id == users["acme"].id
    outsider = users_of(db, "someone@example.com")["devleaps"]
    assert member_in(db, "acme", user_id=outsider.id) is None
    with pytest.raises(ValueError):
        member_in(db, "acme")


def test_a_user_from_before_accounts_cannot_switch(client: TestClient, two: None, db: Session) -> None:
    outsider = users_of(db, "someone@example.com")["devleaps"]
    assert member_in(db, "acme", user_id=outsider.id) is None
    db.execute(update(User).where(User.id == outsider.id).values(account_id=None))
    db.commit()
    assert member_in(db, "devleaps", user_id=outsider.id) is None


# --- switching ---------------------------------------------------------------------------------------------


def test_the_header_switches_to_a_tenant_of_the_account(client: TestClient, two: None, db: Session) -> None:
    joined(client)
    me = get(client, "/v1/me", CONSULTANT, tenant="acme").json()
    assert me["tenant"] == "acme" and me["signin_tenant"] == "devleaps"
    assert me["user_id"] == str(users_of(db, "consultant@example.com")["acme"].id)
    # Only acme's roles: the devleaps directory's groups mean nothing there.
    assert [(r["node"], r["role"]) for r in me["roles"]] == [("team-data", "team_lead")]
    # Without the header, or naming the login's own tenant: devleaps, as before.
    for tenant in (None, "devleaps"):
        assert get(client, "/v1/me", CONSULTANT, tenant=tenant).json()["tenant"] == "devleaps"


def test_row_level_security_follows_the_switch(client: TestClient, two: None) -> None:
    joined(client)
    devleaps = get(client, "/v1/nodes", CONSULTANT).json()["nodes"]
    acme = get(client, "/v1/nodes", CONSULTANT, tenant="acme").json()["nodes"]
    assert "opco-sr" in {n["id"] for n in devleaps}
    assert {n["id"] for n in acme} == {"team-data"}
    assert acme[0]["repos"] == ["github.com/acme/analytics"] and acme[0]["path"] == "acme.opco-nl.team-data"
    # In acme the consultant is a team lead, not devleaps' platform owner.
    assert get(client, "/v1/audit", CONSULTANT, tenant="acme").status_code == 403
    assert get(client, "/v1/audit", CONSULTANT).status_code == 200


def test_switching_fails_closed(client: TestClient, two: None) -> None:
    # Not (yet) a member of acme, a tenant that does not exist, a malformed value, another tenant's owner.
    for token, tenant in ((CONSULTANT, "acme"), (CONSULTANT, "nope"), (ACME_OWNER, "devleaps")):
        response = get(client, "/v1/me", token, tenant=tenant)
        assert response.status_code == 403, (tenant, response.text)
        assert f"not a member of tenant {tenant}" in response.json()["detail"]
    assert get(client, "/v1/me", CONSULTANT, tenant="../acme").status_code == 400
    joined(client)
    assert get(client, "/v1/me", OUTSIDER, tenant="acme").status_code == 403


def test_a_switched_web_login_is_audited_in_the_tenant_it_enters(
    client: TestClient, two: None, db: Session
) -> None:
    joined(client)
    response = client.post("/v1/auth/login", headers=auth(CONSULTANT) | in_tenant("acme"))
    assert response.status_code == 200 and response.json()["tenant"] == "acme"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "auth.login"))
    assert entry is not None
    assert (entry.tenant_id, entry.details) == ("acme", {"signed_in_to": "devleaps"})


def test_repo_resolution_answers_for_the_caller_tenant(client: TestClient, two: None) -> None:
    joined(client)
    query = {"remote": "git@github.com:acme/analytics.git"}
    assert get(client, "/v1/repos/resolve", CONSULTANT, params=query).json() == {
        "tenant": "devleaps",
        "repo": "github.com/acme/analytics",
        "registered": False,
        "node": None,
        "strict_repos": False,
    }
    assert get(client, "/v1/repos/resolve", CONSULTANT, tenant="acme", params=query).json() == {
        "tenant": "acme",
        "repo": "github.com/acme/analytics",
        "registered": True,
        "node": "team-data",
        "strict_repos": False,
    }
    devleaps_repo = {"remote": "https://github.com/Devleaps/shop"}
    assert (
        get(client, "/v1/repos/resolve", CONSULTANT, params=devleaps_repo).json()["node"] == "team-platform"
    )
    assert (
        get(client, "/v1/repos/resolve", CONSULTANT, params={"remote": "not a remote"}).json()["repo"] is None
    )
    assert get(client, "/v1/repos/resolve", CONSULTANT).status_code == 422


# --- the CLI: one device token per tenant ------------------------------------------------------------------


@pytest.fixture
def entra(app: FastAPI, settings: Settings) -> FakeEntra:
    settings.token_secret = SECRET
    fake = FakeEntra(email="consultant@example.com", groups=frozenset({"grp-platform-owners"}))
    app.dependency_overrides[get_code_exchanger] = lambda: fake
    return fake


def device_page(client: TestClient, tenant: str) -> tuple[dict[str, Any], Any]:
    """`tempa login --tenant`: the code names the tenant (TEMPA-113), the person signs in and confirms it on
    the page; the code and the page the sign-in ends on."""
    form = {"device_name": "joost-mbp", "os": "darwin", "tenant": tenant}
    code: dict[str, Any] = client.post("/v1/device/code", data=form).json()
    entered = client.post(
        "/device", data={"user_code": code["user_code"], "provider": "entra"}, follow_redirects=False
    )
    assert entered.status_code == 303, entered.text
    state = parse_qs(urlparse(entered.headers["location"]).query)["state"][0]
    return code, confirmed(
        client, client.get("/device/callback", params={"state": state, "code": "the-code"})
    )


def cli_login(client: TestClient, db: Session, tenant: str | None = None) -> dict[str, Any]:
    """`tempa login [--tenant]`: the device flow; with a tenant, named with the code and again at the poll,
    as the CLI does."""
    if tenant is None:
        code = start(client)
        approve(client, code["user_code"])
    else:
        code, _ = device_page(client, tenant)
    data = {"grant_type": DEVICE_GRANT, "device_code": code["device_code"]} | (
        {"tenant": tenant} if tenant else {}
    )
    body: dict[str, Any] = client.post("/v1/device/token", data=data).json()
    return body


def test_tempa_login_tenant_gives_a_device_in_the_chosen_tenant(
    client: TestClient, two: None, entra: FakeEntra, db: Session
) -> None:
    joined(client)
    own = cli_login(client, db)
    assert own["tenant"] == "devleaps"
    acme = cli_login(client, db, tenant="acme")
    assert acme["tenant"] == "acme", acme
    users = users_of(db, "consultant@example.com")
    assert acme["user"]["id"] == str(users["acme"].id)
    device = db.get(Device, uuid.UUID(acme["device_id"]))
    assert device is not None and device.user_id == users["acme"].id
    me = get(client, "/v1/me", acme["access_token"]).json()
    assert me["tenant"] == "acme"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "device.login", AuditLog.tenant_id == "acme"))
    assert entry is not None and entry.details["requested_tenant"] == "acme"
    # Refreshing keeps the device in its tenant.
    refreshed = client.post(
        "/v1/device/token", data={"grant_type": "refresh_token", "refresh_token": acme["refresh_token"]}
    ).json()
    assert refreshed["tenant"] == "acme"


def test_tempa_login_tenant_is_refused_without_membership(
    client: TestClient, two: None, entra: FakeEntra, db: Session
) -> None:
    code, page = device_page(client, "acme")
    assert page.status_code == 403 and "not a member of tenant acme" in page.text
    data = {"grant_type": DEVICE_GRANT, "device_code": code["device_code"], "tenant": "acme"}
    assert client.post("/v1/device/token", data=data).json()["error"] == "access_denied"
    db.expire_all()
    assert {a.status for a in db.scalars(select(DeviceAuthorization))} == {"denied"}
    assert db.scalar(select(Device)) is None


def test_a_device_token_stays_in_its_tenant(
    client: TestClient, two: None, entra: FakeEntra, db: Session
) -> None:
    joined(client)
    device = cli_login(client, db)["access_token"]
    assert get(client, "/v1/me", device, tenant="devleaps").json()["tenant"] == "devleaps"
    refused = get(client, "/v1/me", device, tenant="acme")
    assert refused.status_code == 403 and "tempa login --tenant acme" in refused.json()["detail"]
    tenants = get(client, "/v1/me/tenants", device).json()
    assert [t["id"] for t in tenants["tenants"]] == ["acme", "devleaps"] and tenants["current"] == "devleaps"


# --- MCP ---------------------------------------------------------------------------------------------------


def mcp_tool(client: TestClient, token: str, name: str, tenant: str | None = None) -> Any:
    headers = HEADERS | auth(token) | (in_tenant(tenant) if tenant else {})
    init = {
        "jsonrpc": "2.0",
        "id": 0,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    assert client.post("/mcp", json=init, headers=headers).status_code == 200
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": {}}}
    response = client.post("/mcp", json=call, headers=headers)
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()["result"]
    text = result["content"][0]["text"] if result.get("content") else ""
    if result.get("isError"):
        return text
    return json.loads(text)


def test_mcp_clients_switch_with_the_same_header(client: TestClient, two: None) -> None:
    joined(client)
    assert mcp_tool(client, CONSULTANT, "list_tenants", tenant="acme")["current"] == "acme"
    assert mcp_tool(client, CONSULTANT, "list_tenants")["current"] == "devleaps"
    nodes = mcp_tool(client, CONSULTANT, "list_nodes", tenant="acme")["nodes"]
    assert {n["id"] for n in nodes} == {"team-data"}
    # Refused before the MCP server sees the request (TEMPA-092: every /mcp request is authenticated first).
    refused = client.post("/mcp", json={}, headers=HEADERS | auth(OUTSIDER) | in_tenant("acme"))
    assert refused.status_code == 403 and "not a member of tenant acme" in refused.json()["detail"]


# --- a suspended tenant (TEMPA-055) ------------------------------------------------------------------------


def suspend(db: Session, tenant: str) -> None:
    db.execute(update(Tenant).where(Tenant.id == tenant).values(status="suspended"))
    db.commit()


def test_a_suspended_tenant_cannot_be_switched_into_or_joined(
    client: TestClient, two: None, entra: FakeEntra, db: Session
) -> None:
    joined(client)
    pending = invite(client, role="developer", email="new@example.com")
    suspend(db, "acme")
    for path in ("/v1/me", "/v1/nodes"):
        refused = get(client, path, CONSULTANT, tenant="acme")
        assert refused.status_code == 403 and refused.json()["detail"] == SUSPENDED_MESSAGE
    # Still listed (the person is a member), marked so the switcher can say so; their own tenant still works.
    listed = {t["id"]: t["status"] for t in get(client, "/v1/me/tenants", CONSULTANT).json()["tenants"]}
    assert listed == {"acme": "suspended", "devleaps": "active"}
    # tempa login --tenant acme: the page refuses with the suspension message, no device.
    _, page = device_page(client, "acme")
    assert page.status_code == 403 and html.escape(SUSPENDED_MESSAGE) in page.text
    assert db.scalar(select(Device)) is None
    # Joining by invite: refused before a user is created there.
    newcomer = entra_token("new@example.com")
    assert get(client, "/v1/me", newcomer).status_code == 200
    response = accept(client, newcomer, pending)
    assert response.status_code == 403 and response.json()["detail"] == SUSPENDED_MESSAGE
    assert set(users_of(db, "new@example.com")) == {"devleaps"}
