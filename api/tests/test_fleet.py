"""Heartbeat and device registry (TEMPA-014)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, User
from tempa_api.routes.fleet import update_available
from tests.auth_helpers import auth, entra_token

NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD_DATA = entra_token("datalead@example.com", [])
BEAT = {
    "cli_version": "0.1.0",
    "harness": "claude-code",
    "harness_version": "2.1.302",
    "os": "darwin",
    "profile_version": "fixture1",
    "cache_age_seconds": 42,
}


def make_device(
    client: TestClient, db: Session, settings: Settings, email: str, groups: list[str]
) -> tuple[str, str]:
    me = client.get("/v1/me", headers=auth(entra_token(email, groups))).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    device = Device(user_id=user.id, name=f"{email}-laptop")
    db.add(device)
    db.commit()
    token = issue_access_token(settings, user_id=user.id, device_id=device.id, tenant_id="devleaps")
    return str(device.id), token


@pytest.fixture
def fleet(
    client: TestClient, db: Session, settings: Settings, published: ConfigVersion
) -> dict[str, tuple[str, str]]:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    settings.latest_cli_version = "0.2.0"
    return {
        "platform": make_device(client, db, settings, "p@example.com", ["grp-platform"]),
        "data": make_device(client, db, settings, "d@example.com", ["grp-data"]),
    }


def test_heartbeat_records_device_health(
    client: TestClient, fleet: dict[str, tuple[str, str]], db: Session
) -> None:
    device_id, token = fleet["platform"]
    response = client.post("/v1/heartbeat", json=BEAT, headers=auth(token))
    assert response.status_code == 200
    assert response.json() == {
        "latest_cli_version": "0.2.0",
        "update_available": True,
        "stale_after_seconds": 259200,
        "min_cli_version": None,
        "cli_status": "outdated",
    }
    assert response.headers["X-Tempa-Cli-Update"] == "outdated; latest=0.2.0"
    device = db.get(Device, uuid.UUID(device_id))
    assert device is not None
    db.refresh(device)
    assert (device.cli_version, device.harness, device.harness_version) == ("0.1.0", "claude-code", "2.1.302")
    assert (device.os, device.profile_version, device.cache_age_seconds) == ("darwin", "fixture1", 42)
    assert device.last_seen_at is not None


def test_heartbeat_needs_a_device(client: TestClient, fleet: dict[str, tuple[str, str]]) -> None:
    assert client.post("/v1/heartbeat", json=BEAT, headers=auth(NL_ADMIN)).status_code == 400
    assert client.post("/v1/heartbeat", json=BEAT).status_code == 401


def test_devices_are_scoped_and_stale_flagged(
    client: TestClient, fleet: dict[str, tuple[str, str]], db: Session
) -> None:
    client.post("/v1/heartbeat", json=BEAT, headers=auth(fleet["platform"][1]))
    db.execute(
        update(Device)
        .where(Device.id == uuid.UUID(fleet["data"][0]))
        .values(last_seen_at=datetime.now(UTC) - timedelta(days=4))
    )
    db.commit()
    devices = client.get("/v1/devices", headers=auth(NL_ADMIN)).json()["devices"]
    assert [(d["user"], d["node"], d["stale"], d["update_available"]) for d in devices] == [
        ("d@example.com", "team-data", True, False),
        ("p@example.com", "team-platform", False, True),
    ]
    assert client.get("/v1/devices", headers=auth(LEAD_DATA)).status_code == 403


def test_team_lead_sees_only_their_team(client: TestClient, fleet: dict[str, tuple[str, str]]) -> None:
    lead = entra_token("lead@example.com", ["grp-platform-leads"])
    devices = client.get("/v1/devices", headers=auth(lead)).json()["devices"]
    assert [d["user"] for d in devices] == ["p@example.com"]


def test_revoked_devices_are_hidden_by_default(client: TestClient, fleet: dict[str, tuple[str, str]]) -> None:
    client.post(f"/v1/devices/{fleet['data'][0]}/revoke", headers=auth(NL_ADMIN))
    assert len(client.get("/v1/devices", headers=auth(NL_ADMIN)).json()["devices"]) == 1
    assert len(client.get("/v1/devices?include_revoked=true", headers=auth(NL_ADMIN)).json()["devices"]) == 2


# --- Claude account kind and training attestation (TEMPA-132) ---------------------------------------------

ACCOUNT_BEAT = BEAT | {
    "account_kind": "team_or_enterprise",
    "account_signal": "managed_org",
    "training_attestation": {"attested_at": "2026-10-17T12:00:00Z", "cli_version": "0.4.44"},
}


def test_heartbeat_records_the_account_kind_and_attestation(
    client: TestClient, fleet: dict[str, tuple[str, str]], db: Session
) -> None:
    device_id, token = fleet["platform"]
    assert client.post("/v1/heartbeat", json=ACCOUNT_BEAT, headers=auth(token)).status_code == 200
    device = db.get(Device, uuid.UUID(device_id))
    assert device is not None
    db.refresh(device)
    assert (device.account_kind, device.account_signal) == ("team_or_enterprise", "managed_org")
    assert device.training_attested_at == datetime(2026, 10, 17, 12, tzinfo=UTC)
    assert device.training_attested_cli == "0.4.44"

    listed = client.get("/v1/devices", headers=auth(NL_ADMIN)).json()["devices"]
    mine = next(d for d in listed if d["id"] == device_id)
    assert mine["account_kind"] == "team_or_enterprise"
    assert mine["account_signal"] == "managed_org"
    assert mine["training_attested_at"] == "2026-10-17T12:00:00+00:00"


def test_an_older_cli_leaves_the_account_fields_alone(
    client: TestClient, fleet: dict[str, tuple[str, str]], db: Session
) -> None:
    device_id, token = fleet["platform"]
    client.post("/v1/heartbeat", json=ACCOUNT_BEAT, headers=auth(token))
    client.post("/v1/heartbeat", json=BEAT, headers=auth(token))  # no account fields at all
    device = db.get(Device, uuid.UUID(device_id))
    assert device is not None
    db.refresh(device)
    assert device.account_kind == "team_or_enterprise" and device.training_attested_at is not None


def test_a_withdrawn_attestation_is_cleared(
    client: TestClient, fleet: dict[str, tuple[str, str]], db: Session
) -> None:
    device_id, token = fleet["platform"]
    client.post("/v1/heartbeat", json=ACCOUNT_BEAT, headers=auth(token))
    client.post("/v1/heartbeat", json=ACCOUNT_BEAT | {"training_attestation": None}, headers=auth(token))
    device = db.get(Device, uuid.UUID(device_id))
    assert device is not None
    db.refresh(device)
    assert (device.training_attested_at, device.training_attested_cli) == (None, None)


@pytest.mark.parametrize(
    "bad",
    [
        {"account_kind": "chatgpt_plus"},
        {"account_kind": "unknown", "account_signal": "dev@example.com"},
        {"training_attestation": {"attested_at": "yesterday", "cli_version": "0.4.44"}},
    ],
)
def test_heartbeat_refuses_bad_account_fields(
    client: TestClient, fleet: dict[str, tuple[str, str]], bad: dict[str, object]
) -> None:
    assert (
        client.post("/v1/heartbeat", json=BEAT | bad, headers=auth(fleet["platform"][1])).status_code == 422
    )


@pytest.mark.parametrize(
    ("current", "latest", "expected"),
    [
        ("0.1.0", "0.2.0", True),
        ("0.2.0", "0.2.0", False),
        ("1.0.0", "0.9.9", False),
        ("0.2.0-rc.1", "0.2.0", False),
    ],
)
def test_update_available(current: str, latest: str, expected: bool) -> None:
    assert update_available(current, latest) is expected
