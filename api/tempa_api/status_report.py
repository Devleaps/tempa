"""Opt-in status reporting to Devleaps (TEMPA-346, docs/operations.md "Status report").

Off unless both `TEMPA_STATUS_REPORT_URL` and `TEMPA_STATUS_REPORT_TOKEN` are set (an Operate contract gives
them). Then, at the start (after a random delay) and once a day, tempa-api POSTs a small JSON document about
the installation: its random id, version, edition, modules, the licence's state and dates (never the licence's
id or customer), the `/readyz` checks as booleans, the migration
state, the telemetry store's kind and how many developers had a device seen in the last 30 days, as a number.
Never content, names, e-mail addresses, tenants, repositories, config or telemetry: `build_report` is the
whole payload, and `tempa-admin status-report --dry-run` prints it.
"""

import asyncio
import logging
import random
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import Device, InstallationIdentity
from tempa_api.db.rls import system_context
from tempa_api.modules.loader import ActiveModules
from tempa_api.routes.health import readiness
from tempa_api.services.operator_console import migration_state

log = logging.getLogger("tempa_api.status_report")

FORMAT = "tempa.status-report/1"
DEVELOPER_WINDOW = timedelta(days=30)
INTERVAL = 24 * 3600.0
"""Once a day, give or take `JITTER`."""
JITTER = 3600.0
FIRST_DELAY = (60.0, 900.0)
"""Seconds after the start before the first report: random, so a fleet restarted at once spreads out."""
TIMEOUT = 10.0

FIELDS = (
    "format",
    "installation_id",
    "version",
    "edition",
    "modules",
    "licence",
    "health",
    "migrations",
    "telemetry_store",
    "developers_30d",
    "sent_at",
)
"""Every key of the report, in order: docs/operations.md lists the same, and a test holds them equal."""


def configured(settings: Settings) -> bool:
    token = settings.status_report_token.get_secret_value() if settings.status_report_token else ""
    return bool(settings.status_report_url and token)


def installation_id(session: Session) -> uuid.UUID:
    """The installation's random id, made once (migration 0066 makes it; made here when the row is gone)."""
    with system_context(session, "status report: the installation id"):
        found: uuid.UUID | None = session.scalar(select(InstallationIdentity.id))
        if found is not None:
            return found
        session.execute(
            insert(InstallationIdentity)
            .values(singleton=True, id=uuid.uuid4())
            .on_conflict_do_nothing(index_elements=["singleton"])
        )
        made: uuid.UUID | None = session.scalar(select(InstallationIdentity.id))
    session.commit()
    assert made is not None
    return made


def developers(session: Session, now: datetime) -> int:
    """People with a device seen in the last 30 days, over every tenant: a number, nothing about who."""
    with system_context(session, "status report: developer count"):
        count = session.scalar(
            select(func.count(func.distinct(Device.user_id))).where(
                Device.last_seen_at >= now - DEVELOPER_WINDOW
            )
        )
    return int(count or 0)


def build_report(
    session: Session, settings: Settings, active: ActiveModules, now: datetime | None = None
) -> dict[str, Any]:
    """The whole report, exactly as it is sent (`FIELDS`)."""
    at = now or datetime.now(UTC)
    edition = active.edition_json(settings.version)
    migrations = migration_state(session)
    report = {
        "format": FORMAT,
        "installation_id": str(installation_id(session)),
        "version": settings.version,
        "edition": edition["edition"],
        # Each module's id, version and licence state (`active`, `grace`, `read_only`, `inactive`).
        "modules": edition["modules"],
        # The licence file's state and dates (TEMPA-323), as discovery shows them: never its id or customer.
        "licence": edition["licence"],
        "health": {name: state == "ok" for name, state in readiness(session).items()},
        "migrations": {
            "current": migrations["current"],
            "expected": migrations["expected"],
            "up_to_date": migrations["up_to_date"],
        },
        "telemetry_store": settings.telemetry_store_kind,
        "developers_30d": developers(session, at),
        "sent_at": at.isoformat(),
    }
    assert tuple(report) == FIELDS
    return report


def send(settings: Settings, report: dict[str, Any], transport: httpx.BaseTransport | None = None) -> int:
    """POST the report with the installation's token; the answer's status code. Raises httpx.HTTPError when
    Devleaps cannot be reached."""
    assert settings.status_report_url and settings.status_report_token
    token = settings.status_report_token.get_secret_value()
    with httpx.Client(transport=transport, timeout=TIMEOUT, follow_redirects=False) as client:
        response = client.post(
            settings.status_report_url, json=report, headers={"Authorization": f"Bearer {token}"}
        )
    return response.status_code


def report_once(
    settings: Settings, active: ActiveModules, transport: httpx.BaseTransport | None = None
) -> int | None:
    """Build and send one report; None (nothing built, nothing sent) when status reporting is off."""
    if not configured(settings):
        return None
    factory = sessionmaker(get_engine(settings), expire_on_commit=False)
    with factory() as session:
        report = build_report(session, settings, active)
        session.commit()
    status = send(settings, report, transport)
    if status >= 400:
        log.warning("the status report was refused: HTTP %s", status)
    return status


async def report_loop(settings: Settings, active: ActiveModules) -> None:
    """At the start after a random delay, then once a day with jitter; returns at once when it is off."""
    if not configured(settings):
        return
    await asyncio.sleep(random.uniform(*FIRST_DELAY))  # noqa: S311 - spreading, not a secret
    while True:
        try:
            await asyncio.to_thread(report_once, settings, active)
        except Exception:
            # Never the URL's answer body or the token: only that it failed.
            log.warning("the status report could not be sent", exc_info=False)
        await asyncio.sleep(INTERVAL + random.uniform(-JITTER, JITTER))  # noqa: S311
