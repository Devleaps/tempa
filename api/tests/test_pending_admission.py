"""People not yet admitted get nothing (TEMPA-216): a domain join that waits for approval, and an invite link
followed by another address than the invited one, give no access until an admin approves or the person
accepts.

Before, a sign-in into an approval-domain tenant created a user there and handed out tokens: the person read
the tenant's signed profile while their request was still pending.
"""

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, DeviceAuthorization, JoinRequest, User
from tempa_api.routes.device import DEVICE_GRANT
from tests.auth_helpers import auth, entra_token
from tests.test_google_github_login import (
    DOMAIN,
    Providers,
    device_code,
    device_sign_in,
    github_login,
    verified_domain,
    web_error,
    web_sign_in,
)
from tests.test_google_github_login import https as https  # noqa: F401 (fixture)
from tests.test_google_github_login import providers as providers  # noqa: F401 (fixture)

OWNER = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
ANN = f"ann@{DOMAIN}"
WAITING = "waiting for an admin's approval"


def pending_requests(client: TestClient) -> list[dict[str, Any]]:
    listed: list[dict[str, Any]] = client.get("/v1/join-requests", headers=OWNER).json()["join_requests"]
    return listed


def device_token_of(db: Session, settings: Settings, email: str) -> dict[str, str]:
    """A device token for someone's user, as if they had got one (the pending user must still be refused)."""
    db.expire_all()
    user = db.scalar(select(User).where(User.email == email))
    assert user is not None
    device = Device(user_id=user.id)
    db.add(device)
    db.commit()
    return auth(issue_access_token(settings, user_id=user.id, device_id=device.id, tenant_id=user.tenant_id))


def invite_for(client: TestClient, email: str, role: str = "developer") -> str:
    response = client.post(
        "/v1/nodes/team-data/invitations", json={"email": email, "role": role}, headers=OWNER
    )
    assert response.status_code == 201, response.text
    return str(response.json()["accept_url"].rsplit("/", 1)[1])


# --- approval domains -------------------------------------------------------------------------------------


def test_an_approval_domain_sign_in_sends_a_request_and_gets_no_tokens(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    verified_domain(db, "devleaps", policy="approval")
    assert web_error(https) == "join_pending"
    assert [(r["email"], r["status"]) for r in pending_requests(https)] == [(ANN, "pending")]
    # Signing in again while it waits: the same answer, no second request.
    assert web_error(https) == "join_pending"
    assert len(pending_requests(https)) == 1


def test_a_pending_person_is_refused_on_every_route(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session, settings: Settings
) -> None:
    """The probe: a pending domain join read the signed profile."""
    verified_domain(db, "devleaps", policy="approval")
    web_error(https)
    token = device_token_of(db, settings, ANN)
    for method, path in (
        ("GET", "/v1/me"),
        ("GET", "/v1/profile?harness=claude-code"),
        ("POST", "/v1/decide"),
        ("POST", "/v1/telemetry/token"),
        ("GET", "/v1/nodes"),
    ):
        response = https.request(method, path, headers=token, json={})
        assert response.status_code == 403 and WAITING in response.json()["detail"], (path, response.text)


def test_after_approval_the_person_signs_in(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    verified_domain(db, "devleaps", policy="approval")
    web_error(https)
    [request] = pending_requests(https)
    assert https.post(f"/v1/join-requests/{request['id']}/approve", headers=OWNER).status_code == 200
    tokens = web_sign_in(https)
    me = https.get("/v1/me", headers=auth(tokens["access_token"]))
    assert me.status_code == 200, me.text
    assert [(r["node"], r["role"]) for r in me.json()["roles"]] == [("team-data", "developer")]


def test_a_declined_request_stays_refused(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session, settings: Settings
) -> None:
    verified_domain(db, "devleaps", policy="approval")
    web_error(https)
    [request] = pending_requests(https)
    assert https.post(f"/v1/join-requests/{request['id']}/deny", headers=OWNER).status_code == 200
    assert web_error(https) == "join_denied"
    refused = https.get("/v1/me", headers=device_token_of(db, settings, ANN))
    assert refused.status_code == 403 and "declined" in refused.json()["detail"]


def test_a_device_sign_in_with_a_pending_request_says_request_sent(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    verified_domain(db, "devleaps", policy="approval")
    code = device_code(https)
    page = device_sign_in(https, code["user_code"], "google")
    assert page.status_code == 403 and "Request sent" in page.text, page.text
    db.expire_all()
    assert db.scalar(select(DeviceAuthorization.status)) == "denied"
    polled = https.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": code["device_code"]}
    ).json()
    assert polled["error"] == "access_denied" and "access_token" not in polled


# --- invite links -----------------------------------------------------------------------------------------


def test_an_invite_link_for_another_address_gives_no_access_until_accepted(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    providers.github.identity = github_login("someone@private.example", verified=False)
    token = invite_for(https, "bob@example.com")
    tokens = web_sign_in(https, "github", invite=token)
    access = auth(tokens["access_token"])
    refused = https.get("/v1/me", headers=access)
    assert refused.status_code == 403 and "Accept your invite" in refused.json()["detail"]
    assert https.get("/v1/profile?harness=claude-code", headers=access).status_code == 403
    accepted = https.post(
        "/v1/invitations/accept", json={"token": token, "confirm_mismatch": True}, headers=access
    )
    assert accepted.status_code == 200, accepted.text
    assert https.get("/v1/me", headers=access).status_code == 200


def test_an_invite_link_for_another_address_gives_a_device_nothing(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    """The device page has no invite: a person who never accepted one has no tenant to connect to."""
    providers.github.identity = github_login("someone@private.example", verified=False)
    token = invite_for(https, "bob@example.com")
    web_sign_in(https, "github", invite=token)  # a pending user now exists in devleaps
    code = device_code(https)
    page = device_sign_in(https, code["user_code"], "github")
    assert page.status_code == 403 and "Accept your invite" in page.text, page.text


def test_an_invite_for_the_verified_address_still_lets_the_person_in_at_once(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    token = invite_for(https, ANN)
    tokens = web_sign_in(https, invite=token)
    assert tokens["accepted"] != []
    assert https.get("/v1/me", headers=auth(tokens["access_token"])).status_code == 200


def test_a_join_request_marks_the_user_pending_until_approved(
    https: TestClient, providers: Providers, published: ConfigVersion, db: Session
) -> None:
    verified_domain(db, "devleaps", policy="approval")
    web_error(https)
    db.expire_all()
    user = db.scalar(select(User).where(User.email == ANN))
    request = db.scalar(select(JoinRequest))
    assert user is not None and user.pending_since is not None
    assert request is not None and request.status == "pending"
    assert https.post(f"/v1/join-requests/{request.id}/approve", headers=OWNER).status_code == 200
    db.expire_all()
    assert db.scalar(select(User.pending_since).where(User.email == ANN)) is None
