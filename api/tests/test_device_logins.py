"""One device per installation of the CLI, with its logins: replacing, listing, revoking and counting them."""

import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from tempa_api import kpis
from tempa_api.auth.tokens import issue_access_token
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
from tempa_api.services import notification_jobs, onboarding, operator_console
from tempa_api.services.node_counts import node_counts
from tests.auth_helpers import ACME_ENTRA_TENANT, auth, entra_token
from tests.test_device_auth import FakeEntra, approve, poll
from tests.test_device_auth import entra as entra  # noqa: F401 (fixture)
from tests.test_login_policy import acme as acme  # noqa: F401 (fixture)

NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
MACHINE, SECOND = str(uuid.uuid4()), str(uuid.uuid4())
BEAT = {"cli_version": "0.4.0", "harness": "claude-code", "os": "darwin", "profile_version": "fixture1"}


def code(client: TestClient, installation: str | None, name: str = "alex-mbp") -> dict[str, Any]:
    data = {"device_name": name, "os": "macos"}
    if installation is not None:
        data["installation_id"] = installation
    response = client.post("/v1/device/code", data=data)
    assert response.status_code == 200, response.text
    return dict(response.json())


def login(client: TestClient, installation: str | None = MACHINE, name: str = "alex-mbp") -> dict[str, Any]:
    started = code(client, installation, name)
    approve(client, started["user_code"])
    tokens = poll(client, started["device_code"])
    assert "access_token" in tokens, tokens
    return tokens


def refresh(client: TestClient, tokens: dict[str, Any]) -> int:
    data = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}
    return client.post("/v1/device/token", data=data).status_code


def works(client: TestClient, tokens: dict[str, Any]) -> bool:
    return client.get("/v1/me", headers=auth(tokens["access_token"])).status_code == 200


def beat(client: TestClient, tokens: dict[str, Any], **more: Any) -> None:
    response = client.post("/v1/heartbeat", json=BEAT | more, headers=auth(tokens["access_token"]))
    assert response.status_code == 200, response.text


def mine(client: TestClient, tokens: dict[str, Any]) -> list[dict[str, Any]]:
    response = client.get("/v1/me/devices", headers=auth(tokens["access_token"]))
    assert response.status_code == 200, response.text
    return list(response.json()["devices"])


def fleet(client: TestClient, **params: str) -> list[dict[str, Any]]:
    response = client.get("/v1/devices", headers=auth(NL_ADMIN), params=params)
    assert response.status_code == 200, response.text
    return list(response.json()["devices"])


def login_ids(device: dict[str, Any], *, active: bool | None = None) -> set[str]:
    return {x["id"] for x in device["logins"] if active is None or x["active"] is active}


def row(db: Session, tokens: dict[str, Any]) -> Device:
    found = db.get(Device, uuid.UUID(tokens["device_id"]))
    assert found is not None
    db.refresh(found)
    return found


def age(db: Session, tokens: dict[str, Any], days: float) -> None:
    seen = datetime.now(UTC) - timedelta(days=days)
    db.execute(update(Device).where(Device.id == uuid.UUID(tokens["device_id"])).values(last_seen_at=seen))
    db.commit()


@pytest.fixture(autouse=True)
def ready(entra: FakeEntra, published: ConfigVersion, settings: Settings) -> None:  # noqa: F811
    settings.latest_cli_version = "0.4.0"


# --- replacing a login --------------------------------------------------------------------------------------


def test_logging_in_again_on_a_machine_replaces_the_login(client: TestClient, db: Session) -> None:
    first = login(client)
    second = login(client, name="renamed-mbp")
    assert refresh(client, first) == 401 and not works(client, first)
    assert works(client, second)
    (device,) = mine(client, second)
    assert device["id"] == second["device_id"]
    assert login_ids(device) == login_ids(device, active=True) == {second["device_id"]}
    tokens = select(func.count()).select_from(RefreshToken)
    assert db.scalar(tokens.where(RefreshToken.device_id == uuid.UUID(first["device_id"]))) == 0
    (entry,) = db.scalars(select(AuditLog).where(AuditLog.action == "device.replace")).all()
    assert (entry.actor, entry.target) == ("dev@example.com", first["device_id"])
    assert entry.details["replaced_by"] == second["device_id"]


def test_the_new_login_keeps_what_the_machine_last_reported(client: TestClient, db: Session) -> None:
    beat(client, login(client))
    second = row(db, login(client))
    assert (second.harness, second.cli_version, second.profile_version) == (
        "claude-code",
        "0.4.0",
        "fixture1",
    )


def test_a_login_that_is_not_completed_replaces_nothing(client: TestClient, db: Session) -> None:
    first = login(client)
    started = code(client, MACHINE)
    assert poll(client, started["device_code"])["error"] == "authorization_pending"
    db.execute(update(DeviceAuthorization).values(status="denied"))
    db.commit()
    assert poll(client, started["device_code"])["error"] == "access_denied"
    assert works(client, first) and refresh(client, first) == 200


def test_another_person_on_the_same_machine_keeps_their_login(
    client: TestClient,
    entra: FakeEntra,  # noqa: F811
) -> None:
    first = login(client)
    entra.email, entra.subject = "other@example.com", "oid-other"
    second = login(client)
    assert works(client, first) and works(client, second)
    assert len(mine(client, first)) == len(mine(client, second)) == 1


def test_another_tenant_on_the_same_machine_keeps_its_login(
    client: TestClient,
    entra: FakeEntra,  # noqa: F811
    acme: None,  # noqa: F811
) -> None:
    first = login(client)
    entra.directory = ACME_ENTRA_TENANT
    second = login(client)
    assert second["tenant"] != first["tenant"]
    assert works(client, first) and works(client, second)


def test_two_machines_with_one_hostname_stay_two_devices(client: TestClient) -> None:
    first, second = login(client, MACHINE), login(client, SECOND)
    assert works(client, first)
    assert {d["id"] for d in mine(client, second)} == {first["device_id"], second["device_id"]}


def test_a_login_never_replaces_one_by_hostname(client: TestClient) -> None:
    old, new = login(client, None), login(client, MACHINE)
    assert works(client, old) and refresh(client, old) == 200
    (device,) = mine(client, new)  # grouped for display only
    assert login_ids(device) == {old["device_id"], new["device_id"]}
    assert device["grouped_by_name"] is True


def test_an_older_cli_logs_in_and_sends_heartbeats_without_an_id(client: TestClient, db: Session) -> None:
    first, second = login(client, None), login(client, None)
    assert works(client, first) and works(client, second)
    beat(client, first)
    assert row(db, first).installation_id is None
    # The heartbeat says darwin, the login said macos: still one device.
    (device,) = mine(client, second)
    assert login_ids(device, active=True) == {first["device_id"], second["device_id"]}


def test_two_logins_at_once_leave_one(client: TestClient, db: Session) -> None:
    started = [code(client, MACHINE) for _ in range(3)]
    for each in started:
        approve(client, each["user_code"])
    results: list[dict[str, Any]] = []
    threads = [
        threading.Thread(target=lambda c=each: results.append(poll(client, c["device_code"])))
        for each in started
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert all("access_token" in r for r in results), results
    live = select(func.count()).select_from(Device).where(Device.revoked_at.is_(None))
    assert db.scalar(live) == 1


@pytest.mark.parametrize("bad", ["laptop", "6f1c2a34-5b6d-1e8f-9a0b-1c2d3e4f5a6b"])
def test_a_malformed_installation_id_is_refused(client: TestClient, bad: str) -> None:
    refused = client.post("/v1/device/code", data={"device_name": "x", "installation_id": bad})
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_request"
    token = login(client)["access_token"]
    assert (
        client.post("/v1/heartbeat", json=BEAT | {"installation_id": bad}, headers=auth(token)).status_code
        == 422
    )


# --- the heartbeat ------------------------------------------------------------------------------------------


def test_the_first_heartbeat_of_an_updated_cli_sets_the_id_and_revokes_nothing(
    client: TestClient, db: Session
) -> None:
    identified, old = login(client, MACHINE), login(client, None, name="other-name")
    assert len(mine(client, old)) == 2
    beat(client, old, installation_id=MACHINE)
    assert str(row(db, old).installation_id) == MACHINE
    assert works(client, identified) and works(client, old)
    assert len(mine(client, old)) == 1
    beat(client, old)  # an older CLI again: the ID stays
    assert str(row(db, old).installation_id) == MACHINE


def test_a_heartbeat_with_another_persons_id_does_not_touch_them(
    client: TestClient,
    entra: FakeEntra,  # noqa: F811
) -> None:
    victim = login(client)
    entra.email, entra.subject = "other@example.com", "oid-other"
    other = login(client, SECOND)
    beat(client, other, installation_id=MACHINE)
    login(client, MACHINE)
    assert works(client, victim) and refresh(client, victim) == 200
    assert len(fleet(client)) == 2


# --- listing ------------------------------------------------------------------------------------------------


def test_a_stale_device_comes_back_with_its_next_heartbeat(client: TestClient, db: Session) -> None:
    tokens = login(client)
    age(db, tokens, 7)
    (device,) = fleet(client)
    assert device["stale"] is True and login_ids(device, active=True) == set()
    assert [d["id"] for d in fleet(client, filter="stale")] == [tokens["device_id"]]
    beat(client, tokens, installation_id=MACHINE)
    (device,) = fleet(client)
    assert device["stale"] is False and login_ids(device, active=True) == {tokens["device_id"]}
    assert fleet(client, filter="stale") == []


def test_a_device_with_one_active_login_is_not_stale(client: TestClient, db: Session) -> None:
    old, current = login(client, None), login(client, None)
    age(db, old, 20)
    (device,) = fleet(client)
    assert (device["id"], device["stale"]) == (current["device_id"], False)
    assert login_ids(device, active=False) == {old["device_id"]}
    assert fleet(client, filter="stale") == []


def test_the_behind_filter_goes_by_the_last_seen_login(client: TestClient, db: Session) -> None:
    old, current = login(client, None), login(client, None)
    beat(client, old, profile_version="older")
    beat(client, current)
    age(db, old, 1)
    assert fleet(client, filter="behind") == []
    beat(client, current, profile_version="older")
    assert [d["id"] for d in fleet(client, filter="behind")] == [current["device_id"]]


def test_the_id_itself_is_not_in_any_answer(client: TestClient) -> None:
    tokens = login(client)
    assert MACHINE not in client.get("/v1/devices", headers=auth(NL_ADMIN)).text
    assert MACHINE not in client.get("/v1/me/devices", headers=auth(tokens["access_token"])).text


# --- revoking -----------------------------------------------------------------------------------------------


def test_revoking_a_device_ends_every_login_of_its_installation(client: TestClient, db: Session) -> None:
    first, second = login(client, MACHINE), login(client, None, name="was-called-this")
    beat(client, second, installation_id=MACHINE)
    elsewhere = login(client, SECOND, name="desktop")
    assert client.post(f"/v1/devices/{first['device_id']}/revoke", headers=auth(NL_ADMIN)).status_code == 200
    assert not works(client, first) and not works(client, second) and refresh(client, second) == 401
    assert works(client, elsewhere)
    entries = db.scalars(select(AuditLog.target).where(AuditLog.action == "device.revoke")).all()
    assert set(entries) == {first["device_id"], second["device_id"]}


def test_logins_grouped_by_hostname_end_only_when_named(client: TestClient) -> None:
    first, second, elsewhere = login(client, None), login(client, None), login(client, None, name="desktop")
    headers = auth(elsewhere["access_token"])
    path = f"/v1/me/devices/{second['device_id']}/revoke"
    wrong = client.post(path, json={"logins": [elsewhere["device_id"]]}, headers=headers)
    assert wrong.status_code == 422 and works(client, second)
    assert client.post(path, headers=headers).status_code == 200  # an older tempa-web or MCP client
    assert not works(client, second) and works(client, first)
    third = login(client, None)
    path = f"/v1/me/devices/{third['device_id']}/revoke"
    assert client.post(path, json={"logins": [first["device_id"]]}, headers=headers).status_code == 200
    assert not works(client, first) and not works(client, third) and works(client, elsewhere)


def test_another_persons_login_cannot_be_named(
    client: TestClient,
    entra: FakeEntra,  # noqa: F811
) -> None:
    victim = login(client)
    entra.email, entra.subject = "other@example.com", "oid-other"
    other = login(client)
    response = client.post(
        f"/v1/me/devices/{other['device_id']}/revoke",
        json={"logins": [victim["device_id"]]},
        headers=auth(other["access_token"]),
    )
    assert response.status_code == 422
    assert works(client, victim) and works(client, other)


# --- counting -----------------------------------------------------------------------------------------------


def test_every_count_is_of_devices(client: TestClient, db: Session, settings: Settings) -> None:
    """Six logins on a laptop, two of them seen lately, and a stale desktop: two devices everywhere."""
    laptop = [login(client, None) for _ in range(6)]
    desktop = login(client, SECOND, name="desktop")
    for tokens in laptop:
        beat(client, tokens, account_kind="unknown")
    beat(client, desktop, profile_version="older", installation_id=SECOND)
    for tokens in laptop[:4]:
        age(db, tokens, 20)
    age(db, desktop, 20)

    assert len(fleet(client)) == 2 and len(mine(client, laptop[5])) == 2
    overview = client.get("/v1/overview", headers=auth(NL_ADMIN)).json()["devices"]
    assert (overview["stale"], overview["behind"]) == (1, 1)
    assert len(fleet(client, filter="stale")) == len(fleet(client, filter="behind")) == 1

    now = datetime.now(UTC)
    found = notification_jobs.fleet_of(db, settings, "devleaps", now)
    assert sorted((stale, behind) for _, stale, behind in found.devices) == [(False, False), (True, True)]
    counts = node_counts(db, "devleaps", settings.device_stale_after_seconds, now)
    assert counts[("devleaps",)]["devices"] == 2
    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None
    assert onboarding.facts(db, settings, tenant).devices == 2
    summary = operator_console.fleet_summary(db, settings, "devleaps")
    assert (summary["devices"], summary["stale"], summary["active_30d"], summary["revoked"]) == (2, 1, 2, 0)
    kinds = kpis.account_kinds(db, settings, "devleaps", [("devleaps",)], now)
    assert [(k["account_kind"], k["devices"]) for k in kinds] == [("unknown", 1)]


def test_a_replaced_login_is_not_a_revoked_device(
    client: TestClient, db: Session, settings: Settings
) -> None:
    login(client)
    current = login(client)
    summary = operator_console.fleet_summary(db, settings, "devleaps")
    assert (summary["devices"], summary["revoked"]) == (1, 0)
    (device,) = fleet(client, include_revoked="true")
    assert device["id"] == current["device_id"] and device["revoked_at"] is None
    assert len(device["logins"]) == 2


def test_the_database_keeps_one_persons_rows_apart(
    client: TestClient, db: Session, settings: Settings
) -> None:
    """The same ID planted on another person's row by hand is another device, and survives a login."""
    me = client.get("/v1/me", headers=auth(OWNER)).json()
    owner = db.get(User, uuid.UUID(me["user_id"]))
    assert owner is not None
    planted = Device(user_id=owner.id, name="alex-mbp", installation_id=uuid.UUID(MACHINE))
    db.add(planted)
    db.commit()
    token = issue_access_token(settings, user_id=owner.id, device_id=planted.id, tenant_id="devleaps")
    login(client)
    login(client)
    assert client.get("/v1/me", headers=auth(token)).status_code == 200
