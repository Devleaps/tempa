"""Heartbeats from the CLI and the device registry (fleet health)."""

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import PrincipalDep, check, rate_limited, require_any
from tempa_api.auth.principal import Path, Permission, Principal, is_within
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import ConfigRollout, ConfigVersion, Device, Node, User
from tempa_api.routes.device import RevokeDevice, device_home, device_json, revoke
from tempa_api.services import cli_versions, tenant_settings
from tempa_api.services.config import live_version
from tempa_api.services.devices import INSTALLATION_ID, InstalledDevice, group_logins
from tempa_api.services.tree import node_paths

router = APIRouter(prefix="/v1", tags=["fleet"])

DeviceReader = Annotated[Principal, Depends(require_any(Permission.DEVICE_READ))]


AccountKind = Literal["api_key", "cloud", "team_or_enterprise", "personal", "unknown"]


class TrainingAttestation(BaseModel):
    """`tempa attest --no-training` (TEMPA-132): the developer's statement, not something Tempa can see."""

    attested_at: datetime
    cli_version: str = Field(max_length=32)


class Heartbeat(BaseModel):
    cli_version: str = Field(max_length=32)
    harness: str | None = Field(default=None, max_length=32)
    harness_version: str | None = Field(default=None, max_length=32)
    os: str | None = Field(default=None, max_length=64)
    profile_version: str | None = Field(default=None, max_length=64)
    cache_age_seconds: int | None = Field(default=None, ge=0)
    account_kind: AccountKind | None = None
    """The kind of Claude account of the device's last session (TEMPA-132); never which account."""
    account_signal: str | None = Field(default=None, max_length=32, pattern=r"^[a-z_]+$")
    training_attestation: TrainingAttestation | None = None
    installation_id: str | None = Field(default=None, pattern=INSTALLATION_ID)
    """The random UUID of this installation of the CLI; absent from an older CLI."""


def record_account(device: Device, body: Heartbeat) -> None:
    """The account fields of a heartbeat. A CLI from before TEMPA-132 sends none and changes nothing."""
    if body.account_kind is not None:
        device.account_kind = body.account_kind
        device.account_signal = body.account_signal
    if "training_attestation" in body.model_fields_set:
        attestation = body.training_attestation
        device.training_attested_at = attestation.attested_at if attestation else None
        device.training_attested_cli = attestation.cli_version if attestation else None


def _version(value: str) -> tuple[int, ...]:
    """Numeric release parts of a semver string; pre-release suffixes sort as the release."""
    return tuple(int(p) for p in re.findall(r"\d+", value.split("-")[0].split("+")[0])[:3])


def update_available(current: str, latest: str) -> bool:
    try:
        return _version(latest) > _version(current)
    except ValueError:
        return False


def is_stale(device: Device, settings: Settings, now: datetime) -> bool:
    return device.last_seen_at is None or now - device.last_seen_at > timedelta(
        seconds=settings.device_stale_after_seconds
    )


CliVersionHeader = Annotated[str | None, Header(alias=cli_versions.CLI_VERSION_HEADER)]
"""The CLI's own version, sent on every request (TEMPA-114); absent from a CLI before it."""


def cli_update_headers(
    session: Session, settings: Settings, tenant_id: str, cli_version: str | None
) -> dict[str, str]:
    """`X-Tempa-Cli-Update` for a CLI that should update (TEMPA-114); empty when it need not, or did not say
    which version it is. Never a refusal: an old CLI keeps working."""
    minimum = tenant_settings.load(session, settings, tenant_id).min_cli_version
    value = cli_versions.update_header(cli_version, minimum, settings.latest_cli_version)
    return {cli_versions.CLI_UPDATE_HEADER: value} if value else {}


@router.post("/heartbeat", dependencies=[Depends(rate_limited("heartbeat"))])
def heartbeat(
    body: Heartbeat,
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    response: Response,
) -> dict[str, Any]:
    if principal.device_id is None:
        raise HTTPException(400, "heartbeats come from a device; log in with tempa login")
    device = session.get(Device, principal.device_id)
    assert device is not None
    device.cli_version = body.cli_version
    device.harness = body.harness
    device.harness_version = body.harness_version
    device.os = body.os or device.os
    device.profile_version = body.profile_version
    device.cache_age_seconds = body.cache_age_seconds
    record_account(device, body)
    if body.installation_id is not None:
        # Only this login's own row: a heartbeat groups a login with its device, it never ends another one.
        device.installation_id = uuid.UUID(body.installation_id)
    device.last_seen_at = datetime.now(UTC)
    session.commit()
    minimum = tenant_settings.load(session, settings, principal.tenant_id).min_cli_version
    notice = cli_versions.update_header(body.cli_version, minimum, settings.latest_cli_version)
    if notice:
        response.headers[cli_versions.CLI_UPDATE_HEADER] = notice
    return {
        "latest_cli_version": settings.latest_cli_version,
        "update_available": update_available(body.cli_version, settings.latest_cli_version),
        "stale_after_seconds": settings.device_stale_after_seconds,
        "min_cli_version": minimum,
        "cli_status": cli_versions.status(body.cli_version, minimum, settings.latest_cli_version),
    }


def _node_scope(session: Session, principal: Principal, key: str) -> Path:
    found = session.scalar(select(Node.id).where(Node.tenant_id == principal.tenant_id, Node.key == key))
    if found is None:
        raise HTTPException(404, "no such node")
    path = node_paths(session, principal.tenant_id)[found]
    check(principal, Permission.DEVICE_READ, path)
    return path


def logins_json(device: InstalledDevice, settings: Settings, now: datetime) -> dict[str, Any]:
    """The logins under a device. `active`: not revoked and seen within the stale window."""
    return {
        "logins": [
            {
                "id": str(login.id),
                "created_at": login.created_at.isoformat(),
                "last_seen_at": login.last_seen_at.isoformat() if login.last_seen_at else None,
                "revoked_at": login.revoked_at.isoformat() if login.revoked_at else None,
                "active": login.revoked_at is None and not is_stale(login, settings, now),
                "cli_version": login.cli_version,
                "harness": login.harness,
                "harness_version": login.harness_version,
            }
            for login in device.logins
        ],
        "grouped_by_name": device.by_name,
    }


FleetFilter = Literal["stale", "behind"]
"""`stale`: no heartbeat within the stale window; `behind`: the last heartbeat named another config version
than the one the device should run (part of TEMPA-250, #479)."""


def fleet_devices(
    session: Session,
    settings: Settings,
    principal: Principal,
    scopes: list[Path],
    *,
    include_revoked: bool = False,
    only: FleetFilter | None = None,
) -> list[dict[str, Any]]:
    """Devices whose owner's default team lies in `scopes`, with health per device: what Fleet lists and the
    overview counts, so their numbers are the same. One entry per device (`services/devices.py`), shown by its
    last seen login (`id` and the health fields are that login's), with its `logins`."""
    now = datetime.now(UTC)
    current = current_versions(session, principal.tenant_id)
    query = (
        select(Device, User)
        .join(User, Device.user_id == User.id)
        .where(User.tenant_id == principal.tenant_id)
    )
    if not include_revoked:
        query = query.where(Device.revoked_at.is_(None))
    rows = session.execute(query).all()
    owners = {user.id: user for _, user in rows}
    homes = {user.id: device_home(session, principal.tenant_id, user) for user in owners.values()}
    devices = []
    for installed in group_logins(login for login, _ in rows):
        device = installed.current
        user, home = owners[device.user_id], homes[device.user_id]
        if not any(is_within(home, s) for s in scopes):
            continue
        devices.append(
            device_json(device, user, home)
            | {
                "stale": is_stale(device, settings, now),
                "update_available": bool(
                    device.cli_version and update_available(device.cli_version, settings.latest_cli_version)
                ),
                "config": config_state(device, current),
            }
            | logins_json(installed, settings, now)
        )
    if only == "stale":
        devices = [d for d in devices if d["stale"]]
    elif only == "behind":
        devices = [d for d in devices if d["config"] == "behind"]
    devices.sort(key=lambda d: (d["node"], d["user"], d["name"] or ""))
    return devices


@router.get("/devices")
def list_devices(
    principal: DeviceReader,
    settings: SettingsDep,
    session: SessionDep,
    include_revoked: bool = False,
    node: Annotated[
        str | None,
        Query(min_length=1, max_length=200, description="only devices whose owner's default team is in it"),
    ] = None,
    filter: Annotated[
        FleetFilter | None, Query(description="stale: no recent heartbeat; behind: not on the current config")
    ] = None,
) -> dict[str, Any]:
    """Devices whose owner's default team lies in the caller's subtrees (with `node`: in that node's subtree,
    403 outside the caller's), with health per device and its logins; `filter` keeps the stale ones or the
    ones behind on the config. A device is one installation of the CLI, not one login."""
    scopes = principal.scopes(Permission.DEVICE_READ)
    if node is not None:
        scopes = [_node_scope(session, principal, node)]
    devices = fleet_devices(
        session, settings, principal, scopes, include_revoked=include_revoked, only=filter
    )
    return {
        "latest_cli_version": settings.latest_cli_version,
        "stale_after_seconds": settings.device_stale_after_seconds,
        "filter": filter,
        "devices": devices,
    }


# --- the person's own devices: My devices (TEMPA-277) -------------------------------------------------------

ConfigState = Literal["in_sync", "behind", "unknown"]


@dataclass(frozen=True)
class Yardstick:
    """What a device is measured against: now, the tenant's current config versions and its CLI minimum."""

    settings: Settings
    now: datetime
    current: frozenset[str]
    min_cli_version: str | None


def yardstick(session: Session, settings: Settings, tenant_id: str) -> Yardstick:
    minimum = tenant_settings.load(session, settings, tenant_id).min_cli_version
    return Yardstick(settings, datetime.now(UTC), current_versions(session, tenant_id), minimum)


def current_versions(session: Session, tenant_id: str) -> frozenset[str]:
    """The config versions a device in sync runs: the live one, and a staged rollout's on its canary nodes."""
    live = live_version(session, tenant_id)
    staged = session.scalar(
        select(ConfigVersion.source_ref)
        .join(ConfigRollout, ConfigRollout.version_id == ConfigVersion.id)
        .where(ConfigRollout.tenant_id == tenant_id, ConfigRollout.status == "active")
    )
    return frozenset(ref for ref in (live.source_ref if live else None, staged) if ref)


def config_state(device: Device, current: frozenset[str]) -> ConfigState:
    """Whether the device's last heartbeat named a version it should run; unknown before its first sync or
    while nothing is published."""
    if not device.profile_version or not current:
        return "unknown"
    return "in_sync" if device.profile_version in current else "behind"


def person(principal: PrincipalDep) -> Principal:
    """The caller as a person: a config token for CI has no devices of its own (fail closed, 403)."""
    if principal.via == "config_token":
        raise HTTPException(403, "a config token has no devices; sign in as a person")
    return principal


PersonDep = Annotated[Principal, Depends(person)]


def my_device_json(installed: InstalledDevice, user: User, home: Path, measure: Yardstick) -> dict[str, Any]:
    device = installed.current
    latest = measure.settings.latest_cli_version
    return (
        device_json(device, user, home)
        | {
            "stale": is_stale(device, measure.settings, measure.now),
            "update_available": bool(device.cli_version and update_available(device.cli_version, latest)),
            "cli_status": cli_versions.status(device.cli_version, measure.min_cli_version, latest),
            "config": config_state(device, measure.current),
        }
        | logins_json(installed, measure.settings, measure.now)
    )


def own_user(session: Session, principal: Principal) -> User:
    user = session.get(User, principal.user_id)
    if user is None or user.tenant_id != principal.tenant_id:
        raise HTTPException(404, "no such user")
    return user


@router.get("/me/devices")
def my_devices(principal: PersonDep, settings: SettingsDep, session: SessionDep) -> dict[str, Any]:
    """Your own devices in this tenant (not the revoked ones), the last seen first, each with whether it is
    stale, its CLI can update and its config is in sync, and its logins. Anyone signed in; nobody else's
    devices."""
    user = own_user(session, principal)
    measure = yardstick(session, settings, principal.tenant_id)
    home = device_home(session, principal.tenant_id, user)
    rows = session.scalars(select(Device).where(Device.user_id == user.id, Device.revoked_at.is_(None)))
    # The last seen first; devices that never sent a heartbeat after them, the newest first.
    ordered = sorted(
        group_logins(rows),
        key=lambda d: (d.current.last_seen_at is not None, d.current.last_seen_at or d.current.created_at),
        reverse=True,
    )
    live = live_version(session, principal.tenant_id)
    return {
        "latest_cli_version": settings.latest_cli_version,
        "min_cli_version": measure.min_cli_version,
        "stale_after_seconds": settings.device_stale_after_seconds,
        "live_version": live.source_ref if live else None,
        "devices": [my_device_json(d, user, home, measure) for d in ordered],
    }


@router.post("/me/devices/{device_id}/revoke")
def revoke_my_device(
    device_id: uuid.UUID,
    principal: PersonDep,
    settings: SettingsDep,
    session: SessionDep,
    body: RevokeDevice | None = None,
) -> dict[str, Any]:
    """Revoke one of your own devices, by the id of any of its logins: that login, every other one on the same
    installation and the ones named in `logins` stop working at once and cannot refresh; it logs in again with
    `tempa login`. 404 for a device that is not yours, whoever's it is."""
    user = own_user(session, principal)
    device = session.get(Device, device_id)
    if device is None or device.user_id != user.id:
        raise HTTPException(404, "no such device of yours")
    home = device_home(session, principal.tenant_id, user)
    also = body.logins if body else ()
    revoke(session, principal, device, user, home, audit.Action.DEVICE_REVOKE_OWN, also)
    measure = yardstick(session, settings, principal.tenant_id)
    return {"device": my_device_json(InstalledDevice((device,)), user, home, measure)}
