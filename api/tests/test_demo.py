"""Dev-only demo identities (TEMPA-040)."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import DemoUser, Settings
from tempa_api.db.models import AuditLog, ConfigVersion, Device, Member, User
from tests.auth_helpers import PROD_HOST, PROD_KEK, auth, entra_token

SECRET = "test-token-secret-0123456789abcdef-xyz"
KEY = "demo-key-0123456789abcdef-0123456789"
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])


@pytest.fixture
def demo(settings: Settings, published: ConfigVersion) -> Settings:
    settings.token_secret = SECRET
    settings.demo_key = SecretStr(KEY)
    settings.demo_users = [
        DemoUser(id="anna", name="Anna Demo", team="team-platform"),
        DemoUser(id="bram", name="Bram Demo", team="team-data"),
        DemoUser(id="ghost", name="Ghost Demo", team="no-such-team"),
    ]
    return settings


def login(client: TestClient, user: str, key: str = KEY) -> Any:
    return client.post(
        "/v1/demo/devices",
        json={"user": user, "device_name": f"{user}-laptop", "os": "linux"},
        headers={"Authorization": f"Bearer {key}"},
    )


def test_demo_login_returns_device_tokens(client: TestClient, demo: Settings, db: Session) -> None:
    response = login(client, "anna")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"] == {"id": body["user"]["id"], "email": "anna@demo.tempa.invalid", "name": "Anna Demo"}
    assert body["demo"] is True and body["refresh_token"]
    # The tokens work like any device's: the API knows the user, as developer on their demo team.
    me = client.get("/v1/me", headers=auth(body["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "anna@demo.tempa.invalid"
    user = db.scalar(select(User).where(User.email == "anna@demo.tempa.invalid"))
    assert user is not None and user.subject == "demo:anna"
    members = db.scalars(select(Member).where(Member.user_id == user.id)).all()
    assert [(m.role, m.source) for m in members] == [("developer", "demo")]
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "device.login"))
    assert entry is not None
    assert (entry.actor, entry.channel, entry.details["demo"]) == ("anna@demo.tempa.invalid", "demo", True)


def test_a_second_login_reuses_the_user(client: TestClient, demo: Settings, db: Session) -> None:
    assert login(client, "anna").status_code == 200
    assert login(client, "anna").status_code == 200
    assert len(db.scalars(select(User).where(User.subject == "demo:anna")).all()) == 1
    assert len(db.scalars(select(Device)).all()) == 2


def test_without_demo_mode_the_routes_do_not_exist(client: TestClient, settings: Settings) -> None:
    assert login(client, "anna").status_code == 404
    revoke = client.post("/v1/demo/revoke", headers={"Authorization": f"Bearer {KEY}"})
    assert revoke.status_code == 404


def test_wrong_or_missing_key(client: TestClient, demo: Settings) -> None:
    assert login(client, "anna", key="wrong").status_code == 401
    assert client.post("/v1/demo/devices", json={"user": "anna"}).status_code == 401
    demo.demo_key = None
    assert login(client, "anna").status_code == 503


def test_unknown_user_or_team_is_refused(client: TestClient, demo: Settings) -> None:
    assert login(client, "alex").status_code == 422
    missing = login(client, "ghost")
    assert missing.status_code == 409 and "no-such-team" in missing.json()["detail"]


def test_fleet_marks_demo_devices(client: TestClient, demo: Settings) -> None:
    assert login(client, "anna").status_code == 200
    devices = client.get("/v1/devices", headers=auth(NL_ADMIN)).json()["devices"]
    assert [(d["user"], d["demo"]) for d in devices] == [("anna@demo.tempa.invalid", True)]


def test_revoke_ends_every_demo_device_and_only_those(
    client: TestClient, demo: Settings, db: Session
) -> None:
    anna = login(client, "anna").json()
    login(client, "bram")
    # A real user's device, which the reset must leave alone.
    person = User(tenant_id="devleaps", subject="oid-real", email="real@example.com")
    db.add(person)
    db.flush()
    real = Device(user_id=person.id, name="real-laptop")
    db.add(real)
    db.commit()
    response = client.post("/v1/demo/revoke", headers={"Authorization": f"Bearer {KEY}"})
    assert response.json() == {"revoked": 2}
    assert client.get("/v1/me", headers=auth(anna["access_token"])).status_code == 401
    db.refresh(real)
    assert real.revoked_at is None
    assert client.post("/v1/demo/revoke", headers={"Authorization": f"Bearer {KEY}"}).json() == {"revoked": 0}


@pytest.mark.parametrize("url", [f"https://{PROD_HOST}", f"https://{PROD_HOST.upper()}/"])
def test_demo_mode_refuses_the_production_host(url: str) -> None:
    with pytest.raises(ValidationError, match="dev only"):
        Settings(
            public_url=url,
            production_hosts=[PROD_HOST],
            demo_users=[DemoUser(id="anna", name="Anna", team="demo-dev")],
        )


def test_no_host_is_a_production_host_by_default() -> None:
    """An installation names its own production host (the Helm chart, Compose and Terraform installs do)."""
    assert Settings().production_hosts == []
    settings = Settings(public_url=f"https://{PROD_HOST}", demo_users=[DemoUser(id="a", name="A", team="t")])
    assert not settings.on_production_host()
    assert not settings.operator_mfa_required()


def test_demo_mode_is_fine_on_dev() -> None:
    settings = Settings(
        public_url="https://tempa.dev.example.com",
        demo_users=[DemoUser(id="anna", name="A", team="demo-dev")],
    )
    assert settings.demo_users[0].id == "anna"
    assert (
        Settings(
            public_url=f"https://{PROD_HOST}", production_hosts=[PROD_HOST], secrets_kek=PROD_KEK
        ).demo_users
        == []
    )
