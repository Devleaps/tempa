"""No account linking at sign-in; Add a login from a signed-in session (TEMPA-212).

Before, a new login whose provider-verified e-mail matched an existing account joined that account on its own:
a former employee with the work address verified on a personal GitHub or Google account signed in to their
old account and kept its roles, Entra-group roles included.
"""

import uuid
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigVersion, Device, Identity, User
from tests.auth_helpers import auth, entra_token
from tests.test_google_github_login import (
    DOMAIN,
    WEB,
    Providers,
    back_from_provider,
    github_login,
    google_login,
    member,
    web_error,
    web_sign_in,
)
from tests.test_google_github_login import acme as acme  # noqa: F401 (fixture)
from tests.test_google_github_login import https as https  # noqa: F401 (fixture)
from tests.test_google_github_login import providers as providers  # noqa: F401 (fixture)

ANN = f"ann@{DOMAIN}"
CROSS_SITE = {"Sec-Fetch-Site": "cross-site"}


def identities(db: Session) -> list[tuple[str, str]]:
    db.expire_all()
    return sorted((i.provider, i.subject) for i in db.scalars(select(Identity)))


def roles(client: TestClient, token: str) -> set[str]:
    me = client.get("/v1/me", headers=auth(token))
    assert me.status_code == 200, me.text
    return {r["role"] for r in me.json()["roles"]}


def start_adding(client: TestClient, headers: dict[str, str], provider: str = "github") -> Any:
    """Add a login from the session `headers` belong to: up to the confirmation page."""
    started = client.post("/v1/me/logins/start", json={"provider": provider}, headers=headers)
    assert started.status_code == 200, started.text
    to_provider = client.get(started.json()["path"], follow_redirects=False)
    assert to_provider.status_code == 303, to_provider.text
    state = parse_qs(urlparse(to_provider.headers["location"]).query)["state"][0]
    return back_from_provider(client, provider, state)


def confirm_value(page: str) -> str:
    marker = 'name="confirm" value="'
    assert marker in page, page
    return page.split(marker, 1)[1].split('"', 1)[0]


def confirm(client: TestClient, page: str, decision: str = "add", **headers: str) -> Any:
    return client.post(
        "/v1/auth/link/confirm",
        data={"confirm": confirm_value(page), "decision": decision},
        headers=headers,
        follow_redirects=False,
    )


# --- no linking at sign-in --------------------------------------------------------------------------------


def test_a_personal_google_account_with_the_work_address_does_not_enter_the_account(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    """The probe: a personal Google account (no `hd`) with the verified work address of an account."""
    member(owner_engine, github_login(), "acme")
    before = identities(db)
    providers.google.identity = google_login(hd=None, subject="g-personal")
    assert web_error(https) == "link_required"
    assert identities(db) == before
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_a_new_github_login_with_the_address_of_an_account_is_refused(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    providers.github.identity = github_login(subject="9999")
    assert web_error(https, "github") == "link_required"
    assert ("github", "9999") not in identities(db)


def test_a_login_linked_before_does_not_carry_entra_group_roles(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    """The probe: an Entra platform owner's account also has a GitHub login (linked before TEMPA-212). Signing
    in with GitHub no longer brings the roles that only an Entra sign-in keeps up to date."""
    owner = entra_token(ANN, ["grp-platform-owners"])
    assert "platform_owner" in roles(https, owner)
    db.expire_all()
    user = db.scalar(select(User).where(User.email == ANN))
    assert user is not None and user.account_id is not None
    db.add(
        Identity(
            account_id=user.account_id, provider="github", subject="4242", email=ANN, email_verified=True
        )
    )
    db.commit()
    providers.github.identity = github_login()
    tokens = web_sign_in(https, "github", tenant="devleaps")
    assert "platform_owner" not in roles(https, tokens["access_token"])


def test_a_device_approved_by_another_login_carries_no_entra_group_roles(
    https: TestClient, published: ConfigVersion, db: Session, settings: Settings
) -> None:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    assert "platform_owner" in roles(https, entra_token(ANN, ["grp-platform-owners"]))
    db.expire_all()
    user = db.scalar(select(User).where(User.email == ANN))
    assert user is not None
    tokens = {}
    for provider in ("entra", "github"):
        device = Device(user_id=user.id, login_provider=provider)
        db.add(device)
        db.commit()
        tokens[provider] = issue_access_token(
            settings, user_id=user.id, device_id=device.id, tenant_id=user.tenant_id
        )
    assert "platform_owner" in roles(https, tokens["entra"])
    assert "platform_owner" not in roles(https, tokens["github"])


# --- add a login -----------------------------------------------------------------------------------------


def test_add_a_login_from_a_signed_in_session(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    session = web_sign_in(https)
    headers = auth(session["access_token"])
    providers.github.identity = github_login(subject="777")
    page = start_adding(https, headers)
    assert page.status_code == 200 and "Add your <strong>GitHub</strong> login" in page.text, page.text
    assert ("github", "777") not in identities(db)  # nothing before the confirmation
    added = confirm(https, page.text)
    assert added.status_code == 303 and added.headers["location"] == f"{WEB}/settings/logins?added=github"
    assert ("github", "777") in identities(db)
    listed = https.get("/v1/me/logins", headers=headers).json()
    assert sorted(login["provider"] for login in listed["logins"]) == ["github", "google"]
    assert web_sign_in(https, "github")["user"]["id"] == session["user"]["id"]
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "account.login_added"))
    assert entry is not None and entry.details == {"provider": "github"}


def test_adding_needs_a_browser_session(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session, settings: Settings
) -> None:
    assert https.post("/v1/me/logins/start", json={"provider": "github"}).status_code == 401
    member(owner_engine, google_login(), "acme")
    db.expire_all()
    user = db.scalar(select(User))
    assert user is not None
    device = Device(user_id=user.id, login_provider="google")
    db.add(device)
    db.commit()
    token = issue_access_token(settings, user_id=user.id, device_id=device.id, tenant_id=user.tenant_id)
    refused = https.post("/v1/me/logins/start", json={"provider": "github"}, headers=auth(token))
    assert refused.status_code == 403
    forged = https.get("/v1/auth/github/start", params={"link": "x.y.z"}, follow_redirects=False)
    assert forged.status_code == 400


def test_the_confirmation_needs_the_browser_of_the_sign_in_and_its_value(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session, app: Any
) -> None:
    member(owner_engine, google_login(), "acme")
    headers = auth(web_sign_in(https)["access_token"])
    providers.github.identity = github_login(subject="777")
    page = start_adding(https, headers).text
    assert confirm(https, page, **CROSS_SITE).status_code == 403
    elsewhere = TestClient(app, base_url="https://tempa.test")
    assert confirm(elsewhere, page).status_code == 400
    wrong = https.post(
        "/v1/auth/link/confirm", data={"confirm": "guess", "decision": "add"}, follow_redirects=False
    )
    assert wrong.status_code == 400
    cancelled = confirm(https, page, decision="cancel")
    assert cancelled.headers["location"] == f"{WEB}/settings/logins?link=cancelled"
    assert ("github", "777") not in identities(db)


def test_a_link_start_from_another_site_is_refused(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine
) -> None:
    member(owner_engine, google_login(), "acme")
    headers = auth(web_sign_in(https)["access_token"])
    path = https.post("/v1/me/logins/start", json={"provider": "github"}, headers=headers).json()["path"]
    assert https.get(path, headers=CROSS_SITE, follow_redirects=False).status_code == 403


def test_an_account_managed_through_entra_gets_only_an_entra_login(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    owner = auth(entra_token(ANN, ["grp-platform-owners"]))
    providers.github.identity = github_login(subject="777")
    page = start_adding(https, owner)
    refused = confirm(https, page.text)
    assert refused.status_code == 403 and "Microsoft Entra ID" in refused.text
    assert ("github", "777") not in identities(db)


def test_a_login_of_another_account_is_not_moved(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    member(owner_engine, github_login("bob@example.com", subject="b-1"), "acme")
    headers = auth(web_sign_in(https)["access_token"])
    providers.github.identity = github_login("bob@example.com", subject="b-1")
    refused = confirm(https, start_adding(https, headers).text)
    assert refused.status_code == 409 and "another Tempa account" in refused.text


# --- remove a login --------------------------------------------------------------------------------------


def test_remove_a_login_but_never_the_last(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    headers = auth(web_sign_in(https)["access_token"])
    [only] = https.get("/v1/me/logins", headers=headers).json()["logins"]
    last = https.delete(f"/v1/me/logins/{only['id']}", headers=headers)
    assert last.status_code == 409
    providers.github.identity = github_login(subject="777")
    confirm(https, start_adding(https, headers).text)
    github = next(
        login
        for login in https.get("/v1/me/logins", headers=headers).json()["logins"]
        if login["provider"] == "github"
    )
    assert https.delete(f"/v1/me/logins/{github['id']}", headers=headers).status_code == 200
    assert ("github", "777") not in identities(db)
    assert https.delete(f"/v1/me/logins/{uuid.uuid4()}", headers=headers).status_code == 404
    assert db.scalar(select(AuditLog).where(AuditLog.action == "account.login_removed")) is not None
