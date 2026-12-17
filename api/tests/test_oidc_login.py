"""Signing in with the installation's own OIDC provider through tempa-api (TEMPA-336): tempa-web and the
device page, against the real `GenericOidcProvider` talking to a fake OIDC server (`tests/oidc_fake.py`).

The home tenant (devleaps, the fixture config) binds `grp-data` to developer on team-data (its default team)
and `grp-platform-owners` to platform_owner on the tenant.
"""

from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.providers import get_login_providers
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigVersion, Identity, Member, Node, User
from tempa_api.db.rls import bind_tenant
from tempa_api.routes.device import DEVICE_GRANT
from tests.auth_helpers import auth, confirmed
from tests.oidc_fake import CLIENT_ID, CLIENT_SECRET, ISSUER, FakeOidc
from tests.test_google_github_login import (
    SECRET,
    WEB,
    WebLogin,
    back_from_provider,
    device_code,
    google_login,
    member,
    redeem,
    roles,
    s256,
    to_web,
)

DEVELOPER = {("team-data", "developer")}


def held(client: TestClient, token: str) -> set[tuple[str, str]]:
    """The (node, role) pairs the token's principal holds."""
    return {(r["node"], r["role"]) for r in roles(client, token)}


@pytest.fixture
def fake(app: FastAPI, settings: Settings) -> FakeOidc:
    """The installation's OIDC provider, with groups: the home tenant's directory."""
    settings.token_secret = SECRET
    settings.web_url = WEB
    settings.oidc_issuer = ISSUER
    settings.oidc_client_id = CLIENT_ID
    settings.oidc_client_secret = SecretStr(CLIENT_SECRET)
    settings.oidc_groups_claim = "groups"
    oidc = FakeOidc()
    oidc.person(groups=["grp-data"])
    provider = oidc.provider()
    app.dependency_overrides[get_login_providers] = lambda: {"oidc": provider}
    return oidc


@pytest.fixture
def https(app: FastAPI) -> Any:
    with TestClient(app, base_url="https://tempa.test") as c:
        yield c


def web_start(client: TestClient, fake: FakeOidc, **params: str) -> tuple[WebLogin, str]:
    """tempa-web sends the browser to tempa-api's start, which sends it on to the provider's sign-in page."""
    web = WebLogin()
    response = client.get(
        "/v1/auth/oidc/start",
        params={"state": web.state, "code_challenge": s256(web.verifier)} | params,
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith(f"{ISSUER}/authorize?")
    return web, fake.authorized(location)


def web_result(client: TestClient, fake: FakeOidc) -> dict[str, str]:
    web, state = web_start(client, fake)
    query = to_web(back_from_provider(client, "oidc", state), web)
    query["verifier"] = web.verifier
    return query


def web_sign_in(client: TestClient, fake: FakeOidc) -> dict[str, Any]:
    query = web_result(client, fake)
    assert "code" in query, query
    response = redeem(client, query["code"], query["verifier"])
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def oidc_login(**values: Any) -> ProviderIdentity:
    fields: dict[str, Any] = {
        "provider": "oidc",
        "subject": "kc-ann",
        "email": "ann@acme-corp.com",
        "email_verified": True,
        "name": "Ann",
    }
    return ProviderIdentity(**fields | values)


def test_the_login_pages_list_the_provider_by_its_display_name(https: TestClient, fake: FakeOidc) -> None:
    assert https.get("/v1/auth/providers").json() == {"providers": [{"id": "oidc", "name": "Acme SSO"}]}


def test_a_directory_member_enters_the_home_tenant_with_the_roles_of_their_groups(
    https: TestClient, fake: FakeOidc, published: ConfigVersion, db: Session
) -> None:
    tokens = web_sign_in(https, fake)
    assert tokens["tenant"] == "devleaps" and tokens["user"]["email"] == "ann@acme-corp.com"
    assert held(https, tokens["access_token"]) == DEVELOPER
    me = https.get("/v1/me", headers=auth(tokens["access_token"])).json()
    assert me["default_node"] == "team-data"
    db.expire_all()
    audit = db.scalar(select(AuditLog).where(AuditLog.actor == "oidc-sync"))
    assert audit is not None and audit.details == {"added": ["developer@team-data"], "removed": []}


def test_leaving_a_group_takes_its_role_at_the_next_sign_in(
    https: TestClient, fake: FakeOidc, published: ConfigVersion, db: Session
) -> None:
    web_sign_in(https, fake)
    fake.person(groups=["grp-data", "grp-platform-owners"])
    tokens = web_sign_in(https, fake)
    assert held(https, tokens["access_token"]) == DEVELOPER | {("devleaps", "platform_owner")}
    fake.person(groups=["grp-platform-owners"])
    tokens = web_sign_in(https, fake)
    assert held(https, tokens["access_token"]) == {("devleaps", "platform_owner")}


def test_groups_that_give_no_role_do_not_let_anyone_in(
    https: TestClient, fake: FakeOidc, published: ConfigVersion, db: Session
) -> None:
    fake.person(groups=["grp-unknown"])
    assert web_result(https, fake)["error"] == "no_organisation"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(User)) == 0


def test_without_a_groups_claim_the_provider_is_no_directory(
    https: TestClient, fake: FakeOidc, settings: Settings, published: ConfigVersion, owner_engine: Engine
) -> None:
    """Roles then come from Tempa only, as for Google and GitHub; config roles from an earlier sync are not
    carried by the login."""
    settings.oidc_groups_claim = None
    assert web_result(https, fake)["error"] == "no_organisation"
    member(owner_engine, oidc_login(), "devleaps")
    with Session(owner_engine) as session:
        bind_tenant(session, "devleaps")
        user = session.scalar(select(User).where(User.email == "ann@acme-corp.com"))
        assert user is not None
        node = session.scalar(select(Node.id).where(Node.tenant_id == "devleaps", Node.key == "team-data"))
        assert node is not None
        session.add(Member(user_id=user.id, node_id=node, role="auditor", source="config"))
        session.commit()
    tokens = web_sign_in(https, fake)
    assert tokens["tenant"] == "devleaps" and held(https, tokens["access_token"]) == set()


def test_an_address_of_another_account_is_never_linked(
    https: TestClient, fake: FakeOidc, published: ConfigVersion, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "devleaps")
    assert web_result(https, fake)["error"] == "link_required"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Identity)) == 1


def test_a_device_logs_in_with_the_provider(
    https: TestClient, fake: FakeOidc, published: ConfigVersion
) -> None:
    code = device_code(https)
    choice = https.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    assert choice.status_code == 200 and "Sign in with Acme SSO" in choice.text
    to_start = https.post(
        "/device", data={"user_code": code["user_code"], "provider": "oidc"}, follow_redirects=False
    )
    start = https.get(to_start.headers["location"], follow_redirects=False)
    assert start.status_code == 303 and start.headers["location"].startswith(f"{ISSUER}/authorize?")
    state = fake.authorized(start.headers["location"])
    page = confirmed(https, back_from_provider(https, "oidc", state))
    assert (
        page.status_code == 200
        and "ann-mbp is now signed in as <strong>ann@acme-corp.com</strong>" in page.text
    )
    tokens = https.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": code["device_code"]}
    ).json()
    assert tokens["tenant"] == "devleaps"
    assert held(https, tokens["access_token"]) == DEVELOPER


def test_a_failed_exchange_is_a_failed_sign_in(
    https: TestClient, fake: FakeOidc, published: ConfigVersion
) -> None:
    web, state = web_start(https, fake)
    fake.challenges["the-code"] = "not-the-challenge"
    query = to_web(back_from_provider(https, "oidc", state), web)
    assert query["error"] == "failed"


def test_the_state_must_match(https: TestClient, fake: FakeOidc, published: ConfigVersion) -> None:
    web_start(https, fake)
    response = back_from_provider(https, "oidc", "forged-state")
    assert response.status_code == 400 and "could not be matched" in response.text
    assert parse_qs(urlparse(str(response.url)).query)["state"] == ["forged-state"]
