"""My devices (TEMPA-277): a person's own devices with their health, and revoking one of them."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigVersion, Device, User
from tempa_api.routes.fleet import config_state
from tests.auth_helpers import auth, entra_token
from tests.test_device_auth import FakeEntra, login
from tests.test_device_auth import entra as entra  # noqa: F401 (fixture)

DEV = entra_token("d@example.com", ["grp-data"])
OTHER = entra_token("p@example.com", ["grp-platform"])
NOW = datetime.now(UTC)


def user_of(client: TestClient, db: Session, token: str) -> User:
    me = client.get("/v1/me", headers=auth(token)).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    return user


def add_device(db: Session, user: User, name: str, **fields: Any) -> Device:
    device = Device(user_id=user.id, name=name, **fields)
    db.add(device)
    db.commit()
    return device


@pytest.fixture
def devices(
    client: TestClient, db: Session, settings: Settings, published: ConfigVersion
) -> dict[str, Device]:
    settings.latest_cli_version = "0.2.0"
    dev, other = user_of(client, db, DEV), user_of(client, db, OTHER)
    beat = {"os": "darwin", "harness": "claude-code", "harness_version": "2.1.302"}
    return {
        "laptop": add_device(
            db, dev, "laptop", cli_version="0.2.0", profile_version="fixture1", last_seen_at=NOW, **beat
        ),
        "old": add_device(
            db,
            dev,
            "old-desktop",
            cli_version="0.1.0",
            profile_version="older",
            last_seen_at=NOW - timedelta(days=10),
            **beat,
        ),
        "new": add_device(db, dev, "new-vm"),
        "gone": add_device(db, dev, "gone", revoked_at=NOW - timedelta(days=1)),
        "theirs": add_device(db, other, "their-laptop", last_seen_at=NOW),
    }


def test_a_developer_sees_only_their_own_live_devices_with_health(
    client: TestClient, devices: dict[str, Device]
) -> None:
    response = client.get("/v1/me/devices", headers=auth(DEV))
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["latest_cli_version"], body["live_version"]) == ("0.2.0", "fixture1")
    listed = {d["name"]: d for d in body["devices"]}
    assert list(listed) == ["laptop", "old-desktop", "new-vm"]  # last seen first; no revoked, nobody else's
    laptop, old, new = listed["laptop"], listed["old-desktop"], listed["new-vm"]
    assert (laptop["config"], laptop["update_available"], laptop["cli_status"], laptop["stale"]) == (
        "in_sync",
        False,
        "current",
        False,
    )
    assert (old["config"], old["update_available"], old["cli_status"], old["stale"]) == (
        "behind",
        True,
        "outdated",
        True,
    )
    assert (new["config"], new["cli_status"], new["stale"]) == ("unknown", "unknown", True)
    assert laptop["harness"] == "claude-code" and laptop["os"] == "darwin"


def test_a_staged_rollouts_version_counts_as_in_sync(devices: dict[str, Device]) -> None:
    assert config_state(devices["laptop"], frozenset({"fixture1", "staged"})) == "in_sync"
    devices["laptop"].profile_version = "staged"
    assert config_state(devices["laptop"], frozenset({"fixture1", "staged"})) == "in_sync"
    assert config_state(devices["laptop"], frozenset()) == "unknown"


def test_a_developer_revokes_their_own_device_and_it_is_audited(
    client: TestClient, db: Session, devices: dict[str, Device]
) -> None:
    device_id = str(devices["old"].id)
    revoked = client.post(f"/v1/me/devices/{device_id}/revoke", headers=auth(DEV))
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["device"]["revoked_at"] is not None
    names = [d["name"] for d in client.get("/v1/me/devices", headers=auth(DEV)).json()["devices"]]
    assert "old-desktop" not in names
    # Again: nothing changes, and it is recorded once.
    assert client.post(f"/v1/me/devices/{device_id}/revoke", headers=auth(DEV)).status_code == 200
    entries = db.scalars(select(AuditLog).where(AuditLog.action == "device.revoke_own")).all()
    assert [(e.actor, e.target, e.details["device_name"]) for e in entries] == [
        ("d@example.com", device_id, "old-desktop")
    ]


def test_another_persons_device_is_not_found(
    client: TestClient, db: Session, devices: dict[str, Device]
) -> None:
    theirs = devices["theirs"]
    response = client.post(f"/v1/me/devices/{theirs.id}/revoke", headers=auth(DEV))
    assert response.status_code == 404
    db.refresh(theirs)
    assert theirs.revoked_at is None
    unknown = client.post(f"/v1/me/devices/{uuid.uuid4()}/revoke", headers=auth(DEV))
    assert unknown.status_code == 404
    assert client.post(f"/v1/me/devices/{theirs.id}/revoke").status_code == 401
    assert client.get("/v1/me/devices").status_code == 401


def test_a_config_token_has_no_devices(client: TestClient, devices: dict[str, Device]) -> None:
    owner = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
    made = client.post("/v1/tenant/config-tokens", json={"name": "ci"}, headers=owner)
    assert made.status_code == 201, made.text
    token = made.json()["token"]
    assert client.get("/v1/me/devices", headers=auth(token)).status_code == 403
    response = client.post(f"/v1/me/devices/{devices['theirs'].id}/revoke", headers=auth(token))
    assert response.status_code == 403


def test_a_device_revoked_by_its_owner_can_no_longer_refresh(
    client: TestClient, entra: FakeEntra, published: ConfigVersion, db: Session
) -> None:
    tokens = login(client, db)
    other = entra_token("someone@example.com", ["grp-platform"])
    assert client.post(f"/v1/me/devices/{tokens['device_id']}/revoke", headers=auth(other)).status_code == 404

    # From the CLI on that device itself: the person's own device token.
    mine = client.get("/v1/me/devices", headers=auth(tokens["access_token"])).json()["devices"]
    assert [d["id"] for d in mine] == [tokens["device_id"]]
    revoked = client.post(
        f"/v1/me/devices/{tokens['device_id']}/revoke", headers=auth(tokens["access_token"])
    )
    assert revoked.status_code == 200, revoked.text

    me = client.get("/v1/me", headers=auth(tokens["access_token"]))
    assert me.status_code == 401
    assert "This device was revoked on" in me.json()["detail"]
    refresh = client.post(
        "/v1/device/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}
    )
    assert refresh.status_code == 401
    assert refresh.json()["error"] == "invalid_grant"
