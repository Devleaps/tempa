"""The notification job (TEMPA-279, docs/operations.md "Notifications"): events become mails, the weekly
digest and the alerts are written, and mails go out through the installation's mail transport.

Every replica runs it every `TEMPA_NOTIFICATION_SECONDS`, one tenant at a time, each in a session bound to it:

1. **Events**: due events are claimed with `FOR UPDATE SKIP LOCKED` (one replica each), turned into one
   delivery per person who can act on them (`notifications.py`) and marked handled, in one transaction. A
   draft's "awaits approval" event waits until the draft has been unchanged for the quiet period.
2. **Digest and alerts** (at most every `SCHEDULE_EVERY` per replica, one replica per tenant at a time on an
   advisory lock): a digest for each person whose digest day it is (Europe/Amsterdam), once per ISO week, and
   an alert at most once per Amsterdam day for each person whose part of the tree passes a threshold.
3. **Sending**: one pending delivery at a time, claimed with `SKIP LOCKED`, sent and marked sent in the same
   transaction. Deliveries are unique per (kind, subject, period, person), so a retried job, a second
   replica or a redelivered event never sends a mail twice. A failure is retried with a backoff, at most
   `MAX_ATTEMPTS` times.

Without a mail transport (`TEMPA_MAIL_TRANSPORT=none`) nothing is sent: due events are marked handled without
deliveries, and no digest or alert is written. Rows older than `TEMPA_NOTIFICATION_RETENTION_DAYS` go.
"""

import asyncio
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, delete, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from tempa_api import kpis
from tempa_api.auth.principal import Path, Permission, is_within
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import (
    ConfigDraft,
    Device,
    ExceptionRequest,
    JoinRequest,
    NotificationDelivery,
    NotificationEvent,
    Tenant,
    User,
)
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.mail import MailError, MailTransport, OutgoingMail, transport_for
from tempa_api.routes.fleet import config_state, current_versions, is_stale
from tempa_api.services import approvals, branding, drafts, tenant_settings
from tempa_api.services.devices import group_logins
from tempa_api.services.notifications import (
    Kind,
    Person,
    by_address,
    can_act,
    digest_due,
    iso_week,
    local,
    wants,
)
from tempa_api.services.notifications import people as people_of
from tempa_api.services.tree import node_paths
from tempa_api.telemetry_store import StoreUnavailable, TelemetryStore, stores

log = logging.getLogger("tempa.notifications")

MAX_ATTEMPTS = 5
FIRST_BACKOFF = timedelta(minutes=1)
SCHEDULE_EVERY = timedelta(minutes=15)
EVENTS_PER_RUN = 100
SENDS_PER_RUN = 200
SCHEDULE_LOCK = 2_790_279
"""With the tenant's hash: one replica writes a tenant's digests and alerts at a time."""

StoreFor = Callable[[Settings], TelemetryStore | None]
"""The installation's telemetry store (`stores.from_settings`), or None without one."""


@dataclass(frozen=True)
class Mail:
    """A delivery to write: one mail for one person."""

    person: Person
    period: str
    subject: str
    body: str


def _link(settings: Settings, path: str) -> str:
    return f"{settings.web_url.rstrip('/')}{path}"


def _footer(settings: Settings) -> str:
    page = _link(settings, "/me/notifications")
    return f"\n\nYou get this mail from Tempa. Choose which mails you get: {page}\n"


@dataclass(frozen=True)
class Context:
    session: Session
    settings: Settings
    tenant_id: str
    people: list[Person]


def add_deliveries(ctx: Context, kind: Kind, subject: str, mails: Sequence[Mail]) -> int:
    """Write the deliveries; one that exists (the same kind, subject, period and person) is left alone, so
    handling an event or a digest again writes nothing. Returns how many are new."""
    added = 0
    for mail in mails:
        result = ctx.session.execute(
            insert(NotificationDelivery)
            .values(
                tenant_id=ctx.tenant_id,
                kind=kind.value,
                subject=subject,
                period=mail.period,
                user_id=mail.person.user.id,
                mail_subject=mail.subject,
                body=mail.body + _footer(ctx.settings),
                status="pending",
            )
            .on_conflict_do_nothing(constraint="uq_notification_deliveries_key")
            .returning(NotificationDelivery.id)
        )
        added += int(result.scalar() is not None)
    return added


# --- events -------------------------------------------------------------------------------------------------


def approval_mails(ctx: Context, event: NotificationEvent) -> tuple[str, list[Mail]]:
    """A draft that stayed unchanged for the quiet period and needs approvals: everyone who may give one."""
    draft = ctx.session.get(ConfigDraft, uuid.UUID(event.subject))
    if draft is None or draft.status != "open" or not draft.valid:
        return event.subject, []
    effective = tenant_settings.load(ctx.session, ctx.settings, ctx.tenant_id)
    if drafts.git_refusal(effective) is not None or effective.publish_approvals is None:
        return event.subject, []
    status = drafts.approval_status(ctx.session, effective, draft)
    if not status.missing:
        return event.subject, []
    given = {a.approver.lower() for a in status.approvals}
    level = tuple(status.level)
    recipients = [
        p
        for p in can_act(ctx.people, Kind.APPROVAL_REQUESTED, Permission.CONFIG_APPROVE, level)
        if not approvals.is_author(draft, p.user.email) and p.user.email.lower() not in given
    ]
    subject = f"A config draft awaits your approval: {draft.title}"
    body = (
        f'The config draft "{draft.title}" changes {level[-1]} and needs {status.missing} more approval(s) '
        f"({status.required} in all) from someone with config.approve on {level[-1]} or above.\n\n"
        f"Review it: {_link(ctx.settings, f'/config/drafts/{draft.id}')}"
    )
    return event.subject, [Mail(p, f"r{draft.revision}", subject, body) for p in recipients]


OUTCOMES = {o: o for o in ("approved", "published", "staged", "discarded")}


def decided_mails(ctx: Context, event: NotificationEvent) -> tuple[str, list[Mail]]:
    """A draft someone approved, published or discarded: its other authors."""
    draft = ctx.session.get(ConfigDraft, uuid.UUID(event.subject))
    if draft is None:
        return event.subject, []
    payload = event.payload
    outcome = OUTCOMES.get(str(payload.get("outcome")), "changed")
    actor = str(payload.get("actor") or "")
    authors = {a for a in (draft.editors or [])} | {a for a in (draft.created_by,) if a}
    recipients = [
        p
        for p in by_address(ctx.people, authors, Kind.DRAFT_DECIDED)
        if p.user.email.lower() != actor.lower()
    ]
    title = str(payload.get("title") or draft.title)
    subject = f"Your config draft was {outcome}: {title}"
    lines = [f'{actor} {outcome} the config draft "{title}" (revision {payload.get("revision")}).']
    if outcome == "approved" and payload.get("required"):
        lines.append(
            f"It has {payload.get('approvals')} of the {payload.get('required')} approvals it needs."
        )
    lines.append(f"\nOpen it: {_link(ctx.settings, f'/config/drafts/{draft.id}')}")
    return event.subject, [Mail(p, event.period, subject, "\n".join(lines)) for p in recipients]


def join_mails(ctx: Context, event: NotificationEvent) -> tuple[str, list[Mail]]:
    """A join request that still waits: who manages people on its node."""
    request = ctx.session.get(JoinRequest, uuid.UUID(event.subject))
    if request is None or request.status != "pending":
        return event.subject, []
    path: Path = tuple(str(p) for p in event.payload.get("path") or ())
    if not path:
        return event.subject, []
    recipients = can_act(ctx.people, Kind.JOIN_REQUEST, Permission.MEMBER_WRITE, path)
    domain = str(event.payload.get("domain") or "your domain")
    subject = f"A join request for {path[-1]} waits"
    body = (
        f"Someone with an address at {domain} signed in and asked to join {path[-1]} as a developer. "
        "They get access once someone who manages people there approves.\n\n"
        f"Approve or deny it: {_link(ctx.settings, '/people')}"
    )
    return event.subject, [Mail(p, event.period, subject, body) for p in recipients]


def _exception_request(ctx: Context, event: NotificationEvent) -> ExceptionRequest | None:
    try:
        return ctx.session.get(ExceptionRequest, uuid.UUID(event.subject))
    except ValueError:
        return None


def exception_requested_mails(ctx: Context, event: NotificationEvent) -> tuple[str, list[Mail]]:
    """An exception request that is still open: who may approve config on the requester's node."""
    request = _exception_request(ctx, event)
    if request is None or request.status != "open":
        return event.subject, []
    path = next((p for p in node_paths(ctx.session, ctx.tenant_id).values() if p[-1] == request.node), None)
    if path is None:
        return event.subject, []
    recipients = [
        p
        for p in can_act(ctx.people, Kind.EXCEPTION_REQUESTED, Permission.CONFIG_APPROVE, path)
        if p.user.id != request.requester_id
    ]
    subject = f"An exception request for {request.node} awaits you"
    body = (
        f"A developer on {request.node} asked for an exception from a {request.verdict} of {request.tool} "
        f"by {', '.join(request.policy_ids) or 'a policy'}.\n\n"
        f"Make a draft or decline it: {_link(ctx.settings, '/guardrails/exceptions')}"
    )
    return event.subject, [Mail(p, event.period, subject, body) for p in recipients]


DECISIONS = {"drafted": "turned into a config draft", "declined": "declined"}


def exception_decided_mails(ctx: Context, event: NotificationEvent) -> tuple[str, list[Mail]]:
    """An exception request turned into a draft or declined: its requester."""
    request = _exception_request(ctx, event)
    outcome = DECISIONS.get(event.period)
    if request is None or outcome is None:
        return event.subject, []
    recipients = [
        p
        for p in ctx.people
        if p.user.id == request.requester_id and wants(Kind.EXCEPTION_DECIDED, p.principal, p.setting)
    ]
    subject = f"Your exception request was {outcome}"
    lines = [f"Your exception request for {request.tool} on {request.node} was {outcome}."]
    if event.period == "drafted":
        lines.append("The draft goes through the normal approval and publish before it applies.")
    lines.append(f"\nSee it: {_link(ctx.settings, '/me/decisions')}")
    return event.subject, [Mail(p, event.period, subject, "\n".join(lines)) for p in recipients]


EventHandler = Callable[[Context, NotificationEvent], tuple[str, list[Mail]]]
HANDLERS: dict[str, EventHandler] = {
    Kind.APPROVAL_REQUESTED.value: approval_mails,
    Kind.DRAFT_DECIDED.value: decided_mails,
    Kind.JOIN_REQUEST.value: join_mails,
    Kind.EXCEPTION_REQUESTED.value: exception_requested_mails,
    Kind.EXCEPTION_DECIDED.value: exception_decided_mails,
}


def handle_events(session: Session, settings: Settings, tenant_id: str, now: datetime, mail_on: bool) -> int:
    """Turn the tenant's due events into deliveries (or, without mail, only mark them handled). Each event is
    claimed `SKIP LOCKED` and handled in its own transaction. Returns the deliveries written."""
    quiet = now - timedelta(minutes=settings.notification_quiet_minutes)
    due = or_(
        and_(NotificationEvent.kind != Kind.APPROVAL_REQUESTED.value, NotificationEvent.not_before <= now),
        and_(NotificationEvent.kind == Kind.APPROVAL_REQUESTED.value, NotificationEvent.not_before <= quiet),
    )
    written = 0
    people: list[Person] | None = None
    for _ in range(EVENTS_PER_RUN):
        event = session.scalar(
            select(NotificationEvent)
            .where(NotificationEvent.tenant_id == tenant_id, NotificationEvent.processed_at.is_(None), due)
            .order_by(NotificationEvent.not_before)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if event is None:
            session.rollback()
            break
        handler = HANDLERS.get(event.kind)
        if mail_on and handler is not None:
            if people is None:
                people = people_of(session, tenant_id)
            ctx = Context(session, settings, tenant_id, people)
            subject, mails = handler(ctx, event)
            written += add_deliveries(ctx, Kind(event.kind), subject, mails)
        event.processed_at = now
        session.commit()
    return written


# --- digest and alerts --------------------------------------------------------------------------------------


@dataclass
class TeamCounts:
    """Counts for one team (a node key): never a person."""

    team: str
    developers: int = 0
    enrolled: int = 0
    stale_devices: int = 0
    behind_devices: int = 0
    active: int | None = None
    denials: int | None = None
    denials_before: int | None = None


@dataclass(frozen=True)
class Fleet:
    """The tenant's people and devices, once per run: (home path, enrolled) per person with a default team (as
    the enrolment KPI counts them), (home, stale, behind) per device with a login that is not revoked, its
    home the owner's default team or else the tenant (as Fleet and the overview count them,
    `routes/fleet.py`)."""

    people: list[tuple[Path, bool]]
    devices: list[tuple[Path, bool, bool]]


def fleet_of(session: Session, settings: Settings, tenant_id: str, now: datetime) -> Fleet:
    """One query per table; staleness and the config state as Fleet decides them, at `now`."""
    paths = node_paths(session, tenant_id)
    current = current_versions(session, tenant_id)
    homes = {
        user_id: paths[node_id]
        for user_id, node_id in session.execute(
            select(User.id, User.default_node_id).where(User.tenant_id == tenant_id)
        )
        if node_id in paths
    }
    enrolled: set[uuid.UUID] = set()
    devices: list[tuple[Path, bool, bool]] = []
    logins = session.scalars(
        select(Device)
        .join(User, User.id == Device.user_id)
        .where(User.tenant_id == tenant_id, Device.revoked_at.is_(None))
    )
    for device in (installed.current for installed in group_logins(logins)):
        stale = is_stale(device, settings, now)
        if not stale:
            enrolled.add(device.user_id)
        home = homes.get(device.user_id, (tenant_id,))
        devices.append((home, stale, config_state(device, current) == "behind"))
    return Fleet([(home, user_id in enrolled) for user_id, home in homes.items()], devices)


def team_counts(fleet: Fleet, scopes: Sequence[Path]) -> dict[str, TeamCounts]:
    """Per team (the last key of a home) within the scopes: developers, the enrolled ones, stale devices and
    devices behind on config. Pure."""
    teams: dict[str, TeamCounts] = {}
    for home, is_enrolled in fleet.people:
        if any(is_within(home, s) for s in scopes):
            row = teams.setdefault(home[-1], TeamCounts(home[-1]))
            row.developers += 1
            row.enrolled += int(is_enrolled)
    for home, stale, behind in fleet.devices:
        if any(is_within(home, s) for s in scopes):
            row = teams.setdefault(home[-1], TeamCounts(home[-1]))
            row.stale_devices += int(stale)
            row.behind_devices += int(behind)
    return teams


def _denials(
    store: TelemetryStore, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime
) -> dict[str, int]:
    totals: dict[str, int] = {}
    for row in kpis.policy_decisions(store, tenant, scopes, start, end):
        if row["decision"] == "deny":
            totals[row["team"]] = totals.get(row["team"], 0) + row["decisions"]
    return totals


def add_telemetry(
    teams: dict[str, TeamCounts],
    store: TelemetryStore | None,
    tenant: str,
    scopes: Sequence[Path],
    window: tuple[datetime, datetime],
    before: tuple[datetime, datetime] | None,
) -> bool:
    """Active developers and denials per team from the telemetry store; False when it is not there or did not
    answer (the mail then says so)."""
    if store is None:
        return False
    try:
        denials = _denials(store, tenant, scopes, *window)
        earlier = _denials(store, tenant, scopes, *before) if before else {}
        active: dict[str, int] = {}
        if before is not None:
            developers = {t.team: t.developers for t in teams.values()}
            for row in kpis.active_use(store, developers, tenant, scopes, *window):
                active[row["team"]] = max(active.get(row["team"], 0), row["active_developers"])
    except (StoreUnavailable, KeyError, TypeError, ValueError) as exc:
        log.warning(
            "notifications: the telemetry store failed for tenant %s (%s)", tenant, type(exc).__name__
        )
        return False
    for team in {*denials, *earlier, *active}:
        teams.setdefault(team, TeamCounts(team))
    for counts in teams.values():
        counts.denials = denials.get(counts.team, 0)
        if before is not None:
            counts.denials_before = earlier.get(counts.team, 0)
            counts.active = active.get(counts.team, 0)
    return True


def _rate(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "-"


def digest_body(settings: Settings, teams: Sequence[TeamCounts], week: str, telemetry: bool) -> str:
    """The digest's text: totals and one line per team, counts only. Pure."""
    developers = sum(t.developers for t in teams)
    enrolled = sum(t.enrolled for t in teams)
    stale = sum(t.stale_devices for t in teams)
    lines = [
        f"Your Tempa week {week}, for your part of the tree.",
        "",
        f"Enrolment: {enrolled} of {developers} developers ({_rate(enrolled, developers)}).",
        f"Stale devices: {stale}.",
    ]
    if telemetry:
        active = sum(t.active or 0 for t in teams)
        denials = sum(t.denials or 0 for t in teams)
        before = sum(t.denials_before or 0 for t in teams)
        lines += [
            f"Active use last week: {active} of {developers} developers ({_rate(active, developers)}).",
            f"Denials last week: {denials} (the week before: {before}).",
        ]
    else:
        lines.append("Active use and denials: the telemetry store is not available.")
    lines += ["", "Per team:"]
    for t in sorted(teams, key=lambda t: t.team):
        line = f"- {t.team}: {t.enrolled} of {t.developers} enrolled, {t.stale_devices} stale device(s)"
        if telemetry:
            line += f", {t.active or 0} active, {t.denials or 0} denials (before: {t.denials_before or 0})"
        lines.append(line)
    lines += ["", f"The dashboard: {_link(settings, '/insights')}"]
    return "\n".join(lines)


def alert_reasons(settings: Settings, teams: Sequence[TeamCounts]) -> list[str]:
    """The thresholds the counts pass, in words; empty when none. Pure."""
    stale = sum(t.stale_devices for t in teams)
    behind = sum(t.behind_devices for t in teams)
    denials = sum(t.denials or 0 for t in teams)
    reasons = []
    if stale >= settings.notification_alert_stale_devices:
        reasons.append(
            f"{stale} stale devices (the threshold is {settings.notification_alert_stale_devices})"
        )
    if behind >= settings.notification_alert_behind_devices:
        reasons.append(
            f"{behind} devices behind on config (threshold {settings.notification_alert_behind_devices})"
        )
    if denials >= settings.notification_alert_denials:
        reasons.append(
            f"{denials} denials in the last 24 hours (the threshold is {settings.notification_alert_denials})"
        )
    return reasons


def alert_body(settings: Settings, teams: Sequence[TeamCounts], reasons: Sequence[str]) -> str:
    lines = [
        "Your part of the tree in Tempa passed a threshold:",
        "",
        *(f"- {r}" for r in reasons),
        "",
        "Per team:",
    ]
    for t in sorted(teams, key=lambda t: t.team):
        if t.stale_devices or t.behind_devices or t.denials:
            lines.append(
                f"- {t.team}: {t.stale_devices} stale, {t.behind_devices} behind, {t.denials or 0} denials"
            )
    lines += ["", f"The devices: {_link(settings, '/devices')}"]
    return "\n".join(lines)


def last_week(now: datetime) -> tuple[tuple[datetime, datetime], tuple[datetime, datetime]]:
    """The last full ISO week before `now` (Amsterdam) and the week before it, as UTC ranges."""
    today = local(now).replace(hour=0, minute=0, second=0, microsecond=0)
    monday = today - timedelta(days=today.weekday())
    start = monday - timedelta(days=7)
    previous = start - timedelta(days=7)
    return (start.astimezone(UTC), monday.astimezone(UTC)), (previous.astimezone(UTC), start.astimezone(UTC))


def _delivered(session: Session, tenant_id: str, kind: Kind, period: str) -> set[uuid.UUID]:
    return set(
        session.scalars(
            select(NotificationDelivery.user_id).where(
                NotificationDelivery.tenant_id == tenant_id,
                NotificationDelivery.kind == kind.value,
                NotificationDelivery.period == period,
            )
        )
    )


def _schedule_lock(session: Session, tenant_id: str) -> bool:
    return bool(
        session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key, hashtext(:tenant))"),
            {"key": SCHEDULE_LOCK, "tenant": tenant_id},
        )
    )


def write_scheduled(
    session: Session, settings: Settings, tenant_id: str, now: datetime, store: TelemetryStore | None
) -> int:
    """The digests due now and the alerts of the day, for the tenant; one transaction under the tenant's
    advisory lock (another replica skips it). Returns the deliveries written."""
    if not _schedule_lock(session, tenant_id):
        session.rollback()
        return 0
    everyone = people_of(session, tenant_id)
    week = iso_week(now)
    day = local(now).date().isoformat()
    had_digest = _delivered(session, tenant_id, Kind.WEEKLY_DIGEST, week)
    had_alert = _delivered(session, tenant_id, Kind.FLEET_ALERT, day)
    digests = [
        p
        for p in everyone
        if p.user.id not in had_digest
        and wants(Kind.WEEKLY_DIGEST, p.principal, p.setting)
        and digest_due(p.setting, now, settings.notification_digest_hour)
    ]
    alerts = [
        p for p in everyone if p.user.id not in had_alert and wants(Kind.FLEET_ALERT, p.principal, p.setting)
    ]
    if not digests and not alerts:
        session.rollback()
        return 0
    ctx = Context(session, settings, tenant_id, everyone)
    fleet = fleet_of(session, settings, tenant_id, now)
    window, before = last_week(now)
    written = 0
    for p in digests:
        scopes = p.principal.scopes(Permission.KPI_READ)
        teams = team_counts(fleet, scopes)
        telemetry = add_telemetry(teams, store, tenant_id, scopes, window, before)
        body = digest_body(settings, list(teams.values()), week, telemetry)
        mail = Mail(p, week, f"Your Tempa week {week}", body)
        written += add_deliveries(ctx, Kind.WEEKLY_DIGEST, "digest", [mail])
    for p in alerts:
        scopes = p.principal.scopes(Permission.DEVICE_READ)
        teams = team_counts(fleet, scopes)
        add_telemetry(teams, store, tenant_id, scopes, (now - timedelta(days=1), now), None)
        reasons = alert_reasons(settings, list(teams.values()))
        if reasons:
            mail = Mail(
                p,
                day,
                "Tempa alert: your part of the tree passed a threshold",
                alert_body(settings, list(teams.values()), reasons),
            )
            written += add_deliveries(ctx, Kind.FLEET_ALERT, "alert", [mail])
    session.commit()
    return written


# --- sending ------------------------------------------------------------------------------------------------


def backoff(attempts: int) -> timedelta:
    factor: int = 4 ** max(attempts - 1, 0)
    return FIRST_BACKOFF * factor


def send_pending(
    session: Session, settings: Settings, tenant_id: str, transport: MailTransport, now: datetime
) -> int:
    """Send the tenant's pending deliveries, one per transaction: claimed `SKIP LOCKED`, sent, marked sent,
    committed. Returns how many went out. A branded tenant's mails (#676) end with its name and "Powered by
    Tempa · Devleaps", added as they go out, so they follow the branding of the moment."""
    sent = 0
    footer = branding.mail_footer(branding.load(session, tenant_id))
    for _ in range(SENDS_PER_RUN):
        row = session.execute(
            select(NotificationDelivery, User.email)
            .join(User, User.id == NotificationDelivery.user_id)
            .where(
                NotificationDelivery.tenant_id == tenant_id,
                NotificationDelivery.status == "pending",
                or_(
                    NotificationDelivery.next_attempt_at.is_(None),
                    NotificationDelivery.next_attempt_at <= now,
                ),
            )
            .order_by(NotificationDelivery.id)
            .limit(1)
            .with_for_update(of=NotificationDelivery, skip_locked=True)
        ).first()
        if row is None:
            session.rollback()
            break
        delivery, address = row
        try:
            mail = OutgoingMail(address, delivery.mail_subject, delivery.body + footer)
            transport.send(mail, settings.mail_from)
        except MailError as exc:
            delivery.attempts += 1
            delivery.last_error = str(exc)[:500]
            if delivery.attempts >= MAX_ATTEMPTS:
                delivery.status = "failed"
            else:
                delivery.next_attempt_at = now + backoff(delivery.attempts)
            log.warning("notification %s (%s) failed: %s", delivery.id, delivery.kind, exc)
        else:
            delivery.status, delivery.sent_at, delivery.last_error = "sent", now, None
            delivery.attempts += 1
            sent += 1
        session.commit()
    return sent


def purge(session: Session, tenant_id: str, now: datetime, days: int) -> None:
    """Sent and failed mails and handled events older than the retention."""
    cutoff = now - timedelta(days=days)
    session.execute(
        delete(NotificationDelivery).where(
            NotificationDelivery.tenant_id == tenant_id,
            NotificationDelivery.status != "pending",
            NotificationDelivery.created_at < cutoff,
        )
    )
    session.execute(
        delete(NotificationEvent).where(
            NotificationEvent.tenant_id == tenant_id,
            NotificationEvent.processed_at.is_not(None),
            NotificationEvent.processed_at < cutoff,
        )
    )
    session.commit()


# --- the job ------------------------------------------------------------------------------------------------


@dataclass
class Outcome:
    tenant_id: str
    deliveries: int = 0
    sent: int = 0
    error: str | None = None


def active_tenants(session: Session) -> list[str]:
    with system_context(session, "notifications: the tenants to notify for"):
        return list(session.scalars(select(Tenant.id).where(Tenant.status == "active").order_by(Tenant.id)))


def run_tenant(
    session: Session,
    settings: Settings,
    tenant_id: str,
    transport: MailTransport | None,
    now: datetime,
    *,
    scheduled: bool,
    store: TelemetryStore | None,
) -> Outcome:
    """Everything for one tenant, in a session bound to it."""
    outcome = Outcome(tenant_id)
    outcome.deliveries = handle_events(session, settings, tenant_id, now, transport is not None)
    if transport is not None and scheduled:
        outcome.deliveries += write_scheduled(session, settings, tenant_id, now, store)
    if transport is not None:
        outcome.sent = send_pending(session, settings, tenant_id, transport, now)
    purge(session, tenant_id, now, settings.notification_retention_days)
    return outcome


_last_schedule: dict[str, datetime] = {}


def run_once(
    settings: Settings,
    transport: MailTransport | None = None,
    now: datetime | None = None,
    *,
    telemetry: StoreFor = stores.from_settings,
    force_schedule: bool = False,
) -> list[Outcome]:
    """One run over every active tenant, each in a session of its own bound to it."""
    now = now or datetime.now(UTC)
    transport = transport if transport is not None else transport_for(settings)
    store = telemetry(settings)
    factory = sessionmaker(get_engine(settings), expire_on_commit=False)
    with factory() as session:
        tenants = active_tenants(session)
        session.commit()
    outcomes = []
    for tenant in tenants:
        last = _last_schedule.get(tenant)
        scheduled = force_schedule or last is None or now - last >= SCHEDULE_EVERY
        with factory() as session:
            bind_tenant(session, tenant)
            try:
                outcome = run_tenant(
                    session,
                    settings,
                    tenant,
                    transport,
                    now,
                    scheduled=scheduled,
                    store=store,
                )
            except SQLAlchemyError as exc:
                session.rollback()
                outcome = Outcome(tenant, error=f"database: {type(exc).__name__}")
        if scheduled and outcome.error is None:
            _last_schedule[tenant] = now
        if outcome.error:
            log.warning("notifications for tenant %s failed: %s", tenant, outcome.error)
        outcomes.append(outcome)
    return outcomes


async def notification_loop(settings: Settings, first_delay: float = 45.0) -> None:
    """Every `notification_seconds`, one run (`run_once`)."""
    await asyncio.sleep(first_delay)
    while True:
        try:
            await asyncio.to_thread(run_once, settings)
        except Exception:
            log.exception("the notification job failed")
        await asyncio.sleep(max(5.0, float(settings.notification_seconds)))
