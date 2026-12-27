"""People, devices and the enrolled share per node of the tree (TEMPA-273), counted on the server.

A node counts everyone whose default team lies in its subtree, as the enrolment KPI and the fleet do:
`people` are those people, `devices` their devices with a login that is not revoked (a device,
not each login on it: `services/devices.py`), `enrolled` the people with a device that sent a heartbeat within
the stale window. `subtree_counts` is the pure part.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.principal import Path
from tempa_api.db.models import Device, User
from tempa_api.services.devices import group_logins
from tempa_api.services.tree import node_paths


@dataclass(frozen=True)
class Person:
    home: Path
    """The path of their default team."""
    devices: int
    enrolled: bool


def subtree_counts(people: Iterable[Person]) -> dict[Path, dict[str, int | float | None]]:
    """Per path, the people in it or below, their devices, the enrolled ones and the enrolled share."""
    totals: dict[Path, list[int]] = {}
    for person in people:
        for depth in range(1, len(person.home) + 1):
            row = totals.setdefault(person.home[:depth], [0, 0, 0])
            row[0] += 1
            row[1] += person.devices
            row[2] += int(person.enrolled)
    return {
        path: {
            "people": people_count,
            "devices": devices,
            "enrolled": enrolled,
            "enrolment_rate": round(enrolled / people_count, 4) if people_count else None,
        }
        for path, (people_count, devices, enrolled) in totals.items()
    }


def node_counts(
    session: Session, tenant_id: str, stale_after_seconds: int, now: datetime
) -> dict[Path, dict[str, int | float | None]]:
    """`subtree_counts` for the tenant's people with a default team."""
    paths = node_paths(session, tenant_id)
    since = now - timedelta(seconds=stale_after_seconds)
    devices: dict[uuid.UUID, list[bool]] = {}
    logins = session.scalars(
        select(Device)
        .join(User, User.id == Device.user_id)
        .where(User.tenant_id == tenant_id, Device.revoked_at.is_(None))
    )
    for device in group_logins(logins):
        last_seen = device.current.last_seen_at
        devices.setdefault(device.current.user_id, []).append(last_seen is not None and last_seen >= since)
    people = [
        Person(
            home=paths[node_id], devices=len(devices.get(user_id, [])), enrolled=any(devices.get(user_id, []))
        )
        for user_id, node_id in session.execute(
            select(User.id, User.default_node_id).where(
                User.tenant_id == tenant_id, User.default_node_id.is_not(None)
            )
        )
        if node_id in paths
    ]
    return subtree_counts(people)
