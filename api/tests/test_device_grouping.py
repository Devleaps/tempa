"""Devices and logins: which logins are one device (services/devices.py). Pure: no database."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from tempa_api.db.models import Device
from tempa_api.services.devices import (
    InstalledDevice,
    device_of,
    group_logins,
    os_family,
    parse_installation_id,
)

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
DEV, OTHER = uuid.uuid4(), uuid.uuid4()
MACHINE, SECOND = uuid.uuid4(), uuid.uuid4()


def login(
    name: str | None = "laptop",
    *,
    user: uuid.UUID = DEV,
    os: str | None = "macos",
    installation: uuid.UUID | None = None,
    seen_days: float | None = 0,
    revoked: bool = False,
) -> Device:
    return Device(
        id=uuid.uuid4(),
        user_id=user,
        name=name,
        os=os,
        installation_id=installation,
        last_seen_at=None if seen_days is None else NOW - timedelta(days=seen_days),
        revoked_at=NOW if revoked else None,
        created_at=NOW - timedelta(days=30),
    )


def ids(devices: list[InstalledDevice]) -> set[frozenset[uuid.UUID]]:
    return {frozenset(login.id for login in device.logins) for device in devices}


def sets(*groups: tuple[Device, ...]) -> set[frozenset[uuid.UUID]]:
    return {frozenset(login.id for login in group) for group in groups}


def test_logins_of_one_installation_are_one_device_whatever_its_name() -> None:
    a, b = login("laptop", installation=MACHINE), login("renamed", installation=MACHINE, seen_days=5)
    assert ids(group_logins([a, b])) == sets((a, b))


def test_the_same_hostname_with_two_installation_ids_is_two_devices() -> None:
    a, b = login(installation=MACHINE), login(installation=SECOND)
    assert ids(group_logins([a, b])) == sets((a,), (b,))


def test_the_same_installation_id_of_two_people_is_two_devices() -> None:
    a, b = login(installation=MACHINE), login(installation=MACHINE, user=OTHER)
    assert ids(group_logins([a, b])) == sets((a,), (b,))


def test_logins_without_an_id_group_by_person_hostname_and_os() -> None:
    at_login, after_heartbeat = login(os="macos"), login(os="darwin", seen_days=9)
    linux, theirs = login(os="linux"), login(user=OTHER)
    found = group_logins([at_login, after_heartbeat, linux, theirs])
    assert ids(found) == sets((at_login, after_heartbeat), (linux,), (theirs,))


def test_logins_without_a_hostname_are_never_grouped_by_name() -> None:
    a, b = login(None), login(None)
    assert ids(group_logins([a, b])) == sets((a,), (b,))


def test_an_old_login_joins_the_one_installation_with_its_hostname() -> None:
    old, current = login(os="darwin", seen_days=20), login(installation=MACHINE)
    assert ids(group_logins([old, current])) == sets((old, current))


def test_an_old_login_stays_apart_when_two_installations_share_its_hostname() -> None:
    old, a, b = login(seen_days=20), login(installation=MACHINE), login(installation=SECOND)
    assert ids(group_logins([old, a, b])) == sets((old,), (a,), (b,))


def test_a_revoked_installation_does_not_change_how_the_others_group() -> None:
    old, current = login(seen_days=20), login(installation=MACHINE)
    gone = login(installation=SECOND, revoked=True)
    assert ids(group_logins([old, current, gone])) == sets((old, current), (gone,))


def test_the_device_reports_its_last_seen_login_and_a_revoked_one_only_without_others() -> None:
    old = login(installation=MACHINE, seen_days=5)
    never = login(installation=MACHINE, seen_days=None)
    revoked = login(installation=MACHINE, revoked=True)
    (device,) = group_logins([never, old, revoked])
    assert device.current is old
    assert [found.id for found in device.logins] == [old.id, never.id, revoked.id]
    assert device_of([never, old, revoked], never.id) == device
    assert device_of([never], uuid.uuid4()) is None


@pytest.mark.parametrize(
    ("sent", "family"),
    [
        ("macos", "macos"),
        ("darwin", "macos"),
        ("Darwin", "macos"),
        ("win32", "windows"),
        ("windows", "windows"),
        ("linux", "linux"),
        (None, None),
    ],
)
def test_the_os_names_of_login_and_heartbeat_agree(sent: str | None, family: str | None) -> None:
    assert os_family(sent) == family


@pytest.mark.parametrize(
    "bad",
    [
        "laptop",
        "6f1c2a34-5b6d-1e8f-9a0b-1c2d3e4f5a6b",  # version 1: made from the hardware address
        "{6f1c2a34-5b6d-4e8f-9a0b-1c2d3e4f5a6b}",
        "6f1c2a345b6d4e8f9a0b1c2d3e4f5a6b",
        "6f1c2a34-5b6d-4e8f-9a0b-1c2d3e4f5a6b\n",
        "00000000-0000-0000-0000-000000000000",
        "x" * 5000,
    ],
)
def test_only_a_random_uuid_is_an_installation_id(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_installation_id(bad)


def test_an_installation_id_is_optional() -> None:
    assert parse_installation_id(None) is None
    assert parse_installation_id("  ") is None
    assert parse_installation_id(str(MACHINE)) == MACHINE
