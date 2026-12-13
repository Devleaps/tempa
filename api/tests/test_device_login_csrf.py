"""Device login CSRF (TEMPA-211): another site cannot approve the attacker's device as its visitor.

The attack: the attacker runs `tempa login` (a device code for "Your MacBook Pro"), then makes the victim's
browser enter that code: a page that auto-posts `/device`, a link to `/v1/auth/<provider>/start?device=`, or
the Microsoft sign-in link of the attacker's own browser. A provider that skips consent (GitHub for an app
already authorised, Entra single sign-on) used to approve the device without a click, and the attacker's
poll got the victim's tokens.
"""

from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tempa_api.auth.oidc import EntraOidc
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, DeviceAuthorization
from tempa_api.routes.device import DEVICE_GRANT, MAX_CODE_ENTRIES, get_code_exchanger
from tests.auth_helpers import ENTRA_TENANT, confirm_device, confirm_fields
from tests.test_device_auth import FakeEntra
from tests.test_email_login import configure
from tests.test_google_github_login import Providers, github_login, member
from tests.test_google_github_login import acme as acme  # noqa: F401 (fixture)
from tests.test_google_github_login import providers as providers  # noqa: F401 (fixture)

SECRET = "test-token-secret-0123456789abcdef-xyz"
CROSS_SITE = {"Sec-Fetch-Site": "cross-site"}


@pytest.fixture
def entra(app: FastAPI, settings: Settings) -> FakeEntra:
    settings.token_secret = SECRET
    fake = FakeEntra()
    app.dependency_overrides[get_code_exchanger] = lambda: fake
    return fake


@pytest.fixture
def victim(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url="https://tempa.test") as c:
        yield c


def other_browser(app: FastAPI) -> TestClient:
    """A second browser (its own cookies) on the app the `victim` client started."""
    return TestClient(app, base_url="https://tempa.test")


@pytest.fixture
def attacker(app: FastAPI, victim: TestClient) -> TestClient:
    return other_browser(app)


def device_code(client: TestClient) -> dict[str, Any]:
    response = client.post("/v1/device/code", data={"device_name": "Your MacBook Pro", "os": "darwin"})
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def poll(client: TestClient, device_code: str) -> dict[str, Any]:
    body: dict[str, Any] = client.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": device_code}
    ).json()
    return body


def status(db: Session) -> str | None:
    db.expire_all()
    return db.scalar(select(DeviceAuthorization.status))


def entra_sign_in(browser: TestClient, entra: FakeEntra, user_code: str) -> Any:
    entered = browser.post("/device", data={"user_code": user_code}, follow_redirects=False)
    assert entered.status_code == 303, entered.text
    state = parse_qs(urlparse(entered.headers["location"]).query)["state"][0]
    return browser.get("/device/callback", params={"state": state, "code": "the-code"})


# --- another site cannot start it ---------------------------------------------------------------------------


def test_a_cross_site_post_of_a_code_is_refused(
    victim: TestClient, attacker: TestClient, entra: FakeEntra, db: Session
) -> None:
    code = device_code(attacker)
    refused = victim.post(
        "/device", data={"user_code": code["user_code"]}, headers=CROSS_SITE, follow_redirects=False
    )
    assert refused.status_code == 403 and "Another website" in refused.text
    assert entra.seen == [] and "tempa_device" not in victim.cookies
    assert poll(attacker, code["device_code"])["error"] == "authorization_pending"


@pytest.mark.parametrize("provider", ["github", "google"])
def test_a_cross_site_link_to_a_provider_start_is_refused(
    provider: str, victim: TestClient, attacker: TestClient, providers: Providers
) -> None:
    code = device_code(attacker)
    refused = victim.get(
        f"/v1/auth/{provider}/start",
        params={"device": code["user_code"]},
        headers=CROSS_SITE,
        follow_redirects=False,
    )
    assert refused.status_code == 403
    assert providers.github.challenges == {} and providers.google.challenges == {}


def test_a_cross_site_email_start_for_a_device_is_refused(
    victim: TestClient, attacker: TestClient, settings: Settings, db: Session
) -> None:
    configure(settings)
    code = device_code(attacker)
    refused = victim.post(
        "/v1/auth/email/start",
        params={"device": code["user_code"]},
        data={"email": "ann@example.com"},
        headers=CROSS_SITE,
    )
    assert refused.status_code == 403
    assert status(db) == "pending"


def test_the_microsoft_callback_with_a_binding_for_another_code_is_refused(
    victim: TestClient, attacker: TestClient, entra: FakeEntra, published: ConfigVersion, db: Session
) -> None:
    """The victim entered a code of their own once; the binding is for that code, not the attacker's."""
    own = device_code(victim)
    victim.post("/device", data={"user_code": own["user_code"]}, follow_redirects=False)
    code = device_code(attacker)
    entered = attacker.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    state = parse_qs(urlparse(entered.headers["location"]).query)["state"][0]
    callback = victim.get("/device/callback", params={"state": state, "code": "the-code"})
    assert callback.status_code == 403
    assert poll(attacker, code["device_code"])["error"] == "authorization_pending"


def test_the_confirmation_cannot_be_a_get(
    victim: TestClient, entra: FakeEntra, published: ConfigVersion, db: Session
) -> None:
    code = device_code(victim)
    fields = confirm_fields(entra_sign_in(victim, entra, code["user_code"]).text)
    assert victim.get("/device/confirm", params=fields | {"decision": "approve"}).status_code == 405
    assert status(db) == "pending"


def test_microsoft_always_asks_which_account() -> None:
    url = EntraOidc(ENTRA_TENANT, "client", "secret").authorize_url(
        redirect_uri="https://tempa.test/device/callback", state="s", nonce="n", code_challenge="c"
    )
    assert parse_qs(urlparse(url).query)["prompt"] == ["select_account"]


def test_a_provider_start_for_a_code_this_browser_did_not_enter_is_refused(
    victim: TestClient, attacker: TestClient, providers: Providers
) -> None:
    """Typed or pasted (no Sec-Fetch-Site: cross-site), the link still needs the code entered here."""
    code = device_code(attacker)
    refused = victim.get(
        "/v1/auth/github/start", params={"device": code["user_code"]}, follow_redirects=False
    )
    assert refused.status_code == 403 and "not started on this browser" in refused.text
    assert providers.github.challenges == {}


@pytest.mark.parametrize("provider", ["github", "google", "entra"])
def test_a_cross_site_mcp_sign_in_start_is_refused(
    provider: str, victim: TestClient, providers: Providers, entra: FakeEntra
) -> None:
    refused = victim.get(
        f"/v1/auth/{provider}/start", params={"mcp": "anything"}, headers=CROSS_SITE, follow_redirects=False
    )
    assert refused.status_code == 403
    assert entra.seen == [] and providers.github.challenges == {} and providers.google.challenges == {}


def test_the_attackers_microsoft_link_does_not_sign_the_victim_in(
    victim: TestClient, attacker: TestClient, entra: FakeEntra, published: ConfigVersion, db: Session
) -> None:
    """The attacker enters their code in their own browser and sends the victim the Microsoft link; single
    sign-on brings the victim's browser back to the callback without a click."""
    code = device_code(attacker)
    entered = attacker.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    state = parse_qs(urlparse(entered.headers["location"]).query)["state"][0]
    callback = victim.get("/device/callback", params={"state": state, "code": "the-code"})
    assert callback.status_code == 403 and "Nothing was connected" in callback.text
    assert status(db) == "pending"
    assert db.scalar(select(DeviceAuthorization.user_id)) is None
    assert poll(attacker, code["device_code"])["error"] == "authorization_pending"


# --- a sign-in alone does not approve -----------------------------------------------------------------------


def test_a_sign_in_shows_a_confirmation_and_does_not_approve(
    victim: TestClient, entra: FakeEntra, published: ConfigVersion, db: Session
) -> None:
    code = device_code(victim)
    page = entra_sign_in(victim, entra, code["user_code"])
    assert page.status_code == 200, page.text
    text = page.text
    assert "Connect <strong>Your MacBook Pro</strong> (darwin) to <strong>" in text
    assert f"<code>{code['user_code']}</code>" in text and "requested from <code>testclient</code>" in text
    assert "Only continue if you just ran <code>tempa login</code> yourself" in text
    assert status(db) == "pending"
    assert poll(victim, code["device_code"])["error"] == "authorization_pending"


def test_the_confirmation_approves_the_device(
    victim: TestClient, entra: FakeEntra, published: ConfigVersion, db: Session
) -> None:
    code = device_code(victim)
    done = confirm_device(victim, entra_sign_in(victim, entra, code["user_code"]).text)
    assert done.status_code == 200 and "Your MacBook Pro is now signed in as" in done.text
    assert "access_token" in poll(victim, code["device_code"])
    db.expire_all()
    assert db.scalar(select(DeviceAuthorization.requested_ip)) is None  # not kept after the login


def test_cancel_on_the_confirmation_refuses_the_device(
    victim: TestClient, entra: FakeEntra, published: ConfigVersion, db: Session
) -> None:
    code = device_code(victim)
    cancelled = confirm_device(victim, entra_sign_in(victim, entra, code["user_code"]).text, "deny")
    assert cancelled.status_code == 200 and "was not connected" in cancelled.text
    assert poll(victim, code["device_code"])["error"] == "access_denied"


def test_a_cross_site_confirmation_is_refused(
    victim: TestClient, entra: FakeEntra, published: ConfigVersion, db: Session
) -> None:
    code = device_code(victim)
    fields = confirm_fields(entra_sign_in(victim, entra, code["user_code"]).text)
    refused = victim.post("/device/confirm", data=fields | {"decision": "approve"}, headers=CROSS_SITE)
    assert refused.status_code == 403
    assert status(db) == "pending"


def test_the_confirmation_needs_its_token_and_the_browser_that_entered_the_code(
    app: FastAPI,
    victim: TestClient,
    attacker: TestClient,
    entra: FakeEntra,
    published: ConfigVersion,
    db: Session,
) -> None:
    """The attacker entered the same code in their own browser too: they hold a binding for it, but not the
    token of the victim's confirmation page; the victim's token is useless without the victim's binding."""
    code = device_code(attacker)
    attacker.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    fields = confirm_fields(entra_sign_in(victim, entra, code["user_code"]).text)
    guessed = attacker.post(
        "/device/confirm", data=fields | {"token": "guessed", "decision": "approve"}, follow_redirects=False
    )
    assert guessed.status_code == 403
    unbound = other_browser(app).post("/device/confirm", data=fields | {"decision": "approve"})
    assert unbound.status_code == 403
    assert status(db) == "pending"
    assert poll(attacker, code["device_code"])["error"] == "authorization_pending"


def test_a_github_device_sign_in_also_waits_for_the_confirmation(
    victim: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    providers.github.identity = github_login()
    member(owner_engine, github_login(), "acme")
    code = device_code(victim)
    start = victim.post(
        "/device", data={"user_code": code["user_code"], "provider": "github"}, follow_redirects=False
    )
    to_github = victim.get(start.headers["location"], follow_redirects=False)
    assert to_github.status_code == 303, to_github.text
    state = parse_qs(urlparse(to_github.headers["location"]).query)["state"][0]
    page = victim.get("/v1/auth/github/callback", params={"state": state, "code": "the-code"})
    assert page.status_code == 200 and "Connect <strong>Your MacBook Pro</strong>" in page.text
    assert status(db) == "pending"
    assert confirm_device(victim, page.text).status_code == 200
    assert poll(victim, code["device_code"])["tenant"] == "acme"


# --- one code, a few entries (TEMPA-235) -----------------------------------------------------------------


def test_a_code_entered_too_often_is_refused_for_good(
    victim: TestClient, attacker: TestClient, entra: FakeEntra, db: Session
) -> None:
    """Its owner enters a code once or twice; many entries are someone else trying it in other browsers."""
    code = device_code(attacker)
    for _ in range(MAX_CODE_ENTRIES):
        entered = victim.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
        assert entered.status_code == 303, entered.text
    refused = victim.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    assert refused.status_code == 400 and "entered too often" in refused.text
    assert status(db) == "denied"
    assert poll(attacker, code["device_code"])["error"] == "access_denied"
    again = victim.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    assert again.status_code == 400 and "unknown or has expired" in again.text
