"""E-mail sign-in with a one-time link and code (TEMPA-063).

Mail never leaves the process: the transport is a recorder (through `get_mail_transport`), except for the SMTP
transport's own tests, which talk to a fake server on localhost or to a stand-in for `smtplib`. tempa-web's
part is played by the test, as in tests/test_google_github_login.py.
"""

import base64
import logging
import re
import smtplib
import socket
import socketserver
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tempa_api.auth import email_login
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import (
    ConfigVersion,
    DeviceAuthorization,
    EmailLogin,
    Identity,
    Invitation,
    Node,
    Tenant,
    User,
)
from tempa_api.mail import MailError, OutgoingMail, SmtpTransport, get_mail_transport, transport_for
from tempa_api.main import create_app
from tempa_api.routes.device import DEVICE_GRANT
from tests import auth_helpers
from tests.auth_helpers import PROD_HOST, PROD_KEK, auth, confirm_device
from tests.conftest import publish_config
from tests.test_google_github_login import (
    DOMAIN,
    SECRET,
    WEB,
    WebLogin,
    device_code,
    member,
    redeem,
    s256,
    to_web,
    verified_domain,
)
from tests.test_memberships import OWNER
from tests.test_tenant_isolation import acme_config

ANN = f"ann@{DOMAIN}"
STRANGER = "nobody@elsewhere.example"


class Recorder:
    name = "recorder"

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[OutgoingMail] = []
        self.fail = fail

    def send(self, mail: OutgoingMail, sender: str) -> None:
        if self.fail:
            raise MailError("SMTP smtp.test:587 failed (ConnectionRefusedError)")
        self.sent.append(mail)


def configure(settings: Settings) -> None:
    settings.token_secret = SECRET
    settings.web_url = WEB
    settings.mail_transport = "smtp"
    settings.smtp_host = "smtp.test"


@pytest.fixture
def outbox(app: FastAPI, settings: Settings) -> Recorder:
    """The e-mail sign-in on, as with SMTP; mail lands here."""
    configure(settings)
    recorder = Recorder()
    app.dependency_overrides[get_mail_transport] = lambda: recorder
    return recorder


@pytest.fixture
def https(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url="https://tempa.test") as c:
        yield c


@pytest.fixture
def acme(db: Session, published: ConfigVersion, tmp_path: Path) -> None:
    db.add(Tenant(id="acme", name="Acme", platform_settings={}))
    db.commit()
    publish_config(db, acme_config(tmp_path), sha="acme-1")


def email(address: str = ANN) -> ProviderIdentity:
    return email_login.identity(address)


def ask(client: TestClient, address: str = ANN, web: WebLogin | None = None, **params: str) -> Any:
    """tempa-web's form, sent on to tempa-api (the 307 keeps the POST and its `email` field)."""
    if "device" not in params:
        web = web or WebLogin()
        params = {"state": web.state, "code_challenge": s256(web.verifier)} | params
    return client.post("/v1/auth/email/start", params=params, data={"email": address}, follow_redirects=False)


@dataclass
class Mailed:
    token: str
    code: str
    link: str


def mailed(outbox: Recorder, to: str = ANN) -> Mailed:
    [mail] = [m for m in outbox.sent if m.to == to]
    link = re.search(r"https://\S+/v1/auth/email/callback\?token=\S+", mail.body)
    code = re.search(r"enter this code on that page: (\d{6})", mail.body)
    assert link and code, mail.body
    token = parse_qs(urlparse(link.group(0)).query)["token"][0]
    return Mailed(token, code.group(1), link.group(0))


def click(client: TestClient, link: Mailed) -> Any:
    return client.get("/v1/auth/email/callback", params={"token": link.token}, follow_redirects=False)


def enter(client: TestClient, code: str) -> Any:
    return client.post("/v1/auth/email/code", data={"code": code}, follow_redirects=False)


def finish(client: TestClient, response: Any, web: WebLogin) -> dict[str, Any]:
    query = to_web(response, web)
    assert "code" in query, query
    tokens = redeem(client, query["code"], web.verifier)
    assert tokens.status_code == 200, tokens.text
    body: dict[str, Any] = tokens.json()
    return body


def rows(db: Session) -> list[EmailLogin]:
    db.expire_all()
    return list(db.scalars(select(EmailLogin).order_by(EmailLogin.created_at)))


# --- configuration: offered only with a real transport -----------------------------------------------------


def test_off_without_a_real_transport(https: TestClient, settings: Settings) -> None:
    settings.token_secret = SECRET
    for transport, dev, on in [
        ("none", False, False),
        ("none", True, False),
        ("console", False, False),
        ("console", True, True),
        ("smtp", False, True),
        ("graph", False, True),  # TEMPA-196
    ]:
        settings.mail_transport = transport  # type: ignore[assignment]
        settings.smtp_host = "smtp.test"
        settings.email_login_dev = dev
        listed = [p["id"] for p in https.get("/v1/auth/providers").json()["providers"]]
        assert listed == (["email"] if on else []), (transport, dev)
        start = https.get("/v1/auth/email/start", params={"state": "s" * 20, "code_challenge": "c" * 43})
        assert start.status_code == (200 if on else 404), (transport, dev)
        for path in ("/v1/auth/email/callback?token=x",):
            assert https.get(path).status_code == (400 if on else 404)
        assert https.post("/v1/auth/email/code", data={"code": "123456"}).status_code == (400 if on else 404)
    settings.mail_transport = "smtp"
    settings.email_login = False  # SMTP for invites only
    assert https.get("/v1/auth/providers").json() == {"providers": []}
    assert https.post("/v1/auth/email/start", data={"email": ANN}).status_code == 404


def test_the_listing_shows_email_after_the_redirect_providers(https: TestClient, outbox: Recorder) -> None:
    assert https.get("/v1/auth/providers").json() == {"providers": [{"id": "email", "name": "E-mail"}]}
    # With only the e-mail sign-in, the token endpoint exists (tempa-web redeems its login codes there).
    refused = https.post("/v1/auth/token", data={"grant_type": "refresh_token", "refresh_token": "x"})
    assert refused.status_code == 401


def test_the_dev_console_mode_is_refused_on_a_production_host() -> None:
    with pytest.raises(ValidationError, match=f"TEMPA_EMAIL_LOGIN_DEV must not be set on {PROD_HOST}"):
        Settings(
            public_url=f"https://{PROD_HOST}",
            production_hosts=[PROD_HOST],
            secrets_kek=PROD_KEK,
            email_login_dev=True,
            mail_transport="console",
        )
    dev = Settings(
        public_url="https://tempa.dev.example.com",
        email_login_dev=True,
        mail_transport="console",
        token_secret=SECRET,
    )
    assert dev.email_login_on()
    # SMTP is fine in production; the console never offers the sign-in there.
    prd = Settings(
        public_url=f"https://{PROD_HOST}",
        production_hosts=[PROD_HOST],
        secrets_kek=PROD_KEK,
        mail_transport="smtp",
        smtp_host="smtp.test",
        token_secret=SECRET,
    )
    assert prd.email_login_on()
    assert not Settings(
        public_url=f"https://{PROD_HOST}",
        production_hosts=[PROD_HOST],
        secrets_kek=PROD_KEK,
        mail_transport="console",
    ).email_login_on()


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"mail_transport": "smtp"}, "needs TEMPA_SMTP_HOST"),
        (
            {"mail_transport": "smtp", "smtp_host": "h", "smtp_username": "u"},
            "set both TEMPA_SMTP_USERNAME and TEMPA_SMTP_PASSWORD",
        ),
        (
            {"mail_transport": "smtp", "smtp_host": "h", "smtp_password": SecretStr("p")},
            "set both TEMPA_SMTP_USERNAME and TEMPA_SMTP_PASSWORD",
        ),
        (
            {
                "mail_transport": "smtp",
                "smtp_host": "h",
                "smtp_username": "u",
                "smtp_password": SecretStr("p"),
                "smtp_security": "none",
            },
            "would send the SMTP password in clear",
        ),
        ({"mail_transport": "smtp", "smtp_host": "h"}, "e-mail sign-in needs TEMPA_TOKEN_SECRET"),
    ],
)
def test_half_a_mail_configuration_refuses_to_start(values: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(**values)
    # Without the token secret, SMTP for invites only still starts.
    Settings(mail_transport="smtp", smtp_host="h", email_login=False)


def test_the_smtp_settings_make_an_smtp_transport() -> None:
    settings = Settings(
        mail_transport="smtp",
        smtp_host="smtp.office365.com",
        smtp_username="tempa@example.com",
        smtp_password=SecretStr("hunter2-secret"),
        smtp_timeout_seconds=7,
        token_secret=SECRET,
    )
    transport = transport_for(settings)
    assert isinstance(transport, SmtpTransport)
    assert (transport.host, transport.port, transport.security, transport.timeout) == (
        "smtp.office365.com",
        587,
        "starttls",
        7,
    )
    assert transport.username == "tempa@example.com" and transport.password == "hunter2-secret"
    assert "hunter2" not in repr(transport) and "hunter2" not in repr(settings)


# --- signing in with the link or the code -------------------------------------------------------------------


def test_the_link_signs_in_with_a_verified_email_identity(
    https: TestClient, outbox: Recorder, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, email(), "acme")
    web = WebLogin()
    page = ask(https, web=web)
    assert page.status_code == 200 and "Check your e-mail" in page.text
    assert f"If <strong>{ANN}</strong> can sign in to Tempa, a link and a code are on their way" in page.text
    link = mailed(outbox)
    [mail] = outbox.sent
    assert mail.subject == "Your Tempa sign-in link" and "sign in to Tempa" in mail.body
    assert link.code not in mail.subject  # never on a lock screen's preview
    tokens = finish(https, click(https, link), web)
    assert tokens["tenant"] == "acme" and tokens["user"]["email"] == ANN
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    assert (claims["typ"], claims["idp"], claims["ids"]) == ("user", "email", ANN)
    me = https.get("/v1/me", headers=auth(tokens["access_token"])).json()
    assert me["tenant"] == "acme" and me["email"] == ANN
    db.expire_all()
    identity = db.scalar(select(Identity).where(Identity.provider == "email"))
    assert identity is not None and (identity.subject, identity.email_verified) == (ANN, True)


def test_the_code_signs_in_too(https: TestClient, outbox: Recorder, acme: None, owner_engine: Engine) -> None:
    member(owner_engine, email(), "acme")
    web = WebLogin()
    ask(https, web=web)
    code = mailed(outbox).code
    assert finish(https, enter(https, f" {code[:3]} {code[3:]} "), web)["tenant"] == "acme"


def test_the_address_is_normalised(
    https: TestClient, outbox: Recorder, acme: None, owner_engine: Engine
) -> None:
    member(owner_engine, email(), "acme")
    web = WebLogin()
    ask(https, "  Ann@ACME-corp.com ", web=web)
    assert finish(https, click(https, mailed(outbox)), web)["user"]["email"] == ANN


def test_an_existing_account_with_the_same_verified_address_gets_no_mail(
    https: TestClient, outbox: Recorder, acme: None, owner_engine: Engine, db: Session
) -> None:
    """Before TEMPA-212 the e-mail login was linked into the Google account; now a sign-in never links, so the
    address gets no mail (the page answers the same) and nothing is created."""
    google = ProviderIdentity("google", "g-ann", ANN, True, name="Ann", hosted_domain=DOMAIN)
    member(owner_engine, google, "acme")
    asked = ask(https)
    assert asked.status_code == 200 and "Check your e-mail" in asked.text
    assert outbox.sent == []
    db.expire_all()
    assert {i.provider for i in db.scalars(select(Identity))} == {"google"}
    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_several_memberships_ask_which_one(
    https: TestClient, outbox: Recorder, acme: None, owner_engine: Engine
) -> None:
    member(owner_engine, email(), "acme")
    member(owner_engine, email(), "devleaps")
    web = WebLogin()
    ask(https, web=web)
    page = click(https, mailed(outbox))
    assert page.status_code == 200 and "Choose an organisation" in page.text
    chosen = https.post("/v1/auth/choose", data={"tenant": "devleaps"}, follow_redirects=False)
    assert finish(https, chosen, web)["tenant"] == "devleaps"


def test_a_pending_invite_for_the_address_is_enough(
    https: TestClient, outbox: Recorder, published: ConfigVersion, db: Session
) -> None:
    created = https.post(
        "/v1/nodes/team-data/invitations", json={"email": ANN, "role": "team_lead"}, headers=auth(OWNER)
    )
    assert created.status_code == 201, created.text
    outbox.sent.clear()  # the invite's own mail
    web = WebLogin()
    ask(https, web=web)  # no invite link: the address itself was invited
    tokens = finish(https, enter(https, mailed(outbox).code), web)
    assert tokens["tenant"] == "devleaps"
    assert [(a["node"], a["role"]) for a in tokens["accepted"]] == [("team-data", "team_lead")]
    db.expire_all()
    assert db.scalar(select(Invitation.status)) == "accepted"


def test_invites_from_several_tenants_ask_which_one(
    https: TestClient, outbox: Recorder, acme: None, db: Session
) -> None:
    for tenant, node in (("devleaps", "team-data"), ("acme", "team-data")):
        node_id = db.scalar(select(Node.id).where(Node.tenant_id == tenant, Node.key == node))
        db.add(
            Invitation(
                tenant_id=tenant,
                node_id=node_id,
                email=ANN,
                role="developer",
                token_hash=f"{tenant}-invite".ljust(64, "0"),
                invited_by="owner",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
    db.commit()
    web = WebLogin()
    ask(https, web=web)
    page = enter(https, mailed(outbox).code)
    assert page.status_code == 200 and "Choose an organisation" in page.text
    assert 'value="acme"' in page.text and 'value="devleaps"' in page.text
    chosen = https.post("/v1/auth/choose", data={"tenant": "acme"}, follow_redirects=False)
    tokens = finish(https, chosen, web)
    assert tokens["tenant"] == "acme" and [a["role"] for a in tokens["accepted"]] == ["developer"]


def test_a_verified_domain_with_joining_on_is_enough(
    https: TestClient, outbox: Recorder, acme: None, db: Session
) -> None:
    verified_domain(db, "acme")
    web = WebLogin()
    ask(https, web=web)
    tokens = finish(https, click(https, mailed(outbox)), web)
    assert tokens["tenant"] == "acme"
    me = https.get("/v1/me", headers=auth(tokens["access_token"])).json()
    assert [(r["node"], r["role"]) for r in me["roles"]] == [("team-data", "developer")]


def test_a_device_connects_with_the_code(
    https: TestClient, outbox: Recorder, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, email(), "acme")
    code = device_code(https)
    choice = https.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    assert choice.status_code == 200 and 'type="email"' in choice.text
    assert f'action="/v1/auth/email/start?device={code["user_code"]}"' in choice.text
    asked = ask(https, device=code["user_code"])
    assert asked.status_code == 200 and "Check your e-mail" in asked.text
    assert "connect a device to Tempa (tempa login)" in outbox.sent[0].body
    done = confirm_device(https, enter(https, mailed(outbox).code).text)  # TEMPA-211
    assert done.status_code == 200 and f"ann-mbp is now signed in as <strong>{ANN}</strong>" in done.text
    tokens = https.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": code["device_code"]}
    ).json()
    assert tokens["tenant"] == "acme"


def test_the_device_page_with_only_the_email_sign_in(
    https: TestClient, outbox: Recorder, published: ConfigVersion
) -> None:
    code = device_code(https)
    page = https.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    assert page.status_code == 200 and "Get a sign-in link by e-mail" in page.text
    assert 'name="provider"' not in page.text  # no other login to choose
    assert ask(https, device="BCDF-GHJK").status_code == 400  # an unknown device code


def test_the_get_start_shows_the_address_form(https: TestClient, outbox: Recorder) -> None:
    web = WebLogin()
    page = https.get(
        "/v1/auth/email/start", params={"state": web.state, "code_challenge": s256(web.verifier)}
    )
    assert page.status_code == 200 and 'name="email"' in page.text
    assert f"code_challenge={s256(web.verifier)}" in page.text
    # tempa-web's state and challenge are required:
    assert https.get("/v1/auth/email/start").status_code == 400


def test_another_site_cannot_ask_for_a_link_or_post_a_code(
    https: TestClient, outbox: Recorder, ann: None, db: Session
) -> None:
    """Another site would bind the person's browser to a request it made (login CSRF, or a device of its own
    approved by the person's click on the mailed link)."""
    cross = {"sec-fetch-site": "cross-site"}
    web = WebLogin()
    params = {"state": web.state, "code_challenge": s256(web.verifier)}
    refused = https.post("/v1/auth/email/start", params=params, data={"email": ANN}, headers=cross)
    assert refused.status_code == 403 and outbox.sent == [] and rows(db) == []
    assert "tempa_signin" not in refused.cookies
    for same in ("same-origin", "same-site", "none"):
        response = https.post(
            "/v1/auth/email/start", params=params, data={"email": ANN}, headers={"sec-fetch-site": same}
        )
        assert response.status_code == 200, same
    assert len(outbox.sent) == 3
    assert enter(https, "000000").status_code == 400
    assert https.post("/v1/auth/email/code", data={"code": "000000"}, headers=cross).status_code == 403


def test_not_an_address_shows_the_form_again(https: TestClient, outbox: Recorder, db: Session) -> None:
    response = ask(https, "not-an-address")
    assert response.status_code == 400 and "That is not an e-mail address." in response.text
    assert outbox.sent == [] and rows(db) == []


# --- single use, expiry, replicas, the browser --------------------------------------------------------------


@pytest.fixture
def ann(outbox: Recorder, acme: None, owner_engine: Engine) -> None:
    member(owner_engine, email(), "acme")


def test_a_link_and_its_code_work_once(https: TestClient, outbox: Recorder, ann: None) -> None:
    web = WebLogin()
    ask(https, web=web)
    link = mailed(outbox)
    finish(https, click(https, link), web)
    again = click(https, link)
    assert again.status_code == 400 and "expired or was already used" in again.text
    # The sign-in ended the cookie; a code from the same mail does nothing either.
    assert enter(https, link.code).status_code == 400


def test_the_code_after_the_link_is_refused_in_the_same_browser(
    https: TestClient, outbox: Recorder, ann: None, db: Session
) -> None:
    web = WebLogin()
    ask(https, web=web)
    link = mailed(outbox)
    cookies = dict(https.cookies)
    finish(https, click(https, link), web)
    https.cookies.update(cookies)  # the sign-in cookie, replayed
    response = enter(https, link.code)
    assert response.status_code == 400 and "expired or was already used" in response.text


def test_links_and_codes_expire_after_15_minutes(
    https: TestClient, outbox: Recorder, ann: None, db: Session
) -> None:
    asked_at = datetime.now(UTC)
    ask(https)
    link = mailed(outbox)
    [row] = rows(db)
    # The app's clock (created_at is the database's, which may differ a little).
    assert timedelta(minutes=15) <= row.expires_at - asked_at <= timedelta(minutes=15, seconds=5)
    db.execute(update(EmailLogin).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db.commit()
    assert "expired or was already used" in click(https, link).text
    assert "expired or was already used" in enter(https, link.code).text


def test_link_and_code_are_stored_hashed(https: TestClient, outbox: Recorder, ann: None, db: Session) -> None:
    ask(https)
    link = mailed(outbox)
    [row] = rows(db)
    stored = " ".join(str(v) for v in (row.token_hash, row.code_hash, row.email_hash))
    assert link.token not in stored and link.code not in stored
    assert row.email == ANN and ANN not in row.email_hash


def replica(settings: Settings, outbox: Recorder) -> FastAPI:
    """Another tempa-api process on the same database: its own rate limiter and memory, nothing shared."""
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
    app.dependency_overrides[get_mail_transport] = lambda: outbox
    return app


def test_no_replay_across_replicas(
    https: TestClient, outbox: Recorder, ann: None, settings: Settings
) -> None:
    web = WebLogin()
    ask(https, web=web)
    link = mailed(outbox)
    cookies = dict(https.cookies)
    with TestClient(replica(settings, outbox), base_url="https://tempa.test") as other:
        other.cookies.update(cookies)  # the same browser, routed to the other replica
        finish(other, click(other, link), web)
    https.cookies.update(cookies)
    replayed = click(https, link)
    assert replayed.status_code == 400 and "expired or was already used" in replayed.text


def test_two_replicas_racing_for_one_code_let_one_through(
    https: TestClient, outbox: Recorder, ann: None, settings: Settings
) -> None:
    ask(https)
    code = mailed(outbox).code
    cookies = dict(https.cookies)
    results: list[int] = []
    with (
        TestClient(replica(settings, outbox), base_url="https://tempa.test") as one,
        TestClient(replica(settings, outbox), base_url="https://tempa.test") as two,
    ):
        for client in (one, two):
            client.cookies.update(cookies)
        barrier = threading.Barrier(2)

        def race(client: TestClient) -> None:
            barrier.wait()
            results.append(enter(client, code).status_code)

        threads = [threading.Thread(target=race, args=(c,)) for c in (one, two)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
    assert sorted(results) == [303, 400]


def test_a_link_opened_in_another_browser_stays_valid(https: TestClient, outbox: Recorder, ann: None) -> None:
    web = WebLogin()
    ask(https, web=web)
    link = mailed(outbox)
    cookies = dict(https.cookies)
    https.cookies.clear()  # a phone, or a mail scanner following the link
    response = click(https, link)
    assert response.status_code == 400 and "only works in the browser where you asked" in response.text
    assert enter(https, link.code).status_code == 400  # no sign-in cookie, no code
    https.cookies.update(cookies)
    assert finish(https, click(https, link), web)["tenant"] == "acme"


def test_only_the_latest_request_of_a_browser_signs_in_there(
    https: TestClient, outbox: Recorder, ann: None
) -> None:
    web = WebLogin()
    ask(https, web=web)
    first = mailed(outbox)
    outbox.sent.clear()
    ask(https, web=web)
    second = mailed(outbox)
    assert "only works in the browser" in click(https, first).text
    assert finish(https, click(https, second), web)["tenant"] == "acme"


# --- no enumeration -----------------------------------------------------------------------------------------


def test_the_answer_is_the_same_and_no_mail_goes_to_an_address_without_a_tenant(
    https: TestClient, outbox: Recorder, ann: None, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    known = ask(https, ANN)
    unknown = ask(https, STRANGER)
    assert known.status_code == unknown.status_code == 200
    assert known.text.replace(ANN, "X") == unknown.text.replace(STRANGER, "X")
    assert set(known.cookies) == set(unknown.cookies) == {"tempa_signin"}
    assert [m.to for m in outbox.sent] == [ANN]
    # A row for both (the same lockout), but the stranger's address is not kept.
    assert [r.email for r in rows(db)] == [ANN, None]
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "no tenant reachable, no mail" in logged and STRANGER not in logged and ANN not in logged
    # Codes behave alike: "not right", then locked.
    for _ in range(4):
        assert "That code is not right." in enter(https, "000000").text


def test_a_requested_tenant_the_address_cannot_enter_gets_no_mail(
    https: TestClient, outbox: Recorder, ann: None
) -> None:
    assert ask(https, tenant="devleaps").status_code == 200
    assert outbox.sent == []


def test_a_failing_transport_changes_nothing_for_the_person(
    https: TestClient, app: FastAPI, ann: None, caplog: pytest.LogCaptureFixture
) -> None:
    app.dependency_overrides[get_mail_transport] = lambda: Recorder(fail=True)
    caplog.set_level(logging.DEBUG)
    response = ask(https)
    assert response.status_code == 200 and "Check your e-mail" in response.text
    failed = [r for r in caplog.records if "could not be sent" in r.getMessage()]
    assert len(failed) == 1 and ANN not in failed[0].getMessage()


def test_no_link_code_or_address_in_the_logs(
    https: TestClient, outbox: Recorder, ann: None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    web = WebLogin()
    ask(https, web=web)
    link = mailed(outbox)
    enter(https, "000000")
    finish(https, click(https, link), web)
    # tempa-api's own log lines (the test client's httpx logs the URLs it requests: the browser's side).
    logged = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("httpx"))
    assert "e-mail sign-in: link accepted" in logged
    for secret in (link.token, link.code, ANN):
        assert secret not in logged


# --- rate limits and lockout --------------------------------------------------------------------------------


def test_five_wrong_codes_lock_the_request(
    https: TestClient, outbox: Recorder, ann: None, db: Session
) -> None:
    ask(https)
    link = mailed(outbox)
    for left in (4, 3, 2, 1):
        assert f"That code is not right. {left} tr" in enter(https, "000000").text
    assert "Too many wrong codes" in enter(https, "000000").text
    assert "Too many wrong codes" in enter(https, link.code).text
    assert "Too many wrong codes" in click(https, link).text
    assert [r.attempts for r in rows(db)] == [5]


def test_an_address_takes_at_most_20_wrong_codes_a_day(
    https: TestClient, outbox: Recorder, ann: None, db: Session, settings: Settings
) -> None:
    for _ in range(4):
        db.add(
            EmailLogin(
                email_hash=email_login.address_hash(settings, ANN),
                token_hash=f"old-{_}".ljust(64, "0"),
                code_hash="x" * 64,
                attempts=5,
                expires_at=datetime.now(UTC),
            )
        )
    db.commit()
    web = WebLogin()
    ask(https, web=web)
    link = mailed(outbox)
    assert "Too many wrong codes for this address today" in enter(https, link.code).text
    assert finish(https, click(https, link), web)["tenant"] == "acme"  # the link still works


def test_requests_are_limited_per_address_and_per_client_address(
    https: TestClient, outbox: Recorder, ann: None, settings: Settings
) -> None:
    settings.limit_email_request_address_per_minute = 1
    settings.limit_email_request_ip_per_minute = 3
    assert ask(https, ANN).status_code == 200
    refused = ask(https, ANN.upper())
    assert refused.status_code == 429 and int(refused.headers["Retry-After"]) >= 1
    assert "Too many sign-in attempts" in refused.text
    assert len(outbox.sent) == 1
    assert ask(https, "a@elsewhere.example").status_code == 200
    assert ask(https, "b@elsewhere.example").status_code == 429  # the third from this client address


def test_codes_are_limited_per_client_address_and_per_address(
    https: TestClient, outbox: Recorder, ann: None, settings: Settings
) -> None:
    ask(https)
    settings.limit_email_code_address_per_minute = 2
    assert enter(https, "000000").status_code == 400
    assert enter(https, "000000").status_code == 400
    assert enter(https, "000000").status_code == 429
    settings.limit_email_code_address_per_minute = 0
    settings.limit_email_code_ip_per_minute = 1  # one left in the bucket, then none
    assert https.get("/v1/auth/email/callback", params={"token": "x"}).status_code == 400
    assert https.get("/v1/auth/email/callback", params={"token": "x"}).status_code == 429


def test_old_requests_are_deleted_a_day_after_they_expire(
    https: TestClient, outbox: Recorder, ann: None, db: Session, settings: Settings
) -> None:
    db.add(
        EmailLogin(
            email_hash="h" * 64,
            email="old@acme-corp.com",
            token_hash="t" * 64,
            code_hash="c" * 64,
            expires_at=datetime.now(UTC) - timedelta(days=1, minutes=1),
        )
    )
    db.commit()
    ask(https)
    assert [r.email for r in rows(db)] == [ANN]


def test_the_table_is_reachable_in_the_system_context_only(owner_engine: Engine, db: Session) -> None:
    db.add(
        EmailLogin(email_hash="h" * 64, token_hash="t" * 64, code_hash="c" * 64, expires_at=datetime.now(UTC))
    )
    db.commit()
    with Session(owner_engine) as plain:
        plain.execute(text("SELECT set_config('tempa.tenant_id', 'devleaps', true)"))
        assert plain.scalar(select(func.count()).select_from(EmailLogin)) == 0


def test_a_device_sign_in_without_a_tenant_stays_pending(
    https: TestClient, outbox: Recorder, published: ConfigVersion, db: Session
) -> None:
    code = device_code(https)
    https.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)  # binds (TEMPA-211)
    assert ask(https, device=code["user_code"]).status_code == 200
    assert outbox.sent == []
    db.expire_all()
    assert db.scalar(select(DeviceAuthorization.status)) == "pending"


# --- the SMTP transport -------------------------------------------------------------------------------------


@dataclass
class FakeSmtp:
    """A tiny SMTP server on localhost: no STARTTLS, AUTH PLAIN. Records what it was sent."""

    username: str = "tempa"
    password: str = "s3cret-pass"
    lines: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    port: int = 0


class _Handler(socketserver.StreamRequestHandler):
    server: "_Server"

    def reply(self, line: str) -> None:
        self.wfile.write(f"{line}\r\n".encode())

    def handle(self) -> None:
        fake = self.server.fake
        self.reply("220 fake ESMTP")
        while raw := self.rfile.readline():
            line = raw.decode().rstrip("\r\n")
            fake.lines.append(line)
            verb = line.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                self.reply("250-fake.test")
                self.reply("250 AUTH PLAIN")
            elif verb == "AUTH":
                given = base64.b64decode(line.split()[2]).decode().split("\0")
                ok = given[1:] == [fake.username, fake.password]
                self.reply("235 ok" if ok else "535 5.7.8 authentication failed for " + given[2])
            elif verb in ("MAIL", "RCPT", "RSET", "NOOP"):
                self.reply("250 ok")
            elif verb == "DATA":
                self.reply("354 go on")
                data = []
                while (part := self.rfile.readline().decode()) != ".\r\n":
                    data.append(part)
                fake.messages.append("".join(data))
                self.reply("250 queued")
            elif verb == "QUIT":
                self.reply("221 bye")
                return
            else:
                self.reply("502 no")


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    fake: FakeSmtp


@pytest.fixture
def smtp_server() -> Iterator[FakeSmtp]:
    server = _Server(("127.0.0.1", 0), _Handler)
    server.fake = FakeSmtp(port=server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.fake
    server.shutdown()
    server.server_close()


MAIL = OutgoingMail(to=ANN, subject="Your Tempa sign-in link", body="Sign in: https://tempa.test/x\n")


def test_smtp_delivers_a_plain_text_mail(smtp_server: FakeSmtp) -> None:
    SmtpTransport("127.0.0.1", smtp_server.port, security="none", timeout=5).send(
        MAIL, "Tempa <no-reply@t.test>"
    )
    [message] = smtp_server.messages
    assert "From: Tempa <no-reply@t.test>" in message and f"To: {ANN}" in message
    assert "Subject: Your Tempa sign-in link" in message and "Auto-Submitted: auto-generated" in message
    assert "Message-ID: <" in message and "@t.test>" in message
    assert "Sign in: https://tempa.test/x" in message
    assert f"rcpt to:<{ANN}>" in [line.lower() for line in smtp_server.lines]


def test_smtp_logs_in_and_never_says_the_password(
    smtp_server: FakeSmtp, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    good = SmtpTransport("127.0.0.1", smtp_server.port, "none", "tempa", smtp_server.password, timeout=5)
    good.send(MAIL, "no-reply@t.test")
    assert len(smtp_server.messages) == 1
    bad = SmtpTransport("127.0.0.1", smtp_server.port, "none", "tempa", "wrong-password-value", timeout=5)
    with pytest.raises(MailError) as failed:
        bad.send(MAIL, "no-reply@t.test")
    assert str(failed.value) == f"SMTP 127.0.0.1:{smtp_server.port} refused (SMTPAuthenticationError 535)"
    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert smtp_server.password not in logged and "wrong-password-value" not in logged
    assert "wrong-password-value" not in repr(bad)


def test_starttls_is_required_and_never_falls_back_to_clear_text(smtp_server: FakeSmtp) -> None:
    transport = SmtpTransport("127.0.0.1", smtp_server.port, "starttls", "tempa", smtp_server.password, 5)
    with pytest.raises(MailError, match="SMTPNotSupportedError"):
        transport.send(MAIL, "no-reply@t.test")
    assert not any(line.upper().startswith("AUTH") for line in smtp_server.lines)
    assert smtp_server.messages == []


def test_smtp_times_out() -> None:
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(1)  # accepts the connection, never greets
    try:
        began = time.monotonic()
        # smtplib reports the read timeout during the greeting as a lost connection.
        with pytest.raises(MailError, match="SMTPServerDisconnected|TimeoutError"):
            SmtpTransport("127.0.0.1", silent.getsockname()[1], "none", timeout=0.5).send(MAIL, "a@t.test")
        assert time.monotonic() - began < 5
    finally:
        silent.close()


def test_smtp_unreachable_is_a_mail_error() -> None:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()  # nothing listens there
    with pytest.raises(MailError, match="ConnectionRefusedError"):
        SmtpTransport("127.0.0.1", port, "none", timeout=2).send(MAIL, "a@t.test")


class StandIn:
    """`smtplib.SMTP` / `SMTP_SSL` as seen from the transport: records the conversation's order."""

    calls: list[str] = []

    def __init__(self, host: str, port: int, timeout: float, context: Any = None) -> None:
        self.calls.append(f"connect {host}:{port} timeout={timeout} tls={context is not None}")

    def ehlo(self) -> None:
        self.calls.append("ehlo")

    def starttls(self, context: Any) -> None:
        assert context.verify_mode.name == "CERT_REQUIRED" and context.check_hostname
        self.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login {user}")

    def send_message(self, msg: Any) -> None:
        self.calls.append(f"send {msg['To']}")

    def quit(self) -> None:
        self.calls.append("quit")


def test_starttls_comes_before_the_login(monkeypatch: pytest.MonkeyPatch) -> None:
    StandIn.calls = []
    monkeypatch.setattr(smtplib, "SMTP", StandIn)
    SmtpTransport("smtp.office365.com", 587, "starttls", "tempa@example.com", "pw", 9).send(MAIL, "t@d.nl")
    assert StandIn.calls == [
        "connect smtp.office365.com:587 timeout=9 tls=False",
        "ehlo",
        "starttls",
        "ehlo",
        "login tempa@example.com",
        f"send {ANN}",
        "quit",
    ]


def test_implicit_tls_verifies_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    StandIn.calls = []
    monkeypatch.setattr(smtplib, "SMTP_SSL", StandIn)
    SmtpTransport("smtp.example.com", 465, "tls", "u", "pw", 9).send(MAIL, "t@d.nl")
    assert StandIn.calls[0] == "connect smtp.example.com:465 timeout=9 tls=True"
    assert "starttls" not in StandIn.calls and "login u" in StandIn.calls
