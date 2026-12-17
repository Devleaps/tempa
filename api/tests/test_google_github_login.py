"""Login with Google and GitHub through tempa-api, for tempa-web and the device page (TEMPA-062).

The providers are fakes that check what tempa-api sends them (redirect URI, PKCE verifier against the
challenge, nonce) and return a `ProviderIdentity`. tempa-web's part is played by the test: it starts with its
own state and PKCE pair, follows the redirects and redeems the login code at `POST /v1/auth/token`.
"""

import base64
import hashlib
import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.providers import get_login_providers
from tempa_api.config import Settings
from tempa_api.db.models import (
    Account,
    AuditLog,
    ConfigVersion,
    DeviceAuthorization,
    Identity,
    Invitation,
    Member,
    Node,
    Tenant,
    TenantDomain,
    User,
)
from tempa_api.routes.device import DEVICE_GRANT, get_code_exchanger
from tempa_api.services.accounts import sign_in
from tempa_api.services.tenant_status import SUSPENDED_MESSAGE
from tests.auth_helpers import (
    ACME_ENTRA_TENANT,
    ENTRA_TENANT,
    DirectoriesVerifier,
    auth,
    confirm_device,
    confirmed,
    entra_token,
)
from tests.conftest import publish_config
from tests.test_device_auth import FakeEntra
from tests.test_memberships import OWNER
from tests.test_tenant_isolation import acme_config

SECRET = "test-token-secret-0123456789abcdef-xyz"
WEB = "https://web.tempa.test"
DOMAIN = "acme-corp.com"


@dataclass
class FakeProvider:
    """Google or GitHub: the authorize URL carries the state; the exchange checks PKCE and the nonce."""

    name: str
    label: str
    identity: ProviderIdentity | None = None
    challenges: dict[str, tuple[str, str]] = field(default_factory=dict)
    """state -> (code challenge, nonce), as sent to the authorize URL."""
    redirects: list[str] = field(default_factory=list)

    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str) -> str:
        self.challenges[state] = (code_challenge, nonce)
        self.redirects.append(redirect_uri)
        return f"https://idp.example/{self.name}/authorize?state={state}"

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> ProviderIdentity:
        assert code == "the-code"
        assert redirect_uri == f"https://tempa.test/v1/auth/{self.name}/callback"
        assert any(
            challenge == s256(code_verifier) and sent_nonce == nonce
            for challenge, sent_nonce in self.challenges.values()
        ), "PKCE verifier or nonce does not match the authorize request"
        assert self.identity is not None
        return self.identity


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def google_login(
    email: str = f"ann@{DOMAIN}", *, verified: bool = True, hd: str | None = DOMAIN, subject: str = "g-ann"
) -> ProviderIdentity:
    return ProviderIdentity("google", subject, email, verified, name="Ann", hosted_domain=hd)


def github_login(
    email: str = f"ann@{DOMAIN}", *, verified: bool = True, subject: str = "4242"
) -> ProviderIdentity:
    return ProviderIdentity("github", subject, email, verified, name="ann")


@dataclass
class Providers:
    google: FakeProvider
    github: FakeProvider


@pytest.fixture
def providers(app: FastAPI, settings: Settings) -> Providers:
    settings.token_secret = SECRET
    settings.web_url = WEB
    fakes = Providers(FakeProvider("google", "Google", google_login()), FakeProvider("github", "GitHub"))
    app.dependency_overrides[get_login_providers] = lambda: {"google": fakes.google, "github": fakes.github}
    return fakes


@pytest.fixture
def https(app: FastAPI) -> Iterator[TestClient]:
    """The sign-in cookie is Secure on an https public URL: the browser here speaks https."""
    with TestClient(app, base_url="https://tempa.test") as c:
        yield c


@pytest.fixture
def acme(db: Session, published: ConfigVersion, tmp_path: Path) -> None:
    """devleaps (the home tenant) and acme, both with a live config, neither with anyone in it yet."""
    db.add(Tenant(id="acme", name="Acme", platform_settings={}))
    db.commit()
    publish_config(db, acme_config(tmp_path), sha="acme-1")


def member(owner_engine: Engine, login: ProviderIdentity, tenant: str) -> None:
    """The person has signed in to `tenant` before (a membership without roles)."""
    with Session(owner_engine) as session:
        sign_in(session, login, tenant)
        session.commit()


def verified_domain(db: Session, tenant: str, policy: str = "join", node: str = "team-data") -> None:
    node_id = db.scalar(select(Node.id).where(Node.tenant_id == tenant, Node.key == node))
    db.add(
        TenantDomain(
            tenant_id=tenant,
            domain=DOMAIN,
            token="t",
            status="verified",
            join_policy=policy,
            default_node_id=node_id,
            created_by="owner@acme.example",
        )
    )
    db.commit()


@dataclass
class WebLogin:
    """What tempa-web holds during one sign-in: its own state and PKCE verifier."""

    state: str = "web-state-0123456789"
    verifier: str = "web-verifier-0123456789-0123456789-0123456789"


def web_start(client: TestClient, provider: str, **params: str) -> tuple[WebLogin, str]:
    """tempa-web sends the browser to tempa-api's start; returns the provider's state."""
    web = WebLogin()
    response = client.get(
        f"/v1/auth/{provider}/start",
        params={"state": web.state, "code_challenge": s256(web.verifier)} | params,
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith(f"https://idp.example/{provider}/authorize")
    return web, parse_qs(urlparse(response.headers["location"]).query)["state"][0]


def back_from_provider(client: TestClient, provider: str, state: str, **params: str) -> Any:
    return client.get(
        f"/v1/auth/{provider}/callback",
        params={"state": state, "code": "the-code"} | params,
        follow_redirects=False,
    )


def to_web(response: Any, web: WebLogin) -> dict[str, str]:
    """tempa-api's redirect back to tempa-web: the query, after checking it goes to the exact callback."""
    assert response.status_code == 303, response.text
    location = urlparse(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == f"{WEB}/api/auth/provider/callback"
    query = {k: v[0] for k, v in parse_qs(location.query).items()}
    assert query["state"] == web.state
    return query


def redeem(client: TestClient, code: str, verifier: str) -> Any:
    return client.post(
        "/v1/auth/token", data={"grant_type": "authorization_code", "code": code, "code_verifier": verifier}
    )


def web_sign_in(client: TestClient, provider: str = "google", **params: str) -> dict[str, Any]:
    """The whole tempa-web sign-in; the token response."""
    web, state = web_start(client, provider, **params)
    query = to_web(back_from_provider(client, provider, state), web)
    assert "code" in query, query
    response = redeem(client, query["code"], web.verifier)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def web_error(client: TestClient, provider: str = "google", **params: str) -> str:
    web, state = web_start(client, provider, **params)
    query = to_web(back_from_provider(client, provider, state), web)
    assert "code" not in query
    return query["error"]


def identities(db: Session) -> int:
    db.expire_all()
    return int(db.scalar(select(func.count()).select_from(Identity)) or 0)


# --- configuration ---------------------------------------------------------------------------------------


def test_unconfigured_providers_are_hidden_and_their_routes_404(
    https: TestClient, settings: Settings
) -> None:
    assert https.get("/v1/auth/providers").json() == {"providers": []}
    for path in ("/v1/auth/google/start", "/v1/auth/github/callback?state=x&code=y"):
        assert https.get(path, follow_redirects=False).status_code == 404
    assert (
        https.post("/v1/auth/token", data={"grant_type": "refresh_token", "refresh_token": "x"}).status_code
        == 404
    )


def test_configured_providers_are_listed(https: TestClient, providers: Providers) -> None:
    assert https.get("/v1/auth/providers").json() == {
        "providers": [{"id": "google", "name": "Google"}, {"id": "github", "name": "GitHub"}]
    }
    assert https.get("/v1/auth/entra/start", follow_redirects=False).status_code == 404


def test_only_configured_providers_from_the_real_settings(https: TestClient, settings: Settings) -> None:
    settings.token_secret = SECRET
    settings.github_client_id = "hid"
    settings.github_client_secret = SecretStr("hsecret")
    assert [p["id"] for p in https.get("/v1/auth/providers").json()["providers"]] == ["github"]
    assert https.get("/v1/auth/google/start", follow_redirects=False).status_code == 404
    response = https.get(
        "/v1/auth/github/start",
        params={"state": "s" * 20, "code_challenge": "c" * 43},
        follow_redirects=False,
    )
    location = urlparse(response.headers["location"])
    assert location.netloc == "github.com"
    assert parse_qs(location.query)["redirect_uri"] == ["https://tempa.test/v1/auth/github/callback"]


# --- tempa-web: tenant selection -------------------------------------------------------------------------


def test_nobody_without_a_tenant_gets_in_and_nothing_is_created(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    assert web_error(https) == "no_organisation"
    assert identities(db) == 0
    assert db.scalar(select(func.count()).select_from(Tenant)) == 1  # never creates a tenant


def test_one_membership_signs_in_there(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    tokens = web_sign_in(https)
    assert tokens["tenant"] == "acme" and tokens["user"]["email"] == f"ann@{DOMAIN}"
    assert tokens["token_type"] == "Bearer" and tokens["expires_in"] == 3600
    me = https.get("/v1/me", headers=auth(tokens["access_token"])).json()
    assert me["tenant"] == "acme" and me["email"] == f"ann@{DOMAIN}" and me["operator"] is False
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    assert claims["typ"] == "user" and claims["tid"] == "acme" and claims["idp"] == "google"
    assert claims["sub"] == tokens["user"]["id"]
    assert providers.google.redirects == ["https://tempa.test/v1/auth/google/callback"]


def test_several_memberships_ask_which_one(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine
) -> None:
    member(owner_engine, google_login(), "acme")
    member(owner_engine, google_login(), "devleaps")
    web, state = web_start(https, "google")
    page = back_from_provider(https, "google", state)
    assert page.status_code == 200 and "Choose an organisation" in page.text
    assert 'value="acme"' in page.text and 'value="devleaps"' in page.text

    refused = https.post("/v1/auth/choose", data={"tenant": "elsewhere"}, follow_redirects=False)
    assert to_web(refused, web)["error"] == "not_a_member"

    web, state = web_start(https, "google")
    back_from_provider(https, "google", state)
    chosen = https.post("/v1/auth/choose", data={"tenant": "devleaps"}, follow_redirects=False)
    tokens = redeem(https, to_web(chosen, web)["code"], web.verifier).json()
    assert tokens["tenant"] == "devleaps"


def test_the_choice_needs_the_browser_that_signed_in(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, app: FastAPI
) -> None:
    member(owner_engine, google_login(), "acme")
    member(owner_engine, google_login(), "devleaps")
    _, state = web_start(https, "google")
    back_from_provider(https, "google", state)
    https.cookies.clear()  # another browser posts the choice
    response = https.post("/v1/auth/choose", data={"tenant": "acme"}, follow_redirects=False)
    assert response.status_code == 400 and "could not be matched" in response.text


def test_a_requested_tenant_wins_when_the_person_belongs_to_it(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine
) -> None:
    member(owner_engine, google_login(), "acme")
    member(owner_engine, google_login(), "devleaps")
    assert web_sign_in(https, tenant="devleaps")["tenant"] == "devleaps"


def test_a_requested_tenant_is_refused_without_membership(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    assert web_error(https, tenant="devleaps") == "not_a_member"
    assert db.scalar(select(func.count()).select_from(User).where(User.tenant_id == "devleaps")) == 0


def invite(client: TestClient) -> str:
    """devleaps' owner invites ann@acme-corp.com to team-data; the token from the accept link."""
    response = client.post(
        "/v1/nodes/team-data/invitations",
        json={"email": f"ann@{DOMAIN}", "role": "team_lead"},
        headers=auth(OWNER),
    )
    assert response.status_code == 201, response.text
    return str(response.json()["accept_url"].rsplit("/", 1)[1])


def test_an_invite_selects_its_tenant_and_a_verified_address_accepts_it(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    token = invite(https)
    tokens = web_sign_in(https, invite=token)
    assert tokens["tenant"] == "devleaps"
    assert [(a["node"], a["role"], a["granted"]) for a in tokens["accepted"]] == [
        ("team-data", "team_lead", True)
    ]
    db.expire_all()
    assert db.scalar(select(Invitation.status)) == "accepted"


def test_an_invite_for_an_unverified_address_enters_its_tenant_without_accepting(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    providers.github.identity = github_login("someone@private.example", verified=False)
    token = invite(https)
    tokens = web_sign_in(https, "github", invite=token)
    assert tokens["tenant"] == "devleaps" and tokens["accepted"] == []
    # The invite page then accepts with the token (TEMPA-064), but a team lead invite for another address
    # only by that address (TEMPA-222): the person asks the inviter to invite their own.
    refused = https.post(
        "/v1/invitations/accept",
        json={"token": token, "confirm_mismatch": True},
        headers=auth(tokens["access_token"]),
    )
    assert refused.status_code == 403 and "ask owner@example.com to invite" in refused.json()["detail"]


# --- verified domains and the hd rule --------------------------------------------------------------------


def test_a_workspace_google_account_joins_through_the_verified_domain(
    https: TestClient, providers: Providers, acme: None, db: Session
) -> None:
    verified_domain(db, "acme")
    tokens = web_sign_in(https)
    assert tokens["tenant"] == "acme"
    me = https.get("/v1/me", headers=auth(tokens["access_token"])).json()
    assert [(r["node"], r["role"]) for r in me["roles"]] == [("team-data", "developer")]


@pytest.mark.parametrize(
    "login",
    [
        pytest.param(google_login(hd=None), id="personal Google account with the company address"),
        pytest.param(google_login(hd="other.example"), id="another Workspace"),
        pytest.param(google_login(verified=False), id="unverified Google address"),
        pytest.param(github_login(verified=False), id="unverified GitHub primary address"),
    ],
)
def test_no_domain_join_without_a_verified_address_and_the_hosted_domain(
    https: TestClient, providers: Providers, acme: None, db: Session, login: ProviderIdentity
) -> None:
    verified_domain(db, "acme")
    provider = providers.google if login.provider == "google" else providers.github
    provider.identity = login
    assert web_error(https, login.provider) == "no_organisation"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(User).where(User.tenant_id == "acme")) == 0


def test_a_verified_github_address_joins_through_the_domain(
    https: TestClient, providers: Providers, acme: None, db: Session
) -> None:
    verified_domain(db, "acme", policy="approval")
    providers.github.identity = github_login()
    # The request is sent; no tokens until it is approved (TEMPA-216).
    assert web_error(https, "github") == "join_pending"
    db.expire_all()
    user = db.scalar(select(User).where(User.tenant_id == "acme"))
    assert user is not None
    assert (
        db.scalar(select(func.count()).select_from(Member).where(Member.user_id == user.id)) == 0
    )  # pending


def test_the_hd_rule_applies_inside_sign_in_too(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    # A personal Google account that is already a member (no roles) never gets the domain's role either.
    member(owner_engine, google_login(hd=None), "acme")
    verified_domain(db, "acme")
    providers.google.identity = google_login(hd=None)
    tokens = web_sign_in(https)
    assert https.get("/v1/me", headers=auth(tokens["access_token"])).json()["roles"] == []


# --- linking ---------------------------------------------------------------------------------------------


def test_a_verified_address_of_an_account_never_links_a_new_login(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    """Before TEMPA-212 this linked the GitHub login into the account; now it is added from Your logins."""
    member(owner_engine, google_login(), "acme")
    providers.github.identity = github_login()
    assert web_error(https, "github") == "link_required"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Account)) == 1
    assert identities(db) == 1
    assert db.scalar(select(AuditLog.action).where(AuditLog.action == "account.link")) is None


def test_an_unverified_address_never_links(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    providers.github.identity = github_login(verified=False)
    assert web_error(https, "github") == "no_organisation"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Account)) == 1
    assert identities(db) == 1  # the GitHub login was not stored either


# --- suspended tenants -----------------------------------------------------------------------------------


def test_a_suspended_tenant_is_refused(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    db.execute(update(Tenant).where(Tenant.id == "acme").values(status="suspended"))
    db.commit()
    assert web_error(https) == "suspended"


def test_a_suspended_tenant_is_greyed_out_in_the_choice(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    member(owner_engine, google_login(), "devleaps")
    db.execute(update(Tenant).where(Tenant.id == "acme").values(status="suspended"))
    db.commit()
    web, state = web_start(https, "google")
    page = back_from_provider(https, "google", state).text
    assert "Acme (acme), suspended" in page and 'value="acme"' not in page
    response = https.post("/v1/auth/choose", data={"tenant": "acme"}, follow_redirects=False)
    assert to_web(response, web)["error"] == "suspended"


# --- the flow's own checks -------------------------------------------------------------------------------


def test_the_callback_needs_the_state_and_cookie_of_this_browser(
    https: TestClient, providers: Providers, app: FastAPI
) -> None:
    _, state = web_start(https, "google")
    assert back_from_provider(https, "google", "forged-state").status_code == 400
    assert back_from_provider(https, "github", state).status_code == 400  # another provider's callback
    https.cookies.clear()  # another browser: the provider's redirect without this browser's cookie
    assert back_from_provider(https, "google", state).status_code == 400


def test_a_forged_callback_does_not_end_the_pending_sign_in(https: TestClient, providers: Providers) -> None:
    web, state = web_start(https, "google")
    assert back_from_provider(https, "google", "forged-state").status_code == 400
    assert to_web(back_from_provider(https, "google", state), web)["error"] == "no_organisation"


def test_a_cancelled_sign_in_goes_back_to_tempa_web(https: TestClient, providers: Providers) -> None:
    web, state = web_start(https, "google")
    response = https.get(
        "/v1/auth/google/callback", params={"state": state, "error": "access_denied"}, follow_redirects=False
    )
    assert to_web(response, web)["error"] == "cancelled"


def test_start_needs_tempa_webs_state_and_s256_challenge(https: TestClient, providers: Providers) -> None:
    for params in (
        {},
        {"state": "short", "code_challenge": "c" * 43},
        {"state": "s" * 20, "code_challenge": "x"},
    ):
        assert https.get("/v1/auth/google/start", params=params, follow_redirects=False).status_code == 400


def test_the_login_code_needs_the_verifier_and_works_once(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine
) -> None:
    member(owner_engine, google_login(), "acme")
    web, state = web_start(https, "google")
    code = to_web(back_from_provider(https, "google", state), web)["code"]
    wrong = redeem(https, code, "another-verifier-0123456789-0123456789-01234")
    assert wrong.status_code == 400 and wrong.json()["error"] == "invalid_grant"
    assert redeem(https, code, web.verifier).status_code == 200
    again = redeem(https, code, web.verifier)
    assert again.status_code == 400 and "already used" in again.json()["error_description"]


def test_no_token_or_code_is_logged(
    https: TestClient,
    providers: Providers,
    acme: None,
    owner_engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    member(owner_engine, google_login(), "acme")
    caplog.set_level(logging.DEBUG)
    web, state = web_start(https, "google")
    code = to_web(back_from_provider(https, "google", state), web)["code"]
    tokens = redeem(https, code, web.verifier).json()
    for secret in (code, tokens["access_token"], tokens["refresh_token"], web.verifier):
        assert secret not in caplog.text


def test_the_callback_is_rate_limited_per_address(
    https: TestClient, providers: Providers, settings: Settings
) -> None:
    settings.limit_signin_ip_per_minute = 2
    _, state = web_start(https, "google")  # 1
    assert back_from_provider(https, "google", state).status_code == 303  # 2
    limited = back_from_provider(https, "google", state)
    assert limited.status_code == 429 and "Retry-After" in limited.headers
    # tempa-web's server calls these for all its users from one address: not limited per address.
    assert https.get("/v1/auth/providers").status_code == 200
    token = https.post("/v1/auth/token", data={"grant_type": "refresh_token", "refresh_token": "x"})
    assert token.status_code == 401


# --- the user access token in the API --------------------------------------------------------------------


@pytest.fixture
def signed_in(https: TestClient, providers: Providers, acme: None, owner_engine: Engine) -> dict[str, Any]:
    member(owner_engine, google_login(), "acme")
    member(owner_engine, google_login(), "devleaps")
    return web_sign_in(https, tenant="acme")


def test_the_user_token_works_and_switches_tenants_like_entra(
    https: TestClient, signed_in: dict[str, Any], db: Session
) -> None:
    token = signed_in["access_token"]
    assert https.get("/v1/me", headers=auth(token)).json()["tenant"] == "acme"
    switched = https.get("/v1/me", headers=auth(token) | {"X-Tempa-Tenant": "devleaps"}).json()
    assert switched["tenant"] == "devleaps" and switched["signin_tenant"] == "acme"
    tenants = https.get("/v1/me/tenants", headers=auth(token)).json()
    assert [t["id"] for t in tenants["tenants"]] == ["acme", "devleaps"]
    db.add(Tenant(id="other", name="Other", platform_settings={}))
    db.commit()
    assert https.get("/v1/me", headers=auth(token) | {"X-Tempa-Tenant": "other"}).status_code == 403


def test_expired_forged_and_wrong_kind_tokens_are_refused(
    https: TestClient, signed_in: dict[str, Any], settings: Settings
) -> None:
    claims = jwt.decode(signed_in["access_token"], options={"verify_signature": False})
    expired = jwt.encode(claims | {"exp": int(time.time()) - 5}, SECRET, algorithm="HS256")
    forged = jwt.encode(claims, "another-secret-0123456789abcdefghijklmn", algorithm="HS256")
    for token in (expired, forged, signed_in["refresh_token"]):
        assert https.get("/v1/me", headers=auth(token)).status_code == 401
    # A user token for a user of another tenant (same claims, other tid) finds nobody there.
    moved = jwt.encode(claims | {"tid": "devleaps"}, SECRET, algorithm="HS256")
    assert https.get("/v1/me", headers=auth(moved)).status_code == 401


def test_the_refresh_token_renews_until_the_tenant_is_suspended(
    https: TestClient, signed_in: dict[str, Any], db: Session
) -> None:
    fresh = https.post(
        "/v1/auth/token", data={"grant_type": "refresh_token", "refresh_token": signed_in["refresh_token"]}
    )
    assert fresh.status_code == 200 and fresh.json()["tenant"] == "acme"
    assert https.get("/v1/me", headers=auth(fresh.json()["access_token"])).status_code == 200
    db.execute(update(Tenant).where(Tenant.id == "acme").values(status="suspended"))
    db.commit()
    refused = https.post(
        "/v1/auth/token", data={"grant_type": "refresh_token", "refresh_token": signed_in["refresh_token"]}
    )
    assert refused.status_code == 403 and refused.json()["error"] == "access_denied"
    me = https.get("/v1/me", headers=auth(signed_in["access_token"]))
    assert me.status_code == 403 and me.json()["detail"] == SUSPENDED_MESSAGE


def test_a_removed_user_loses_access(https: TestClient, signed_in: dict[str, Any], db: Session) -> None:
    db.execute(update(User).where(User.tenant_id == "acme").values(account_id=None))
    db.commit()
    assert https.get("/v1/me", headers=auth(signed_in["access_token"])).status_code == 401
    refreshed = https.post(
        "/v1/auth/token", data={"grant_type": "refresh_token", "refresh_token": signed_in["refresh_token"]}
    )
    assert refreshed.status_code == 401


def test_entra_tokens_still_work_beside_user_tokens(
    https: TestClient, signed_in: dict[str, Any], published: ConfigVersion
) -> None:
    me = https.get("/v1/me", headers=auth(OWNER)).json()
    assert me["tenant"] == "devleaps" and me["email"] == "owner@example.com"


# --- bootstrap admins: the operators' rule ---------------------------------------------------------------

PLATFORM_OWNER = {"node": "devleaps", "path": "devleaps", "role": "platform_owner"}


def roles(client: TestClient, token: str, tenant: str | None = None) -> list[dict[str, str]]:
    headers = auth(token) | ({"X-Tempa-Tenant": tenant} if tenant else {})
    response = client.get("/v1/me", headers=headers)
    assert response.status_code == 200, response.text
    result: list[dict[str, str]] = response.json()["roles"]
    return result


def test_a_google_sign_in_with_a_bootstrap_address_is_no_platform_owner(
    https: TestClient,
    providers: Providers,
    published: ConfigVersion,
    owner_engine: Engine,
    settings: Settings,
) -> None:
    settings.bootstrap_admins = [f"ann@{DOMAIN}"]
    member(owner_engine, google_login(), "devleaps")
    tokens = web_sign_in(https)
    assert tokens["tenant"] == "devleaps"
    assert roles(https, tokens["access_token"]) == []


def test_a_domain_join_into_the_home_tenant_with_a_bootstrap_address_is_only_a_developer(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session, settings: Settings
) -> None:
    settings.bootstrap_admins = [f"ann@{DOMAIN}"]
    verified_domain(db, "devleaps")
    tokens = web_sign_in(https)
    assert tokens["tenant"] == "devleaps"
    assert [(r["node"], r["role"]) for r in roles(https, tokens["access_token"])] == [
        ("team-data", "developer")
    ]


def test_the_entra_home_directory_sign_in_is_still_the_bootstrap_admin(
    https: TestClient, providers: Providers, published: ConfigVersion, settings: Settings
) -> None:
    settings.bootstrap_admins = ["root@example.com"]
    assert roles(https, entra_token("root@example.com", [])) == [PLATFORM_OWNER]


def test_another_directory_of_the_home_tenant_gets_no_bootstrap_binding(
    https: TestClient, app: FastAPI, published: ConfigVersion, settings: Settings, db: Session
) -> None:
    """A second directory the home tenant claims could hand out any address (the operators' rule)."""
    settings.bootstrap_admins = ["root@example.com"]
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT
    )
    db.execute(
        update(Tenant)
        .where(Tenant.id == "devleaps")
        .values(platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]})
    )
    db.commit()
    assert (
        roles(https, entra_token("root@example.com", [], tenant=ACME_ENTRA_TENANT, oid="oid-other-directory"))
        == []
    )
    assert roles(https, entra_token("root@example.com", [])) == [PLATFORM_OWNER]


def test_a_switched_tenant_gets_no_bootstrap_binding(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    """acme lists the person as its bootstrap admin, but they signed in through Google to devleaps."""
    member(owner_engine, google_login(), "acme")
    member(owner_engine, google_login(), "devleaps")
    db.execute(
        update(Tenant)
        .where(Tenant.id == "acme")
        .values(platform_settings={"bootstrap_admins": [f"ann@{DOMAIN}"]})
    )
    db.commit()
    tokens = web_sign_in(https, tenant="devleaps")
    assert roles(https, tokens["access_token"], tenant="acme") == []


def test_a_device_token_gets_no_bootstrap_binding(
    https: TestClient, entra: FakeEntra, published: ConfigVersion, settings: Settings
) -> None:
    """Like operator rights: bootstrap ownership needs an interactive Entra sign-in, not a CLI login."""
    settings.token_secret = SECRET
    settings.bootstrap_admins = [entra.email]
    entra.groups = frozenset()
    code = device_code(https)
    https.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    state = entra.seen[-1]["state"]
    signed_in = https.get("/device/callback", params={"state": state, "code": "the-code"})
    assert confirm_device(https, signed_in.text).status_code == 200  # TEMPA-211
    tokens = https.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": code["device_code"]}
    ).json()
    assert roles(https, tokens["access_token"]) == []


# --- the device page -------------------------------------------------------------------------------------


@pytest.fixture
def entra(app: FastAPI) -> FakeEntra:
    fake = FakeEntra()
    app.dependency_overrides[get_code_exchanger] = lambda: fake
    return fake


def device_code(client: TestClient) -> dict[str, Any]:
    response = client.post("/v1/device/code", data={"device_name": "ann-mbp", "os": "darwin"})
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def device_sign_in(client: TestClient, user_code: str, provider: str) -> Any:
    """Enter the code, pick the provider, go through it; the page tempa-api shows at the end."""
    choice = client.post("/device", data={"user_code": user_code}, follow_redirects=False)
    assert choice.status_code == 200 and f'value="{provider}"' in choice.text
    to_start = client.post(
        "/device", data={"user_code": user_code, "provider": provider}, follow_redirects=False
    )
    assert to_start.status_code == 303
    start = client.get(to_start.headers["location"], follow_redirects=False)
    assert start.status_code == 303, start.text
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    return confirmed(client, back_from_provider(client, provider, state))


def test_the_device_page_offers_every_configured_login(
    https: TestClient, providers: Providers, entra: FakeEntra, published: ConfigVersion
) -> None:
    code = device_code(https)
    page = https.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False).text
    for label in ("Sign in with Microsoft", "Sign in with Google", "Sign in with GitHub"):
        assert label in page
    entra_redirect = https.post(
        "/device", data={"user_code": code["user_code"], "provider": "entra"}, follow_redirects=False
    )
    assert entra_redirect.headers["location"].startswith("https://login.example/authorize")


def test_a_device_signs_in_with_github(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    providers.github.identity = github_login()
    member(owner_engine, github_login(), "acme")
    code = device_code(https)
    page = device_sign_in(https, code["user_code"], "github")
    assert (
        page.status_code == 200
        and "ann-mbp is now signed in as <strong>ann@acme-corp.com</strong>" in page.text
    )
    tokens = https.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": code["device_code"]}
    ).json()
    assert tokens["tenant"] == "acme"
    assert https.get("/v1/me", headers=auth(tokens["access_token"])).json()["tenant"] == "acme"


def test_a_device_of_someone_in_two_tenants_asks_which_one(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine
) -> None:
    member(owner_engine, google_login(), "acme")
    member(owner_engine, google_login(), "devleaps")
    code = device_code(https)
    page = device_sign_in(https, code["user_code"], "google")
    assert "Choose an organisation" in page.text
    done = confirm_device(https, https.post("/v1/auth/choose", data={"tenant": "acme"}).text)
    assert done.status_code == 200 and "ann-mbp is now signed in" in done.text
    tokens = https.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": code["device_code"]}
    ).json()
    assert tokens["tenant"] == "acme"


def test_a_device_sign_in_without_a_tenant_stays_pending(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    code = device_code(https)
    page = device_sign_in(https, code["user_code"], "google")
    assert page.status_code == 403 and "not part of a Tempa organisation" in page.text
    db.expire_all()
    assert db.scalar(select(DeviceAuthorization.status)) == "pending"


def test_a_device_sign_in_into_a_suspended_tenant_is_refused(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    db.execute(update(Tenant).where(Tenant.id == "acme").values(status="suspended"))
    db.commit()
    code = device_code(https)
    page = device_sign_in(https, code["user_code"], "google")
    assert page.status_code == 403 and SUSPENDED_MESSAGE in page.text


def test_the_device_page_with_only_entra_goes_straight_to_entra(
    https: TestClient, entra: FakeEntra, settings: Settings
) -> None:
    settings.token_secret = SECRET
    code = device_code(https)
    response = https.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith("https://login.example/")
    assert (
        https.get(
            "/v1/auth/google/start", params={"device": code["user_code"]}, follow_redirects=False
        ).status_code
        == 404
    )


def test_an_unknown_device_code_is_refused_at_the_start(https: TestClient, providers: Providers) -> None:
    response = https.get("/v1/auth/google/start", params={"device": "BCDF-GHJK"}, follow_redirects=False)
    assert response.status_code == 400 and "unknown or has expired" in response.text


def test_signing_in_twice_reuses_the_account(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    first = web_sign_in(https)
    second = web_sign_in(https)
    assert first["user"]["id"] == second["user"]["id"]
    db.expire_all()
    assert identities(db) == 1
