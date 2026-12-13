"""Choosing the tenant at sign-in (TEMPA-113).

`tempa login --tenant acme` asks for the tenant with the device code: the verification page names it and
approves the device for acme only when the person belongs there (or holds an invite for a verified address, or
may join through a verified domain; TEMPA-066/064/065 rules). A suspended tenant is refused; anyone else is
refused for good, so the CLI hears it at once. People whose Entra directory belongs to no tenant reach their
only tenant, or choose (TEMPA-061); their logins have no tenant of their own (`signin_tenant` null).

The order (`services/signin_tenant.py`): the tenant asked for > the directory's tenant > the account's only
tenant > the person chooses (> a verified domain).
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigVersion, Device, DeviceAuthorization, Invitation, Tenant, User
from tempa_api.routes.device import DEVICE_GRANT, get_code_exchanger
from tempa_api.services.signin_tenant import Enter, Refused, choose_tenant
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
from tests.test_device_auth import SECRET, FakeEntra, poll
from tests.test_tenant_isolation import acme_config

FREE_DIRECTORY = "cccccccc-dddd-eeee-ffff-000000000000"
"""An Entra directory no tenant claims: its people reach Tempa only through invites."""
CONSULTANT = entra_token("consultant@example.com", ["grp-platform-owners"], oid="oid-dev")
ACME_OWNER = entra_token("owner@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT)
FREELANCER = entra_token("free@lance.example", oid="oid-free", tenant=FREE_DIRECTORY)
"""From the unclaimed directory; the `freelancer` fixture makes FakeEntra sign in as the same identity."""


@pytest.fixture
def https(app: FastAPI) -> Iterator[TestClient]:
    """The sign-in cookie of a chosen tenant is Secure on an https public URL: the browser speaks https."""
    with TestClient(app, base_url="https://tempa.test") as c:
        yield c


@pytest.fixture
def two(app: FastAPI, https: TestClient, db: Session, published: ConfigVersion, tmp_path: Path) -> None:
    """devleaps (home) and acme, both live; the acme owner and the consultant signed in."""
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT, FREE_DIRECTORY
    )
    db.add(Tenant(id="acme", name="Acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.commit()
    publish_config(db, acme_config(tmp_path), sha="acme-1")
    for token in (ACME_OWNER, CONSULTANT):
        assert https.get("/v1/me", headers=auth(token)).status_code == 200


@pytest.fixture
def entra(app: FastAPI, settings: Settings) -> FakeEntra:
    settings.token_secret = SECRET
    fake = FakeEntra(email="consultant@example.com", groups=frozenset({"grp-platform-owners"}))
    app.dependency_overrides[get_code_exchanger] = lambda: fake
    return fake


def invite(client: TestClient, email: str, *, node: str = "team-data", by: str = ACME_OWNER) -> str:
    response = client.post(
        f"/v1/nodes/{node}/invitations", json={"email": email, "role": "developer"}, headers=auth(by)
    )
    assert response.status_code == 201, response.text
    return str(response.json()["accept_url"].rsplit("/", 1)[1])


def accept(client: TestClient, token: str, invite_token: str) -> None:
    response = client.post("/v1/invitations/accept", json={"token": invite_token}, headers=auth(token))
    assert response.status_code == 200, response.text


def start(client: TestClient, tenant: str | None = None) -> dict[str, Any]:
    data = {"device_name": "joost-mbp", "os": "darwin"} | ({"tenant": tenant} if tenant else {})
    response = client.post("/v1/device/code", data=data)
    assert response.status_code == 200, response.text
    return dict(response.json())


def enter_code(client: TestClient, user_code: str, provider: str | None = None) -> Any:
    data = {"user_code": user_code} | ({"provider": provider} if provider else {})
    return client.post("/device", data=data, follow_redirects=False)


def sign_in(client: TestClient, user_code: str) -> Any:
    """Continue to Entra (after the page named the tenant, when one was asked for) and come back."""
    response = enter_code(client, user_code, "entra")
    assert response.status_code == 303, response.text
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    return confirmed(client, client.get("/device/callback", params={"state": state, "code": "the-code"}))


def authorization(db: Session) -> DeviceAuthorization:
    db.expire_all()
    found = db.scalar(select(DeviceAuthorization).order_by(DeviceAuthorization.created_at.desc()))
    assert found is not None
    return found


def users_of(db: Session, email: str) -> dict[str, User]:
    db.expire_all()
    return {u.tenant_id: u for u in db.scalars(select(User).where(User.email == email))}


def suspend(db: Session, tenant: str) -> None:
    db.execute(update(Tenant).where(Tenant.id == tenant).values(status="suspended"))
    db.commit()


# --- tempa login --tenant: the tenant asked for before the sign-in ------------------------------------------


def test_the_device_code_carries_the_requested_tenant(
    https: TestClient, entra: FakeEntra, db: Session
) -> None:
    code = start(https, "acme")
    assert code["tenant"] == "acme"
    assert authorization(db).requested_tenant == "acme"
    assert "tenant" not in start(https)  # without --tenant: as before
    for bad in ("../acme", "a b", "-acme"):
        refused = https.post("/v1/device/code", data={"tenant": bad})
        assert refused.status_code == 400 and refused.json()["error"] == "invalid_request"
    assert https.post("/v1/device/code", data={"tenant": "x" * 65}).status_code == 422


def test_the_page_names_the_tenant_id_and_nothing_else(
    https: TestClient, two: None, entra: FakeEntra
) -> None:
    """TEMPA-235: the id the code asked for, never the tenant's name (a name oracle before sign-in)."""
    known = enter_code(https, start(https, "acme")["user_code"])
    assert known.status_code == 200
    assert "Connecting <strong>joost-mbp</strong> to <strong>acme</strong>." in known.text
    assert "Acme" not in known.text
    assert 'name="provider" value="entra"' in known.text and entra.seen == []  # no sign-in yet
    # An unknown tenant reads the same way: the page never says whether it exists.
    unknown = enter_code(https, start(https, "initech")["user_code"])
    assert unknown.status_code == 200
    assert "Connecting <strong>joost-mbp</strong> to <strong>initech</strong>." in unknown.text

    def without(text: str, name: str) -> str:
        return text.replace(name, "<TENANT>").split("user_code")[0]

    assert without(known.text, "acme") == without(unknown.text, "initech")
    # Without a tenant, straight to the sign-in as before.
    assert enter_code(https, start(https)["user_code"]).status_code == 303


def test_a_member_gets_a_device_in_the_requested_tenant(
    https: TestClient, two: None, entra: FakeEntra, db: Session
) -> None:
    accept(https, CONSULTANT, invite(https, "consultant@example.com"))
    code = start(https, "acme")
    page = sign_in(https, code["user_code"])
    assert page.status_code == 200, page.text
    assert "in <strong>Acme</strong>" in page.text
    assert authorization(db).tenant_id == "acme"
    # The CLI polls without naming the tenant again: acme.
    tokens = poll(https, code["device_code"])
    assert tokens["tenant"] == "acme", tokens
    assert tokens["user"]["id"] == str(users_of(db, "consultant@example.com")["acme"].id)
    assert https.get("/v1/me", headers=auth(tokens["access_token"])).json()["tenant"] == "acme"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "device.login"))
    assert entry is not None and entry.tenant_id == "acme"
    assert entry.details["requested_tenant"] == "acme"
    # Only acme's roles: the devleaps directory's groups mean nothing there.
    acme_user = users_of(db, "consultant@example.com")["acme"]
    assert acme_user.account_id == users_of(db, "consultant@example.com")["devleaps"].account_id


def test_the_cli_may_name_the_tenant_again_when_it_polls(
    https: TestClient, two: None, entra: FakeEntra
) -> None:
    """The new CLI sends `tenant` with the code and with the poll (an older server only reads the poll)."""
    accept(https, CONSULTANT, invite(https, "consultant@example.com"))
    code = start(https, "acme")
    sign_in(https, code["user_code"])
    data = {"grant_type": DEVICE_GRANT, "device_code": code["device_code"], "tenant": "acme"}
    assert https.post("/v1/device/token", data=data).json()["tenant"] == "acme"


def poll_for(client: TestClient, device_code: str, tenant: str) -> Any:
    data = {"grant_type": DEVICE_GRANT, "device_code": device_code, "tenant": tenant}
    return client.post("/v1/device/token", data=data).json()


@pytest.mark.parametrize(
    ("asked", "confirmed_in", "polled"), [(None, "devleaps", "acme"), ("acme", "acme", "devleaps")]
)
def test_a_poll_for_another_tenant_than_the_confirmed_one_is_refused(
    https: TestClient,
    two: None,
    entra: FakeEntra,
    db: Session,
    asked: str | None,
    confirmed_in: str,
    polled: str,
) -> None:
    """Issue #579: the page asked the person to connect the device to one tenant, so a poll naming another
    gets nothing, although the person belongs to both; the code is spent, and no device exists anywhere."""
    accept(https, CONSULTANT, invite(https, "consultant@example.com"))
    code = start(https, asked)
    assert sign_in(https, code["user_code"]).status_code == 200
    assert authorization(db).tenant_id == confirmed_in
    refused = poll_for(https, code["device_code"], polled)
    assert refused["error"] == "access_denied", refused
    assert f"confirmed this device for {confirmed_in}, not {polled}" in refused["error_description"]
    assert f"tempa login --tenant {polled}" in refused["error_description"]
    assert authorization(db).status == "denied"
    assert poll(https, code["device_code"])["error"] == "access_denied"  # not even for the confirmed one
    assert db.scalar(select(Device)) is None


def test_the_own_tenant_asked_for_works_as_before(https: TestClient, two: None, entra: FakeEntra) -> None:
    code = start(https, "devleaps")
    assert sign_in(https, code["user_code"]).status_code == 200
    assert poll(https, code["device_code"])["tenant"] == "devleaps"


@pytest.mark.parametrize("tenant", ["acme", "initech"])
def test_someone_who_is_not_a_member_is_refused_for_good(
    https: TestClient, two: None, entra: FakeEntra, db: Session, tenant: str
) -> None:
    """Not a member of acme, or a tenant that does not exist: the same refusal, and the CLI stops waiting."""
    code = start(https, tenant)
    page = sign_in(https, code["user_code"])
    assert page.status_code == 403
    assert f"You are not a member of tenant {tenant}" in page.text and "without --tenant" in page.text
    assert authorization(db).status == "denied"
    refused = poll(https, code["device_code"])
    assert refused["error"] == "access_denied" and "refused" in refused["error_description"]
    assert set(users_of(db, "consultant@example.com")) == {"devleaps"}
    assert db.scalar(select(Device)) is None


def test_an_invite_to_an_unverified_address_needs_its_link_first(
    https: TestClient, two: None, entra: FakeEntra, db: Session
) -> None:
    """Entra e-mails of the installation's own directory are not proven (TEMPA-060/061): an invite to the
    address is not enough on the device page; the person opens the invite link, then `tempa login --tenant`
    works."""
    token = invite(https, "consultant@example.com")
    code = start(https, "acme")
    assert sign_in(https, code["user_code"]).status_code == 403
    assert set(users_of(db, "consultant@example.com")) == {"devleaps"}
    assert db.scalar(select(Invitation.status)) == "pending"

    accept(https, CONSULTANT, token)
    again = start(https, "acme")
    assert sign_in(https, again["user_code"]).status_code == 200
    assert poll(https, again["device_code"])["tenant"] == "acme"


def test_a_verified_address_with_an_invite_may_enter_the_requested_tenant(
    https: TestClient, two: None, db: Session
) -> None:
    """The order every login uses: a pending invite for a provider-verified address lets the sign-in enter
    the tenant it asked for (`sign_in` then accepts the invite); without one it is refused."""
    invite(https, "verified@example.org")
    verified = ProviderIdentity("google", "g-1", "verified@example.org", True)
    assert choose_tenant(db, verified, requested="acme") == Enter("acme")
    unverified = ProviderIdentity("google", "g-2", "verified@example.org", False)
    assert isinstance(choose_tenant(db, unverified, requested="acme"), Refused)
    stranger = ProviderIdentity("google", "g-3", "stranger@example.org", True)
    refused = choose_tenant(db, stranger, requested="acme")
    assert isinstance(refused, Refused) and refused.reason == "not_a_member"


def test_a_suspended_tenant_is_refused_and_the_code_stays_pending(
    https: TestClient, two: None, entra: FakeEntra, db: Session
) -> None:
    accept(https, CONSULTANT, invite(https, "consultant@example.com"))
    suspend(db, "acme")
    code = start(https, "acme")
    page = sign_in(https, code["user_code"])
    assert page.status_code == 403 and SUSPENDED_MESSAGE in page.text
    assert authorization(db).status == "pending"
    assert poll(https, code["device_code"])["error"] == "authorization_pending"


# --- people without a home tenant ---------------------------------------------------------------------------


@pytest.fixture
def freelancer(https: TestClient, two: None, entra: FakeEntra) -> FakeEntra:
    """Someone from a directory no tenant claims, who joined acme with an invite link."""
    accept(https, FREELANCER, invite(https, "free@lance.example"))
    entra.directory = FREE_DIRECTORY
    entra.email = "free@lance.example"
    entra.subject = "oid-free"
    return entra


def join_devleaps(client: TestClient) -> None:
    accept(client, FREELANCER, invite(client, "free@lance.example", node="team-platform", by=CONSULTANT))


def test_a_login_without_a_directory_tenant_has_no_tenant_of_its_own(
    https: TestClient, freelancer: FakeEntra
) -> None:
    me = https.get("/v1/me", headers=auth(FREELANCER))
    assert me.status_code == 200, me.text
    assert me.json()["tenant"] == "acme" and me.json()["signin_tenant"] is None
    join_devleaps(https)
    chosen = https.post("/v1/auth/login", headers=auth(FREELANCER) | {"X-Tempa-Tenant": "devleaps"})
    assert chosen.status_code == 200 and chosen.json()["tenant"] == "devleaps"
    # tempa-web keeps naming the chosen tenant: nothing is "the login's own".
    assert chosen.json()["signin_tenant"] is None
    mine = https.get("/v1/me/tenants", headers=auth(FREELANCER) | {"X-Tempa-Tenant": "devleaps"}).json()
    assert mine["signin"] is None and not any(t["signin"] for t in mine["tenants"])


def test_the_only_tenant_takes_the_device(https: TestClient, freelancer: FakeEntra) -> None:
    code = start(https)
    page = sign_in(https, code["user_code"])
    assert page.status_code == 200 and "in <strong>Acme</strong>" in page.text, page.text
    assert poll(https, code["device_code"])["tenant"] == "acme"


def test_the_requested_tenant_wins_over_the_choice(https: TestClient, freelancer: FakeEntra) -> None:
    join_devleaps(https)
    code = start(https, "devleaps")
    page = sign_in(https, code["user_code"])
    assert page.status_code == 200 and "in <strong>Devleaps</strong>" in page.text, page.text
    assert poll(https, code["device_code"])["tenant"] == "devleaps"


def test_without_a_request_several_tenants_ask_which_one(https: TestClient, freelancer: FakeEntra) -> None:
    join_devleaps(https)
    code = start(https)
    page = sign_in(https, code["user_code"])
    assert page.status_code == 200 and "Choose an organisation" in page.text
    assert 'value="acme"' in page.text and 'value="devleaps"' in page.text
    chosen = confirmed(https, https.post("/v1/auth/choose", data={"tenant": "devleaps"}))
    assert chosen.status_code == 200 and "in <strong>Devleaps</strong>" in chosen.text
    assert poll(https, code["device_code"])["tenant"] == "devleaps"
