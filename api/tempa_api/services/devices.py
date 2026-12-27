"""Devices and logins. A row of the `devices` table is a *login*: the result of one `tempa login`. A *device*
is one installation of the CLI on a machine, for one user in one tenant, and may have several logins.

`group_logins` is the one place that decides which logins are the same device; everything that lists or counts
devices uses it. It is pure, and for display and counting only: a login is never revoked because of its
hostname.

The installation ID is a random UUID the CLI made and sends. The client chooses it, so it proves nothing: it
only groups, or replaces, logins of the user who signed in.
"""

import re
import uuid
from collections.abc import Hashable, Iterable
from dataclasses import dataclass
from datetime import datetime

from tempa_api.db.models import Device

INSTALLATION_ID = r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
"""A random (version 4) UUID in its usual form; other versions can hold a hardware address."""


def parse_installation_id(value: str | None) -> uuid.UUID | None:
    """The installation ID a CLI sent; None when it sent none (an older CLI). ValueError for anything else."""
    if value is None or not value.strip():
        return None
    if not re.fullmatch(INSTALLATION_ID, value):
        raise ValueError("installation_id is not a random UUID")
    return uuid.UUID(value)


def os_family(os: str | None) -> str | None:
    """One name per OS: the CLI says `macos` and `windows` at login, `darwin` and `win32` in a heartbeat."""
    if os is None:
        return None
    return {"darwin": "macos", "win32": "windows"}.get(os.lower(), os.lower())


@dataclass(frozen=True)
class InstalledDevice:
    logins: tuple[Device, ...]
    """At least one: the ones that are not revoked first, then the last seen first."""

    @property
    def current(self) -> Device:
        """The login the device is shown by: the last seen one that is not revoked, if any."""
        return self.logins[0]

    @property
    def by_name(self) -> bool:
        """Some of its logins are only here because of their hostname and OS: two machines with one name look
        like one device then."""
        return len(self.logins) > 1 and any(login.installation_id is None for login in self.logins)


def _recency(login: Device) -> tuple[bool, bool, datetime]:
    seen = login.last_seen_at
    return (login.revoked_at is None, seen is not None, seen or login.created_at)


def group_logins(logins: Iterable[Device]) -> list[InstalledDevice]:
    """The devices these logins belong to, in the order their first login comes.

    A login with an installation ID belongs to that installation of its user. One without (an older CLI) is
    grouped by user, hostname and OS, and joins the installation with that hostname and OS when the user has
    exactly one; with several it cannot tell which, so it stays apart. One without a hostname is alone."""
    rows = list(logins)
    installations: dict[Hashable, set[uuid.UUID]] = {}
    for login in rows:
        if login.installation_id is not None and login.revoked_at is None:
            installations.setdefault(_name_key(login), set()).add(login.installation_id)

    def key(login: Device) -> Hashable:
        if login.installation_id is not None:
            return (login.user_id, login.installation_id)
        if login.name is None:
            return login.id
        named = installations.get(_name_key(login), set())
        return (login.user_id, next(iter(named))) if len(named) == 1 else _name_key(login)

    groups: dict[Hashable, list[Device]] = {}
    for login in rows:
        groups.setdefault(key(login), []).append(login)
    return [InstalledDevice(tuple(sorted(g, key=_recency, reverse=True))) for g in groups.values()]


def _name_key(login: Device) -> Hashable:
    return (login.user_id, login.name, os_family(login.os))


def device_of(logins: Iterable[Device], login_id: uuid.UUID) -> InstalledDevice | None:
    """The device with this login."""
    return next((d for d in group_logins(logins) if any(x.id == login_id for x in d.logins)), None)
