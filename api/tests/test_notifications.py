"""Notifications by e-mail (TEMPA-279): each event reaches exactly the people who can act on it within their
scope, a kind turned off stops, the digest respects the chosen day, a retried job sends nothing twice (real
Postgres), and digests and alerts name no developer."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from tempa_api.auth.principal import Binding, Principal
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import (
    AuditLog,
    ConfigVersion,
    Device,
    NotificationDelivery,
    NotificationEvent,
    NotificationSetting,
    User,
)
from tempa_api.db.rls import bind_tenant
from tempa_api.mail import MailError, OutgoingMail
from tempa_api.services import notification_jobs, notifications
from tempa_api.services.notification_jobs import Fleet, TeamCounts
from tempa_api.services.notifications import TIMEZONE, Kind
from tests.auth_helpers import auth, entra_token
from tests.test_domains import DOMAIN
from tests.test_domains import fake_dns as fake_dns  # noqa: F401 (fixture)
from tests.test_domains import people as people  # noqa: F401 (fixture)
from tests.test_domains import requested as requested  # noqa: F401 (fixture)
from tests.test_drafts import NEW_TEAM, TEAM, TEAM_YAML, managed, new_draft, put
from tests.test_exception_requests import FakeClickHouse
from tests.test_exception_requests import ch as ch  # noqa: F401 (fixture)
from tests.test_exception_requests import requested as exception_requested
from tests.test_exception_requests import world as world  # noqa: F401 (fixture)
from tests.test_mcp_server import call

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
OWNER2 = entra_token("owner2@example.com", ["grp-platform-owners"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
AUDITOR = entra_token("audit@example.com", ["grp-auditors"])
DEV = entra_token("dev@example.com", ["grp-platform"])
DATA_DEV = entra_token("data@example.com", ["grp-data"])
EVERYONE = {
    "owner@example.com": OWNER,
    "owner2@example.com": OWNER2,
    "nl@example.com": NL_ADMIN,
    "lead@example.com": LEAD,
    "audit@example.com": AUDITOR,
    "dev@example.com": DEV,
    "data@example.com": DATA_DEV,
}
DATA_YAML = (
    "kind: team\nid: team-data\nname: Data team\n"
    "groups:\n  - { id: grp-data, role: developer, default: true }\n"
)
DATA = "nodes/opco-nl/team-data/node.yaml"


class Recorder:
    """A mail transport that keeps what it is given."""

    name = "recorder"

    def __init__(self) -> None:
        self.sent: list[OutgoingMail] = []

    def send(self, mail: OutgoingMail, sender: str) -> None:
        self.sent.append(mail)

    def to(self) -> list[str]:
        return sorted(m.to for m in self.sent)


def no_telemetry(settings: Settings) -> None:
    return None


def run(settings: Settings, transport: Recorder | None, now: datetime | None = None) -> None:
    """The whole job at `now`, the digest and the alerts included."""
    notification_jobs.run_once(
        settings, transport, now or datetime.now(UTC), telemetry=no_telemetry, force_schedule=True
    )


def run_events(settings: Settings, transport: Recorder | None, now: datetime | None = None) -> None:
    """The job's event and send steps at `now`, without the digest and the alerts. Whether a digest is due
    depends on the weekday and the hour (Mondays from 08:00 in Amsterdam by default), and the event tests run
    on the real clock, so they leave that step to the digest tests."""
    with Session(get_engine(settings), expire_on_commit=False) as session:
        bind_tenant(session, "devleaps")
        notification_jobs.run_tenant(
            session,
            settings,
            "devleaps",
            transport,
            now or datetime.now(UTC),
            scheduled=False,
            store=None,
        )


@pytest.fixture
def everyone(client: TestClient, published: ConfigVersion) -> dict[str, uuid.UUID]:
    """Everyone of the fixture signed in once (a user with their roles in the tenant)."""
    ids = {}
    for email, token in EVERYONE.items():
        response = client.get("/v1/me", headers=auth(token))
        assert response.status_code == 200, response.text
        ids[email] = uuid.UUID(response.json()["user_id"])
    return ids


def setting(client: TestClient, token: str, **body: Any) -> Any:
    return client.put("/v1/me/notifications", json=body, headers=auth(token))


def require_approval(client: TestClient) -> None:
    managed(client)
    response = client.patch(
        "/v1/tenant/settings", json={"publish_approvals": {"required": 1}}, headers=auth(OWNER)
    )
    assert response.status_code == 200, response.text


def later(minutes: int = 11) -> datetime:
    return datetime.now(UTC) + timedelta(minutes=minutes)


def on_weekday(weekday: int, hour: int = 9) -> datetime:
    """The coming Amsterdam day with this weekday (0 Monday), at `hour`, in UTC."""
    today = datetime.now(TIMEZONE).replace(hour=hour, minute=0, second=0, microsecond=0)
    return (today + timedelta(days=(weekday - today.weekday()) % 7 or 7)).astimezone(UTC)


# --- who gets what (pure) ----------------------------------------------------------------------------------


def principal(*bindings: tuple[tuple[str, ...], str]) -> Principal:
    return Principal(
        user_id=uuid.uuid4(),
        tenant_id="t",
        email="x@example.com",
        bindings=tuple(Binding(path, role) for path, role in bindings),
    )


def test_defaults_follow_the_roles() -> None:
    lead = principal((("t", "team"), "team_lead"))
    auditor = principal((("t",), "auditor"))
    developer = principal((("t", "team"), "developer"))
    assert notifications.wants(Kind.APPROVAL_REQUESTED, lead, None)
    assert notifications.wants(Kind.WEEKLY_DIGEST, lead, None)
    assert notifications.available(Kind.WEEKLY_DIGEST, auditor) and not notifications.wants(
        Kind.WEEKLY_DIGEST, auditor, None
    )
    assert not notifications.wants(Kind.JOIN_REQUEST, lead, None)  # no member.write
    assert not notifications.available(Kind.FLEET_ALERT, developer)
    assert notifications.wants(Kind.DRAFT_DECIDED, developer, None)
    off = NotificationSetting(kinds={"approval_requested": False, "weekly_digest": True})
    assert not notifications.wants(Kind.APPROVAL_REQUESTED, lead, off)
    assert notifications.wants(Kind.WEEKLY_DIGEST, auditor, off)
    # Turning on a kind the roles do not get changes nothing.
    assert not notifications.wants(
        Kind.FLEET_ALERT, developer, NotificationSetting(kinds={"fleet_alert": True})
    )


def test_fleet_alerts_are_off_until_a_person_turns_them_on() -> None:
    owner = principal((("t",), "platform_owner"))
    assert notifications.available(Kind.FLEET_ALERT, owner)
    assert not notifications.default_on(Kind.FLEET_ALERT, owner)
    assert not notifications.wants(Kind.FLEET_ALERT, owner, None)
    assert notifications.wants(Kind.FLEET_ALERT, owner, NotificationSetting(kinds={"fleet_alert": True}))


def test_the_digest_day_is_an_amsterdam_day() -> None:
    # Sunday 23:30 UTC is Monday 00:30 (winter) or 01:30 (summer) in Amsterdam.
    sunday_night = datetime(2026, 11, 8, 23, 30, tzinfo=UTC)
    assert notifications.digest_due(None, sunday_night, 0)
    assert not notifications.digest_due(None, sunday_night, 8)
    assert notifications.digest_due(
        NotificationSetting(digest_day=6), datetime(2026, 11, 8, 9, tzinfo=UTC), 8
    )
    assert notifications.iso_week(sunday_night) == "2026-W46"


def test_counts_per_team_stay_within_the_scope() -> None:
    platform = ("t", "nl", "platform")
    data = ("t", "nl", "data")
    fleet = Fleet(
        people=[(platform, True), (platform, False), (data, True)],
        devices=[(platform, False, True), (platform, True, False), (data, True, False)],
    )
    counts = notification_jobs.team_counts(fleet, [platform])
    assert list(counts) == ["platform"]
    row = counts["platform"]
    assert (row.developers, row.enrolled, row.stale_devices, row.behind_devices) == (2, 1, 1, 1)
    assert set(notification_jobs.team_counts(fleet, [("t", "nl")])) == {"platform", "data"}


def test_alert_thresholds(settings: Settings) -> None:
    settings.notification_alert_stale_devices = 3
    settings.notification_alert_denials = 10
    quiet = [TeamCounts("a", stale_devices=1), TeamCounts("b", stale_devices=1, denials=4)]
    assert notification_jobs.alert_reasons(settings, quiet) == []
    loud = [TeamCounts("a", stale_devices=2), TeamCounts("b", stale_devices=1, denials=10)]
    reasons = notification_jobs.alert_reasons(settings, loud)
    assert len(reasons) == 2 and reasons[0].startswith("3 stale devices")


# --- the settings under Me ----------------------------------------------------------------------------------


def test_a_developer_sees_what_they_can_get(client: TestClient, everyone: dict[str, uuid.UUID]) -> None:
    response = client.get("/v1/me/notifications", headers=auth(DEV))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mail_configured"] is False  # TEMPA_MAIL_TRANSPORT=none in tests
    assert body["digest_day"] == "monday" and body["timezone"] == "Europe/Amsterdam"
    kinds = {k["kind"]: k for k in body["kinds"]}
    assert (
        kinds["approval_requested"]["available"] is False and kinds["approval_requested"]["enabled"] is False
    )
    assert kinds["draft_decided"]["available"] is True and kinds["draft_decided"]["enabled"] is True
    assert kinds["exception_requested"]["available"] is False
    assert kinds["exception_decided"]["enabled"] is True  # about their own requests
    refused = setting(client, DEV, kinds={"approval_requested": True})
    assert refused.status_code == 400 and "your roles" in refused.json()["detail"]
    assert setting(client, DEV, kinds={"nonsense": True}).status_code == 422


def test_changing_settings_is_audited_and_null_returns_to_the_default(
    client: TestClient, everyone: dict[str, uuid.UUID], db: Session
) -> None:
    response = setting(client, LEAD, kinds={"weekly_digest": False}, digest_day="friday")
    assert response.status_code == 200, response.text
    kinds = {k["kind"]: k for k in response.json()["kinds"]}
    assert kinds["weekly_digest"]["enabled"] is False and kinds["weekly_digest"]["default"] is True
    assert response.json()["digest_day"] == "friday"
    back = setting(client, LEAD, kinds={"weekly_digest": None}, digest_day=None).json()
    assert {k["kind"]: k["chosen"] for k in back["kinds"]}["weekly_digest"] is None
    assert back["digest_day"] == "monday" and back["digest_day_default"] is True
    entries = db.scalars(select(AuditLog).where(AuditLog.action == "notification.settings_change")).all()
    assert [e.details for e in entries] == [
        {"weekly_digest": False, "digest_day": "friday"},
        {"weekly_digest": None, "digest_day": None},
    ]
    assert all(e.actor == "lead@example.com" for e in entries)
    # Saving the same again changes and audits nothing.
    setting(client, LEAD, kinds={"weekly_digest": None})
    assert (
        db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "notification.settings_change")
        )
        == 2
    )


def test_the_mcp_tools_read_and_change_your_own_settings(
    client: TestClient, everyone: dict[str, uuid.UUID]
) -> None:
    ok, body = call(client, LEAD, "set_my_notifications", kinds={"fleet_alert": False}, digest_day="sunday")
    assert ok, body
    ok, body = call(client, LEAD, "get_my_notifications")
    assert ok, body
    data = cast(dict[str, Any], body)
    assert data["digest_day"] == "sunday"
    assert {k["kind"]: k["enabled"] for k in data["kinds"]}["fleet_alert"] is False
    # Another person's settings are untouched.
    other = client.get("/v1/me/notifications", headers=auth(NL_ADMIN)).json()
    assert other["digest_day"] == "monday"


# --- approvals ----------------------------------------------------------------------------------------------


def test_a_draft_awaiting_approval_reaches_the_approvers_on_its_level_only(
    client: TestClient, everyone: dict[str, uuid.UUID], settings: Settings
) -> None:
    require_approval(client)
    team = new_draft(client, "Team platform")
    put(client, team["id"], TEAM, TEAM_YAML)
    data = new_draft(client, "Team data")
    put(client, data["id"], DATA, DATA_YAML)
    sent = Recorder()
    run_events(settings, sent)
    assert sent.sent == []  # still within the quiet period
    run_events(settings, sent, later())
    by_subject: dict[str, list[str]] = {}
    for mail in sent.sent:
        by_subject.setdefault(mail.subject, []).append(mail.to)
    # Platform owners approve anything, node admins their opco, team leads their team; never the author, an
    # auditor or a developer.
    assert sorted(by_subject["A config draft awaits your approval: Team platform"]) == [
        "lead@example.com",
        "nl@example.com",
        "owner2@example.com",
    ]
    assert sorted(by_subject["A config draft awaits your approval: Team data"]) == [
        "nl@example.com",
        "owner2@example.com",
    ]
    mail = next(m for m in sent.sent if m.to == "lead@example.com")
    assert f"{settings.web_url}/config/drafts/{team['id']}" in mail.body
    assert f"{settings.web_url}/me/notifications" in mail.body


def test_turning_a_kind_off_stops_it(
    client: TestClient, everyone: dict[str, uuid.UUID], settings: Settings
) -> None:
    assert setting(client, LEAD, kinds={"approval_requested": False}).status_code == 200
    require_approval(client)
    draft = new_draft(client, "Team platform")
    put(client, draft["id"], TEAM, TEAM_YAML)
    sent = Recorder()
    run_events(settings, sent, later())
    assert sent.to() == ["nl@example.com", "owner2@example.com"]


def test_a_change_starts_the_quiet_period_over_and_asks_again_for_the_new_revision(
    client: TestClient, everyone: dict[str, uuid.UUID], settings: Settings
) -> None:
    require_approval(client)
    draft = new_draft(client, "Team platform")
    put(client, draft["id"], TEAM, TEAM_YAML)
    sent = Recorder()
    run_events(settings, sent, later())
    assert len(sent.sent) == 3
    put(client, draft["id"], TEAM, TEAM_YAML.replace("Platform", "Platform team"))
    run_events(settings, sent, later())
    assert len(sent.sent) == 6  # the approvals went stale: the approvers are asked for the new revision
    run_events(settings, sent, later(30))
    assert len(sent.sent) == 6


def test_the_authors_hear_about_an_approval_a_publish_and_a_discard(
    client: TestClient, everyone: dict[str, uuid.UUID], settings: Settings
) -> None:
    require_approval(client)
    draft = new_draft(client, "Team platform")
    put(client, draft["id"], TEAM, TEAM_YAML)
    approved = client.post(f"/v1/config/drafts/{draft['id']}/approve", json={}, headers=auth(LEAD))
    assert approved.status_code == 200, approved.text
    published = client.post(f"/v1/config/drafts/{draft['id']}/publish", json={}, headers=auth(OWNER))
    assert published.status_code == 200, published.text
    sent = Recorder()
    run_events(settings, sent)
    decided = [m for m in sent.sent if m.subject.startswith("Your config draft")]
    # The owner hears the lead's approval; nobody hears their own publish.
    assert [(m.to, m.subject) for m in decided] == [
        ("owner@example.com", "Your config draft was approved: Team platform")
    ]
    assert "lead@example.com approved" in decided[0].body and "1 of the 1 approvals" in decided[0].body

    shared = new_draft(client, "Shared")
    put(client, shared["id"], NEW_TEAM, "kind: team\nid: team-web\nname: Web\n")
    change = client.put(
        f"/v1/config/drafts/{shared['id']}/file",
        json={"path": "standards/extra.md", "content": "# Extra\n"},
        headers=auth(OWNER2),
    )
    assert change.status_code == 200, change.text
    discarded = client.post(f"/v1/config/drafts/{shared['id']}/discard", json={}, headers=auth(OWNER))
    assert discarded.status_code == 200, discarded.text
    sent = Recorder()
    run_events(settings, sent)
    assert [(m.to, m.subject) for m in sent.sent if m.subject.startswith("Your config draft")] == [
        ("owner2@example.com", "Your config draft was discarded: Shared")
    ]


# --- join requests ------------------------------------------------------------------------------------------


def test_a_join_request_reaches_who_manages_people_on_its_node(
    client: TestClient, requested: list[str], settings: Settings
) -> None:
    sent = Recorder()
    run_events(settings, sent)
    # Two requests to team-data: platform owners and the opco-nl admin, not the team lead of team-platform.
    assert sent.to() == ["nl@example.com", "nl@example.com", "owner@example.com", "owner@example.com"]
    assert all(m.subject == "A join request for team-data waits" for m in sent.sent)
    assert all(DOMAIN in m.body and "ann@" not in m.body and "bob@" not in m.body for m in sent.sent)


def test_a_decided_join_request_is_not_mailed(
    client: TestClient, requested: list[str], settings: Settings
) -> None:
    for request in requested:
        response = client.post(f"/v1/join-requests/{request}/deny", json={}, headers=auth(OWNER))
        assert response.status_code == 200, response.text
    sent = Recorder()
    run_events(settings, sent)
    assert sent.sent == []


# --- exception requests -------------------------------------------------------------------------------------


def test_an_exception_request_reaches_its_approvers_and_the_decision_its_requester(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str], settings: Settings
) -> None:
    request = exception_requested(client, ch, world)
    sent = Recorder()
    run_events(settings, sent)
    # The requester is on team-platform: its lead, the opco-nl admin and the platform owner; not the opco-sr
    # admin, not the requester, not another developer.
    assert sent.to() == ["lead@example.com", "nl@example.com", "owner@example.com"]
    assert all(m.subject == "An exception request for team-platform awaits you" for m in sent.sent)
    assert all("release hotfix" not in m.body and "dev@" not in m.body for m in sent.sent)
    # The exception requests moved under Guardrails (gap audit 5.4); /exceptions redirects for older mails.
    assert all(f"{settings.web_url}/guardrails/exceptions" in m.body for m in sent.sent)
    declined = client.post(
        f"/v1/exception-requests/{request['id']}/decline", json={"reason": "use uv"}, headers=auth(LEAD)
    )
    assert declined.status_code == 200, declined.text
    sent = Recorder()
    run_events(settings, sent)
    assert [(m.to, m.subject) for m in sent.sent] == [
        ("dev@example.com", "Your exception request was declined")
    ]


def test_a_withdrawn_exception_request_mails_nobody(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str], settings: Settings
) -> None:
    request = exception_requested(client, ch, world)
    withdrawn = client.post(f"/v1/exception-requests/{request['id']}/withdraw", headers=auth(DEV))
    assert withdrawn.status_code == 200, withdrawn.text
    sent = Recorder()
    run_events(settings, sent)
    assert sent.sent == []


# --- idempotency (real Postgres) ----------------------------------------------------------------------------


def test_a_retried_job_sends_nothing_twice(
    client: TestClient, everyone: dict[str, uuid.UUID], settings: Settings, db: Session, app_engine: Engine
) -> None:
    require_approval(client)
    draft = new_draft(client, "Team platform")
    put(client, draft["id"], TEAM, TEAM_YAML)
    sent = Recorder()
    run_events(settings, sent, later())
    assert len(sent.sent) == 3
    # The job runs again, and the same event is handled again (a crash before it was marked handled).
    run_events(settings, sent, later())
    db.execute(update(NotificationEvent).values(processed_at=None))
    db.commit()
    run_events(settings, sent, later())
    assert len(sent.sent) == 3
    assert db.scalar(select(func.count()).select_from(NotificationDelivery)) == 3
    assert set(db.scalars(select(NotificationDelivery.status))) == {"sent"}


def test_a_delivery_another_replica_holds_is_left_to_it(
    client: TestClient, everyone: dict[str, uuid.UUID], settings: Settings, db: Session, app_engine: Engine
) -> None:
    require_approval(client)
    draft = new_draft(client, "Team platform")
    put(client, draft["id"], TEAM, TEAM_YAML)
    run_events(settings, None, later())  # no transport: the event is handled, nothing is written or sent
    assert db.scalar(select(func.count()).select_from(NotificationDelivery)) == 0
    db.execute(update(NotificationEvent).values(processed_at=None))
    db.commit()
    first = Recorder()
    with Session(app_engine) as other:
        bind_tenant(other, "devleaps")
        # Write the deliveries without sending, then hold one as another replica would while sending it.
        notification_jobs.handle_events(other, settings, "devleaps", later(), True)
        held = other.scalars(
            select(NotificationDelivery).order_by(NotificationDelivery.id).limit(1).with_for_update()
        ).one()
        run_events(settings, first, later())
        holder = db.get(User, held.user_id)
        assert holder is not None and holder.email not in first.to()
        assert len(first.sent) == 2
        other.rollback()
    second = Recorder()
    run_events(settings, second, later())
    assert len(second.sent) == 1 and len(first.sent) + len(second.sent) == 3


def test_a_failed_send_is_retried_with_a_backoff(
    client: TestClient, everyone: dict[str, uuid.UUID], settings: Settings, db: Session
) -> None:
    class Failing(Recorder):
        def send(self, mail: OutgoingMail, sender: str) -> None:
            raise MailError("SMTP relay.example:587 refused (SMTPRecipientsRefused 550)")

    require_approval(client)
    draft = new_draft(client, "Team platform")
    put(client, draft["id"], TEAM, TEAM_YAML)
    now = later()
    run_events(settings, Failing(), now)
    rows = db.scalars(select(NotificationDelivery)).all()
    assert {(r.status, r.attempts) for r in rows} == {("pending", 1)}
    assert all(r.last_error and "550" in r.last_error for r in rows)
    sent = Recorder()
    run_events(settings, sent, now + timedelta(seconds=30))
    assert sent.sent == []  # not before the backoff
    run_events(settings, sent, now + timedelta(minutes=2))
    assert len(sent.sent) == 3


# --- digest and alerts --------------------------------------------------------------------------------------


def devices(db: Session, email: str, count: int, *, stale: bool, at: datetime) -> None:
    """Devices of the person, last seen 30 days (stale) or 5 minutes before `at`."""
    user = db.scalar(select(User).where(User.email == email))
    assert user is not None
    seen = at - (timedelta(days=30) if stale else timedelta(minutes=5))
    for i in range(count):
        db.add(Device(user_id=user.id, name=f"{email}-{i}", last_seen_at=seen, profile_version="fixture1"))
    db.commit()


def in_two_weeks(weekday: int, hour: int, minute: int = 0) -> datetime:
    """That Amsterdam weekday (0 Monday) and time in the ISO week after next, in UTC: always more than a week
    after the events a test queues now, so they are past their quiet period."""
    today = datetime.now(TIMEZONE).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (today + timedelta(days=14 + weekday - today.weekday())).astimezone(UTC)


@pytest.mark.parametrize(
    ("weekday", "hour", "minute", "digest"),
    [
        (6, 23, 59, False),  # Sunday night
        (0, 7, 59, False),  # Monday, before the digest hour
        (0, 8, 0, True),  # Monday, the digest hour
        (0, 9, 30, True),  # Monday morning, when main's CI went red on 2026-11-16
        (0, 23, 59, True),  # Monday night
        (1, 0, 0, False),  # Tuesday
        (2, 12, 0, False),  # Wednesday
    ],
)
def test_the_job_mails_the_approvers_any_time_and_the_digest_only_when_it_is_due(
    client: TestClient,
    everyone: dict[str, uuid.UUID],
    settings: Settings,
    weekday: int,
    hour: int,
    minute: int,
    digest: bool,
) -> None:
    require_approval(client)
    draft = new_draft(client, "Team platform")
    put(client, draft["id"], TEAM, TEAM_YAML)
    now = in_two_weeks(weekday, hour, minute)
    sent = Recorder()
    run(settings, sent, now)
    run(settings, sent, now + timedelta(seconds=30))  # a second run in the same minute sends nothing twice
    approvals = [m.to for m in sent.sent if m.subject.startswith("A config draft awaits your approval")]
    digests = [m.to for m in sent.sent if m.subject.startswith("Your Tempa week")]
    assert sorted(approvals) == ["lead@example.com", "nl@example.com", "owner2@example.com"]
    # Monday is the default digest day, from 08:00 Amsterdam; once a week; auditors only when they turn it on.
    expected = ["lead@example.com", "nl@example.com", "owner2@example.com", "owner@example.com"]
    assert sorted(digests) == (expected if digest else [])
    assert len(sent.sent) == len(approvals) + len(digests)


def test_the_digest_goes_out_on_the_chosen_day_with_counts_only(
    client: TestClient, everyone: dict[str, uuid.UUID], settings: Settings, db: Session
) -> None:
    monday = on_weekday(0)
    devices(db, "dev@example.com", 1, stale=False, at=monday)
    devices(db, "data@example.com", 2, stale=True, at=monday)
    assert setting(client, LEAD, digest_day="tuesday").status_code == 200
    sent = Recorder()
    run(settings, sent, on_weekday(0, hour=7))
    assert [m for m in sent.sent if m.subject.startswith("Your Tempa week")] == []  # before the digest hour
    run(settings, sent, monday)
    digests = [m for m in sent.sent if m.subject.startswith("Your Tempa week")]
    # Platform owners and node admins on Monday; the lead chose Tuesday; auditors only when they turn it on.
    assert sorted(m.to for m in digests) == ["nl@example.com", "owner2@example.com", "owner@example.com"]
    nl = next(m for m in digests if m.to == "nl@example.com")
    assert "Enrolment: 1 of 2 developers (50%)" in nl.body
    assert "- team-data: 0 of 1 enrolled, 2 stale device(s)" in nl.body
    assert "- team-platform: 1 of 1 enrolled, 0 stale device(s)" in nl.body
    assert "the telemetry store is not available" in nl.body
    # The dashboard moved to /insights (gap audit 5.4); /dashboard redirects for older mails.
    assert f"The dashboard: {settings.web_url}/insights\n" in f"{nl.body}\n"
    for mail in digests:
        for email in EVERYONE:
            assert email not in mail.body and email.split("@")[0] + "@" not in mail.body
    run(settings, sent, on_weekday(0, hour=10))
    assert len([m for m in sent.sent if m.subject.startswith("Your Tempa week")]) == 3  # once per week
    tuesday = Recorder()
    run(settings, tuesday, on_weekday(1))
    lead = [m for m in tuesday.sent if m.subject.startswith("Your Tempa week")]
    assert [m.to for m in lead] == ["lead@example.com"]
    assert "team-data" not in lead[0].body  # the lead's part of the tree is team-platform


def test_an_alert_reaches_who_watches_devices_where_the_threshold_is_passed(
    client: TestClient, everyone: dict[str, uuid.UUID], settings: Settings, db: Session
) -> None:
    settings.notification_alert_stale_devices = 2
    now = on_weekday(2)
    devices(db, "data@example.com", 2, stale=True, at=now)
    quiet = Recorder()
    run(settings, quiet, now)
    assert not [m for m in quiet.sent if m.subject.startswith("Tempa alert")]  # off until turned on
    for token in (OWNER, OWNER2, NL_ADMIN, LEAD):
        assert setting(client, token, kinds={"fleet_alert": True}).status_code == 200
    sent = Recorder()
    run(settings, sent, now)
    alerts = [m for m in sent.sent if m.subject.startswith("Tempa alert")]
    # Stale devices in team-data: owners and the opco-nl admin; not the platform lead (not their part).
    assert sorted(m.to for m in alerts) == ["nl@example.com", "owner2@example.com", "owner@example.com"]
    assert "2 stale devices" in alerts[0].body and "- team-data: 2 stale" in alerts[0].body
    assert all("data@" not in m.body for m in alerts)
    # The fleet moved to /devices (gap audit 5.4); /fleet redirects for older mails.
    assert f"{settings.web_url}/devices" in alerts[0].body and "/fleet" not in alerts[0].body
    run(settings, sent, now + timedelta(hours=2))
    assert len([m for m in sent.sent if m.subject.startswith("Tempa alert")]) == 3  # once a day
    assert setting(client, NL_ADMIN, kinds={"fleet_alert": False}).status_code == 200
    next_day = Recorder()
    run(settings, next_day, now + timedelta(days=1))
    assert sorted(m.to for m in next_day.sent if m.subject.startswith("Tempa alert")) == [
        "owner2@example.com",
        "owner@example.com",
    ]


def test_without_a_mail_transport_nothing_is_written_or_sent(
    client: TestClient, everyone: dict[str, uuid.UUID], settings: Settings, db: Session
) -> None:
    settings.notification_alert_stale_devices = 1
    devices(db, "data@example.com", 1, stale=True, at=datetime.now(UTC))
    require_approval(client)
    draft = new_draft(client, "Team platform")
    put(client, draft["id"], TEAM, TEAM_YAML)
    run(settings, None, on_weekday(0) + timedelta(days=7))
    assert db.scalar(select(func.count()).select_from(NotificationDelivery)) == 0
    assert (
        db.scalar(
            select(func.count())
            .select_from(NotificationEvent)
            .where(NotificationEvent.processed_at.is_(None))
        )
        == 0
    )
