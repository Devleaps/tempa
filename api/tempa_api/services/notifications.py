"""Notifications by e-mail (TEMPA-279, docs/operations.md "Notifications"): the kinds, who may get them, each
person's settings, and the outbox that changes write to.

A change queues an event in its own transaction (`enqueue`): a draft that may need approval, an approval, a
publish or discard, a join request, an exception request. The notification job (`notification_jobs.py`) turns
each event into one mail per person who can act on it, within their part of the tree, and who did not turn the
kind off; it also writes the weekly digest and the alerts, and sends. The kinds and their recipients:

| Kind | Who gets it (the permission on the event's node) | On by default |
|------|---------------------------------------------------|---------------|
| `approval_requested` | `config.approve` on the draft's level, not its authors | yes |
| `draft_decided` | the draft's authors, not whoever approved, published or discarded it | yes |
| `join_request` | `member.write` on the node the person asks to join | yes |
| `exception_requested` | `config.approve` on the requester's node | yes |
| `exception_decided` | the requester | yes |
| `weekly_digest` | `kpi.read`: counts per team in their part of the tree | owners, node admins, team leads |
| `fleet_alert` | `device.read`: counts per team when a threshold is passed | no: each person turns it on |

Digests and alerts carry counts per team only: never a developer's name or address.
"""

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tempa_api.auth.principal import Binding, Path, Permission, Principal, role_permissions
from tempa_api.db.models import (
    ConfigDraft,
    ExceptionRequest,
    JoinRequest,
    Member,
    NotificationEvent,
    NotificationSetting,
    User,
)
from tempa_api.services.tree import node_paths

TIMEZONE = ZoneInfo("Europe/Amsterdam")
"""The digest day and the alert's day are Amsterdam days."""

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DEFAULT_DIGEST_DAY = 0


class Kind(StrEnum):
    APPROVAL_REQUESTED = "approval_requested"
    DRAFT_DECIDED = "draft_decided"
    JOIN_REQUEST = "join_request"
    EXCEPTION_REQUESTED = "exception_requested"
    EXCEPTION_DECIDED = "exception_decided"
    WEEKLY_DIGEST = "weekly_digest"
    FLEET_ALERT = "fleet_alert"


@dataclass(frozen=True)
class KindInfo:
    label: str
    description: str
    needs: Permission | None
    """Who can get it at all: holders of this permission somewhere (None: anyone, about their own things)."""
    default_roles: frozenset[str] | None = None
    """The roles it is on for by default; None: everyone who can get it."""


KINDS: dict[Kind, KindInfo] = {
    Kind.APPROVAL_REQUESTED: KindInfo(
        "A draft awaits your approval",
        "A config draft in your part of the tree needs an approval you can give.",
        Permission.CONFIG_APPROVE,
    ),
    Kind.DRAFT_DECIDED: KindInfo(
        "Your draft was approved, published or discarded",
        "Someone else approved, published or discarded a config draft you changed.",
        None,
    ),
    Kind.JOIN_REQUEST: KindInfo(
        "A join request waits",
        "Someone with a work address asked to join a node where you manage people.",
        Permission.MEMBER_WRITE,
    ),
    Kind.EXCEPTION_REQUESTED: KindInfo(
        "An exception request awaits you",
        "A developer in your part of the tree asked for an exception from a denied tool call.",
        Permission.CONFIG_APPROVE,
    ),
    Kind.EXCEPTION_DECIDED: KindInfo(
        "Your exception request was decided",
        "An approver turned your exception request into a draft or declined it.",
        None,
    ),
    Kind.WEEKLY_DIGEST: KindInfo(
        "Weekly team digest",
        "Enrolment, active use, denials compared with the week before and stale devices, per team.",
        Permission.KPI_READ,
        frozenset({"platform_owner", "node_admin", "team_lead"}),
    ),
    Kind.FLEET_ALERT: KindInfo(
        "Fleet alerts",
        "When stale devices, devices behind on config or denials in your part of the tree pass a threshold.",
        Permission.DEVICE_READ,
        # Off until a person turns it on: while a threshold stays passed it mails every day, and the weekly
        # digest already reports the same counts.
        frozenset(),
    ),
}


# --- who may get what, and who wants it (pure) --------------------------------------------------------------


def available(kind: Kind, principal: Principal) -> bool:
    """Whether the person can get the kind at all: they hold its permission somewhere."""
    needs = KINDS[kind].needs
    return needs is None or bool(principal.scopes(needs))


def default_on(kind: Kind, principal: Principal) -> bool:
    info = KINDS[kind]
    if not available(kind, principal):
        return False
    if info.default_roles is None or info.needs is None:
        return True
    return any(
        b.role in info.default_roles and info.needs in role_permissions(b.role) for b in principal.bindings
    )


def chosen(setting: NotificationSetting | None, kind: Kind) -> bool | None:
    value = setting.kinds.get(kind.value) if setting is not None else None
    return value if isinstance(value, bool) else None


def wants(kind: Kind, principal: Principal, setting: NotificationSetting | None) -> bool:
    """Whether the person gets the kind: they can, and they turned it on or left their roles' default on."""
    if not available(kind, principal):
        return False
    choice = chosen(setting, kind)
    return default_on(kind, principal) if choice is None else choice


def digest_day(setting: NotificationSetting | None) -> int:
    if setting is None or setting.digest_day is None:
        return DEFAULT_DIGEST_DAY
    return setting.digest_day


def local(now: datetime) -> datetime:
    return now.astimezone(TIMEZONE)


def digest_due(setting: NotificationSetting | None, now: datetime, hour: int) -> bool:
    """The person's digest day in Amsterdam, from `hour` on."""
    at = local(now)
    return at.weekday() == digest_day(setting) and at.hour >= hour


def iso_week(now: datetime) -> str:
    year, week, _ = local(now).isocalendar()
    return f"{year}-W{week:02d}"


# --- the people of a tenant ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Person:
    user: User
    principal: Principal
    setting: NotificationSetting | None


def people(session: Session, tenant_id: str) -> list[Person]:
    """Everyone admitted to the tenant with a role, with their bindings and settings: the possible recipients.
    One query per table, whatever the size of the tenant."""
    paths = node_paths(session, tenant_id)
    bindings: dict[uuid.UUID, set[Binding]] = {}
    for user_id, node_id, role in session.execute(
        select(Member.user_id, Member.node_id, Member.role)
        .join(User, User.id == Member.user_id)
        .where(User.tenant_id == tenant_id)
    ):
        if node_id in paths:
            bindings.setdefault(user_id, set()).add(Binding(paths[node_id], role))
    settings = {
        s.user_id: s
        for s in session.scalars(
            select(NotificationSetting).where(NotificationSetting.tenant_id == tenant_id)
        )
    }
    users = session.scalars(
        select(User).where(User.tenant_id == tenant_id, User.pending_since.is_(None)).order_by(User.email)
    )
    return [
        Person(
            user,
            Principal(
                user_id=user.id,
                tenant_id=tenant_id,
                email=user.email,
                name=user.name,
                bindings=tuple(sorted(bindings.get(user.id, ()), key=lambda b: (b.path, b.role))),
            ),
            settings.get(user.id),
        )
        for user in users
        if user.id in bindings
    ]


def can_act(people: Iterable[Person], kind: Kind, permission: Permission, path: Path) -> list[Person]:
    """The people with `permission` on the node at `path` (a role there or above) who want the kind."""
    return [p for p in people if p.principal.can(permission, path) and wants(kind, p.principal, p.setting)]


def by_address(people: Iterable[Person], addresses: Iterable[str], kind: Kind) -> list[Person]:
    """The people with one of these addresses (the audit actors of a draft) who want the kind."""
    wanted = {a.lower() for a in addresses}
    return [p for p in people if p.user.email.lower() in wanted and wants(kind, p.principal, p.setting)]


# --- the outbox ---------------------------------------------------------------------------------------------


def enqueue(
    session: Session,
    tenant_id: str,
    kind: Kind,
    subject: str,
    period: str,
    payload: Mapping[str, Any],
    *,
    again: bool = False,
) -> None:
    """Queue an event in the caller's transaction (committed or rolled back with the change). The same
    (tenant, kind, subject, period) is queued once; `again` moves an existing one forward instead (a draft's
    quiet period starts over, and it is handled again)."""
    now = datetime.now(UTC)
    values = {
        "tenant_id": tenant_id,
        "kind": kind.value,
        "subject": subject,
        "period": period,
        "payload": dict(payload),
        "not_before": now,
        "created_at": now,
    }
    statement = insert(NotificationEvent).values(**values)
    if again:
        statement = statement.on_conflict_do_update(
            constraint="uq_notification_events_key",
            set_={"payload": statement.excluded.payload, "not_before": now, "processed_at": None},
        )
    else:
        statement = statement.on_conflict_do_nothing(constraint="uq_notification_events_key")
    session.execute(statement)


def draft_changed(session: Session, draft: ConfigDraft) -> None:
    """A draft was started or changed: its approvers hear about it once it stays unchanged for the quiet
    period, if it then needs an approval they can give."""
    enqueue(
        session,
        draft.tenant_id,
        Kind.APPROVAL_REQUESTED,
        str(draft.id),
        "open",
        {"revision": draft.revision},
        again=True,
    )


def draft_decided(
    session: Session, draft: ConfigDraft, outcome: str, actor: str, period: str, **details: Any
) -> None:
    """Someone approved, published or discarded a draft: its other authors hear it."""
    enqueue(
        session,
        draft.tenant_id,
        Kind.DRAFT_DECIDED,
        str(draft.id),
        period,
        {"outcome": outcome, "actor": actor, "title": draft.title, "revision": draft.revision, **details},
    )


def join_requested(session: Session, request: JoinRequest, path: Path, domain: str) -> None:
    """Someone asked to join a node through their e-mail domain: who manages people there hears it."""
    enqueue(
        session,
        request.tenant_id,
        Kind.JOIN_REQUEST,
        str(request.id),
        "pending",
        {"path": list(path), "domain": domain},
    )


def exception_request_event(session: Session, request: ExceptionRequest, event: str) -> None:
    """An exception request was created (its approvers hear it: `config.approve` on the requester's node) or
    turned into a draft or declined (the requester hears it). A withdrawn request mails nobody."""
    if event == "withdrawn":
        return
    kind = Kind.EXCEPTION_REQUESTED if event == "created" else Kind.EXCEPTION_DECIDED
    enqueue(session, request.tenant_id, kind, str(request.id), event, {"event": event, "node": request.node})


# --- a person's settings ------------------------------------------------------------------------------------


def setting_of(session: Session, user: User) -> NotificationSetting | None:
    return session.get(NotificationSetting, user.id)


def settings_json(principal: Principal, setting: NotificationSetting | None, mail: bool) -> dict[str, Any]:
    return {
        "mail_configured": mail,
        "timezone": str(TIMEZONE),
        "digest_day": DAYS[digest_day(setting)],
        "digest_day_default": setting is None or setting.digest_day is None,
        "kinds": [
            {
                "kind": kind.value,
                "label": KINDS[kind].label,
                "description": KINDS[kind].description,
                "available": available(kind, principal),
                "default": default_on(kind, principal),
                "enabled": wants(kind, principal, setting),
                "chosen": chosen(setting, kind),
            }
            for kind in Kind
        ],
    }


def change(
    session: Session,
    user: User,
    kinds: Mapping[Kind, bool | None] | None,
    day: int | None,
    day_given: bool,
) -> tuple[NotificationSetting, dict[str, Any]]:
    """Apply a change: per kind `True`/`False` sets it, `None` returns it to the roles' default; the digest
    day likewise. What changed, for the audit entry."""
    setting = setting_of(session, user)
    if setting is None:
        setting = NotificationSetting(user_id=user.id, tenant_id=user.tenant_id, kinds={})
        session.add(setting)
    changed: dict[str, Any] = {}
    current = dict(setting.kinds or {})
    for kind, value in (kinds or {}).items():
        if current.get(kind.value) == value or (value is None and kind.value not in current):
            continue
        if value is None:
            current.pop(kind.value, None)
        else:
            current[kind.value] = value
        changed[kind.value] = value
    setting.kinds = current
    if day_given and setting.digest_day != day:
        setting.digest_day = day
        changed["digest_day"] = DAYS[day] if day is not None else None
    setting.updated_at = datetime.now(UTC)
    return setting, changed
