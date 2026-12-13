"""Device authorization for the CLI (TEMPA-011)."""

import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tempa_api.auth.entra import EntraClaims, InvalidToken
from tempa_api.auth.tokens import normalize_user_code
from tempa_api.config import Settings
from tempa_api.db.models import (
    AuditLog,
    ConfigVersion,
    Device,
    DeviceAuthorization,
    RefreshToken,
    Tenant,
    User,
)
from tempa_api.routes import device as device_routes
from tempa_api.routes.device import DEVICE_GRANT, get_code_exchanger
from tests.auth_helpers import ACME_ENTRA_TENANT, ENTRA_TENANT, auth, confirm_device, entra_token

SECRET = "test-token-secret-0123456789abcdef-xyz"
OTHER = "other-secret-0123456789abcdef-0123456"
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
SR_ONLY = entra_token("sr@example.com", [])


@dataclass
class FakeEntra:
    """Stands in for Entra's authorize and token endpoints."""

    email: str = "dev@example.com"
    groups: frozenset[str] = frozenset({"grp-platform"})
    fail: bool = False
    directory: str = ENTRA_TENANT
    """The Entra directory (tid) the sign-in comes from."""
    subject: str = "oid-dev"
    """The object id (oid) of the person signing in."""
    seen: list[dict[str, str]] = field(default_factory=list)

    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str) -> str:
        self.seen.append({"redirect_uri": redirect_uri, "state": state, "challenge": code_challenge})
        return f"https://login.example/authorize?state={state}"

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> EntraClaims:
        if self.fail:
            raise InvalidToken("nope")
        assert code == "the-code" and code_verifier and nonce
        return EntraClaims(
            subject=self.subject, tenant_id=self.directory, email=self.email, name="Dev", groups=self.groups
        )


@pytest.fixture
def entra(app: FastAPI, settings: Settings) -> FakeEntra:
    settings.token_secret = SECRET
    fake = FakeEntra()
    app.dependency_overrides[get_code_exchanger] = lambda: fake
    return fake


def start(client: TestClient) -> dict[str, Any]:
    response = client.post("/v1/device/code", data={"device_name": "joost-mbp", "os": "darwin"})
    assert response.status_code == 200
    return response.json()


def approve(client: TestClient, user_code: str) -> str:
    """Enter the code on the verification page and come back from Entra."""
    response = client.post(
        "/device", data={"user_code": user_code.lower().replace("-", "")}, follow_redirects=False
    )
    assert response.status_code == 303, response.text
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    callback = client.get("/device/callback", params={"state": state, "code": "the-code"})
    assert callback.status_code == 200, callback.text
    confirmed = confirm_device(client, callback.text)  # TEMPA-211: the sign-in alone does not approve
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.text


def poll(client: TestClient, device_code: str) -> dict[str, Any]:
    return client.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": device_code}
    ).json()


def wait_out_interval(db: Session) -> None:
    db.execute(update(DeviceAuthorization).values(last_poll_at=datetime.now(UTC) - timedelta(minutes=1)))
    db.commit()


def login(client: TestClient, db: Session) -> dict[str, Any]:
    code = start(client)
    approve(client, code["user_code"])
    tokens = poll(client, code["device_code"])
    assert "access_token" in tokens, tokens
    return tokens


# --- the grant ---------------------------------------------------------------------------------------------


def test_device_code_response(client: TestClient, entra: FakeEntra) -> None:
    code = start(client)
    assert code["verification_uri"] == "https://tempa.test/device"
    assert code["verification_uri_complete"] == f"https://tempa.test/device?user_code={code['user_code']}"
    assert len(code["user_code"]) == 9 and code["user_code"][4] == "-"
    assert code["interval"] == 5 and code["expires_in"] == 600


def test_full_flow(client: TestClient, entra: FakeEntra, published: ConfigVersion, db: Session) -> None:
    code = start(client)
    assert poll(client, code["device_code"])["error"] == "authorization_pending"
    page = approve(client, code["user_code"])
    assert "joost-mbp is now signed in as <strong>dev@example.com</strong>" in page
    assert entra.seen[0]["redirect_uri"] == "https://tempa.test/device/callback"

    tokens = poll(client, code["device_code"])
    assert tokens["token_type"] == "Bearer"
    assert tokens["refresh_token"].startswith("trt_")
    assert tokens["user"]["email"] == "dev@example.com"

    me = client.get("/v1/me", headers=auth(tokens["access_token"])).json()
    assert me["email"] == "dev@example.com"
    assert me["default_node"] == "team-platform"
    device = db.get(Device, __import__("uuid").UUID(tokens["device_id"]))
    assert device is not None and (device.name, device.os) == ("joost-mbp", "darwin")
    assert db.scalar(select(AuditLog.action).where(AuditLog.action == "device.login")) == "device.login"

    # the device code is single use
    assert poll(client, code["device_code"])["error"] == "invalid_grant"


def test_polling_too_fast_slows_down(client: TestClient, entra: FakeEntra) -> None:
    code = start(client)
    assert poll(client, code["device_code"])["error"] == "authorization_pending"
    slow = poll(client, code["device_code"])
    assert slow["error"] == "slow_down" and "10 seconds" in slow["error_description"]


def test_expired_code(client: TestClient, entra: FakeEntra, db: Session) -> None:
    code = start(client)
    db.execute(update(DeviceAuthorization).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db.commit()
    assert poll(client, code["device_code"])["error"] == "expired_token"
    assert client.post("/device", data={"user_code": code["user_code"]}).status_code == 400


def test_cancelled_sign_in(client: TestClient, entra: FakeEntra, db: Session) -> None:
    code = start(client)
    response = client.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    cancelled = client.get("/device/callback", params={"state": state, "error": "access_denied"})
    assert cancelled.status_code == 400
    wait_out_interval(db)
    assert poll(client, code["device_code"])["error"] == "access_denied"


def test_unknown_code_and_state(client: TestClient, entra: FakeEntra) -> None:
    assert client.post("/device", data={"user_code": "BBBB-CCCC"}).status_code == 400
    assert client.get("/device/callback", params={"state": "nope", "code": "x"}).status_code == 400
    assert poll(client, "tdc_nope")["error"] == "invalid_grant"
    assert (
        client.post("/v1/device/token", data={"grant_type": "password"}).json()["error"]
        == "unsupported_grant_type"
    )


def test_verification_page_renders(client: TestClient, entra: FakeEntra) -> None:
    page = client.get("/device", params={"user_code": "<script>"})
    assert page.status_code == 200
    assert "&lt;script&gt;" in page.text and "<script>" not in page.text


def test_normalize_user_code() -> None:
    assert normalize_user_code(" bcdf ghjk ") == "BCDF-GHJK"
    assert normalize_user_code("bcdf-ghjk") == "BCDF-GHJK"


# --- tokens ---------------------------------------------------------------------------------------------


def refresh(client: TestClient, token: str) -> Any:
    return client.post("/v1/device/token", data={"grant_type": "refresh_token", "refresh_token": token})


def after_grace(db: Session) -> None:
    """Every spent refresh token was spent a minute earlier: past the grace window."""
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.used_at.is_not(None))
        .values(used_at=RefreshToken.used_at - timedelta(minutes=1))
    )
    db.commit()


def test_refresh_rotates_and_detects_reuse(client: TestClient, entra: FakeEntra, db: Session) -> None:
    first = login(client, db)
    second = refresh(client, first["refresh_token"])
    assert second.status_code == 200
    rotated = second.json()
    assert rotated["refresh_token"] != first["refresh_token"]
    assert rotated["device_id"] == first["device_id"]

    after_grace(db)
    reused = refresh(client, first["refresh_token"])
    assert reused.status_code == 401
    # reuse burns the whole chain, including the token that was just issued
    assert refresh(client, rotated["refresh_token"]).status_code == 401


def test_a_refresh_token_spent_a_moment_ago_still_gives_tokens(
    client: TestClient, entra: FakeEntra, db: Session
) -> None:
    """A hook gave up on a slow refresh: the server rotated, the CLI never saved the answer and asks again."""
    first = login(client, db)
    lost = refresh(client, first["refresh_token"]).json()
    again = refresh(client, first["refresh_token"])
    assert again.status_code == 200, again.text
    kept = again.json()
    assert kept["device_id"] == first["device_id"]
    assert kept["refresh_token"] not in (first["refresh_token"], lost["refresh_token"])
    assert client.get("/v1/me", headers=auth(kept["access_token"])).status_code == 200
    # The device goes on with the pair it kept; that spends the answer that was lost as well.
    following = refresh(client, kept["refresh_token"])
    assert following.status_code == 200, following.text
    after_grace(db)
    assert refresh(client, lost["refresh_token"]).status_code == 401
    assert refresh(client, following.json()["refresh_token"]).status_code == 401  # the chain is burnt


def test_a_refresh_token_two_rotations_old_is_reuse_inside_the_grace_window(
    client: TestClient, entra: FakeEntra, db: Session
) -> None:
    first = login(client, db)
    second = refresh(client, first["refresh_token"]).json()
    third = refresh(client, second["refresh_token"]).json()
    assert refresh(client, first["refresh_token"]).status_code == 401
    assert refresh(client, third["refresh_token"]).status_code == 401


def test_without_a_grace_window_a_reused_refresh_token_is_refused_at_once(
    client: TestClient, entra: FakeEntra, db: Session, settings: Settings
) -> None:
    settings.refresh_grace_seconds = 0
    first = login(client, db)
    rotated = refresh(client, first["refresh_token"]).json()
    assert refresh(client, first["refresh_token"]).status_code == 401
    assert refresh(client, rotated["refresh_token"]).status_code == 401


def slow_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    """Issuing tokens takes a moment, so two requests at once overlap for certain."""
    issue = device_routes._tokens

    def slow(*args: Any, **kwargs: Any) -> dict[str, Any]:
        time.sleep(0.3)
        return issue(*args, **kwargs)

    monkeypatch.setattr(device_routes, "_tokens", slow)


def at_once(app: FastAPI, call: Any) -> list[Any]:
    """`call(client)` from two clients at the same moment; their answers."""
    barrier = threading.Barrier(2)
    answers: list[Any] = []

    def race() -> None:
        other = TestClient(app, base_url="https://testserver")
        barrier.wait()
        answers.append(call(other))

    threads = [threading.Thread(target=race) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return answers


def test_two_refreshes_at_once_are_one_rotation_and_one_reuse(
    app: FastAPI,
    client: TestClient,
    entra: FakeEntra,
    db: Session,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a grace window the second of two simultaneous refreshes is reuse: it waits for the first and
    sees the token spent, instead of both rotating it unnoticed."""
    settings.refresh_grace_seconds = 0
    first = login(client, db)
    slow_tokens(monkeypatch)
    answers = at_once(app, lambda c: refresh(c, first["refresh_token"]))
    assert sorted(a.status_code for a in answers) == [200, 401], [a.text for a in answers]


def test_two_refreshes_at_once_both_get_tokens_inside_the_grace_window(
    app: FastAPI, client: TestClient, entra: FakeEntra, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = login(client, db)
    slow_tokens(monkeypatch)
    answers = at_once(app, lambda c: refresh(c, first["refresh_token"]))
    assert [a.status_code for a in answers] == [200, 200], [a.text for a in answers]
    # Both answers are of the device's current generation: the one it keeps goes on working.
    assert refresh(client, answers[0].json()["refresh_token"]).status_code == 200


def test_two_polls_at_once_log_in_one_device(
    app: FastAPI, client: TestClient, entra: FakeEntra, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = start(client)
    approve(client, code["user_code"])
    slow_tokens(monkeypatch)
    answers = at_once(app, lambda c: poll(c, code["device_code"]))
    assert sorted("access_token" in a for a in answers) == [False, True], answers
    assert len(db.scalars(select(Device)).all()) == 1


def test_access_token_is_bound_to_the_device(client: TestClient, entra: FakeEntra, db: Session) -> None:
    import jwt

    tokens = login(client, db)
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    assert claims["dev"] == tokens["device_id"]
    assert claims["exp"] - claims["iat"] == 3600
    forged = jwt.encode({**claims, "dev": "00000000-0000-0000-0000-000000000000"}, SECRET)
    assert client.get("/v1/me", headers=auth(forged)).status_code == 401
    wrong_key = jwt.encode(claims, OTHER)
    assert client.get("/v1/me", headers=auth(wrong_key)).status_code == 401
    other_tenant = jwt.encode({**claims, "tid": "acme"}, SECRET)
    refused = client.get("/v1/me", headers=auth(other_tenant))
    assert refused.status_code == 401
    # The device is looked up inside the token's tenant, where row-level security hides it (TEMPA-051).
    assert refused.json()["detail"] == "unknown device"


# --- the tenant of a device login (TEMPA-050) ------------------------------------------------------------


def test_a_device_login_lands_in_the_home_tenant(client: TestClient, entra: FakeEntra, db: Session) -> None:
    import jwt

    code = start(client)
    pending = db.scalar(select(DeviceAuthorization))
    assert pending is not None and pending.tenant_id is None  # nobody has signed in yet
    approve(client, code["user_code"])
    db.expire_all()
    assert db.scalar(select(DeviceAuthorization.tenant_id)) == "devleaps"
    tokens = poll(client, code["device_code"])
    assert jwt.decode(tokens["access_token"], options={"verify_signature": False})["tid"] == "devleaps"


def test_a_device_login_from_a_mapped_directory_lands_in_that_tenant(
    client: TestClient, entra: FakeEntra, db: Session
) -> None:
    import jwt

    db.add(Tenant(id="acme", name="Acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.commit()
    entra.directory, entra.email = ACME_ENTRA_TENANT, "dev@acme.example"
    tokens = login(client, db)
    assert jwt.decode(tokens["access_token"], options={"verify_signature": False})["tid"] == "acme"
    assert client.get("/v1/me", headers=auth(tokens["access_token"])).json()["tenant"] == "acme"
    assert db.scalar(select(DeviceAuthorization.tenant_id)) == "acme"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "device.login"))
    assert entry is not None and entry.tenant_id == "acme"


def test_a_device_login_from_an_unknown_directory_is_refused(
    client: TestClient, entra: FakeEntra, db: Session
) -> None:
    entra.directory = ACME_ENTRA_TENANT  # not mapped to any tenant
    code = start(client)
    response = client.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    callback = client.get("/device/callback", params={"state": state, "code": "the-code"})
    assert callback.status_code == 403
    assert "not connected to a Tempa tenant" in callback.text
    assert db.scalar(select(User)) is None
    assert poll(client, code["device_code"])["error"] == "authorization_pending"


# --- revocation -----------------------------------------------------------------------------------------


def test_admin_revokes_a_device(
    client: TestClient, entra: FakeEntra, published: ConfigVersion, db: Session
) -> None:
    tokens = login(client, db)
    device_id = tokens["device_id"]
    assert client.post(f"/v1/devices/{device_id}/revoke", headers=auth(SR_ONLY)).status_code == 403

    revoked = client.post(f"/v1/devices/{device_id}/revoke", headers=auth(NL_ADMIN))
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked_at"] is not None
    assert revoked.json()["node"] == "team-platform"

    me = client.get("/v1/me", headers=auth(tokens["access_token"]))
    assert me.status_code == 401
    assert "This device was revoked on" in me.json()["detail"] and "tempa login" in me.json()["detail"]
    refresh = client.post(
        "/v1/device/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}
    )
    assert refresh.status_code == 401

    entry = db.scalar(select(AuditLog).where(AuditLog.action == "device.revoke"))
    assert entry is not None
    assert (entry.actor, entry.target, entry.details["node"]) == (
        "nl@example.com",
        device_id,
        "devleaps.opco-nl.dept-delivery.team-platform",
    )


def test_revoke_unknown_device(client: TestClient, entra: FakeEntra, published: ConfigVersion) -> None:
    assert (
        client.post(
            "/v1/devices/00000000-0000-0000-0000-000000000000/revoke", headers=auth(NL_ADMIN)
        ).status_code
        == 404
    )
