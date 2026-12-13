"""Usage metering per tenant (TEMPA-072): active developers, telemetry events and decide calls per day.

What it counts, per tenant and day (UTC), into `usage_daily` (one row per metric):

- `telemetry_events`: telemetry records the store holds for the tenant that day (log records, spans and
  metric data points, as the ingest quota counts them, TEMPA-054).
- `decide_calls`: `POST /v1/decide` calls answered with a decision. The route counts them in `decide_tally`
  per person (`record_decide`), the only record of those calls.
- `active_developers`: distinct people with a decide call or a telemetry record that day.
- `active_developers_month`: distinct people with either from the 1st of that day's month up to that day.
  Billing is monthly and distinct people do not add up over days, so this is what a bill reads: the last day
  of the month holds the month's active developers.

People are matched by the telemetry pseudonym (`tempa.user`: the tenant-salted HMAC of the user id), so a
person with telemetry and decide calls counts once. Nothing here stores or returns a name, an e-mail address
or a user id; `usage_daily` holds counts only.

**Idempotent.** The job recomputes a day from its sources and upserts each metric's value, replacing what was
there: running a day again (or twice at once, from two replicas) never counts it twice. The periodic loop
meters yesterday and today; an operator can meter any range again (`POST /v1/operator/usage/run`).

**Plan-agnostic.** No tier, price or limit here (TEMPA-070 and TEMPA-073 decide those); docs/metering.md says
how a billing story reads the numbers.
"""

import asyncio
import hashlib
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from tempa_api.auth.principal import Principal
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import USAGE_METRICS, DecideTally, Tenant, UsageDaily
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.services.tenant_status import DELETING
from tempa_api.telemetry.pseudonym import PSEUDONYM_HEX_LENGTH, pseudonymise, tenant_salt
from tempa_api.telemetry_store import StoreUnavailable, TelemetryStore, stores

log = logging.getLogger(__name__)

MAX_DAYS = 400
"""The longest range one request reads or meters."""
TALLY_RETENTION_DAYS = 400
"""Decide calls per person are kept this long (13 months and a bit), then deleted by the job."""


class UsageError(Exception):
    """A refused usage request; `status` is the HTTP status."""

    status = 400


def today() -> date:
    return datetime.now(UTC).date()


def check_range(first: date | None, last: date | None, now: date | None = None) -> tuple[date, date]:
    """The range a request means: `last` defaults to today, `first` to the 1st of `last`'s month."""
    last = last or now or today()
    first = first or last.replace(day=1)
    if first > last:
        raise UsageError("from must not be after to")
    if (last - first).days + 1 > MAX_DAYS:
        raise UsageError(f"at most {MAX_DAYS} days at a time")
    return first, last


def days(first: date, last: date) -> Iterable[date]:
    day = first
    while day <= last:
        yield day
        day += timedelta(days=1)


# --- decide calls -----------------------------------------------------------------------------------------


def usage_pseudonym(settings: Settings, tenant_id: str, user_id: str) -> str:
    """The person as telemetry knows them (`tempa.user`), so a person with both counts once. Without the
    telemetry secret there is no telemetry to match: a hash of the user id within the tenant, never the id."""
    if settings.telemetry_pseudonym_secret is not None:
        salt = tenant_salt(settings.telemetry_pseudonym_secret.get_secret_value(), tenant_id)
        return pseudonymise(salt, user_id)
    digest = hashlib.sha256(f"tempa-usage:{tenant_id}:{user_id}".encode()).hexdigest()
    return digest[:PSEUDONYM_HEX_LENGTH]


def record_decide(session: Session, settings: Settings, principal: Principal, at: datetime) -> None:
    """Count one decide call of `principal` (in the session bound to its tenant). Never fails the call: a
    database error is logged (without the person) and the decision is answered anyway."""
    user_hash = usage_pseudonym(settings, principal.tenant_id, str(principal.user_id))
    try:
        statement = insert(DecideTally).values(
            tenant_id=principal.tenant_id, day=at.astimezone(UTC).date(), user_hash=user_hash, calls=1
        )
        session.execute(
            statement.on_conflict_do_update(
                index_elements=["tenant_id", "day", "user_hash"], set_={"calls": DecideTally.calls + 1}
            )
        )
        session.commit()
    except SQLAlchemyError:
        session.rollback()
        log.warning("could not count a decide call of tenant %s", principal.tenant_id, exc_info=True)


# --- what a day held ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DayActivity:
    """One tenant's day as the sources tell it: telemetry records, decide calls and the people behind them."""

    events: int = 0
    calls: int = 0
    people: frozenset[str] = field(default_factory=frozenset)


EMPTY_DAY = DayActivity()


def merge(
    telemetry: Mapping[date, DayActivity], decide: Mapping[date, DayActivity]
) -> dict[date, DayActivity]:
    """Telemetry and decide calls per day, people counted once."""
    merged: dict[date, DayActivity] = {}
    for day in set(telemetry) | set(decide):
        t, d = telemetry.get(day, EMPTY_DAY), decide.get(day, EMPTY_DAY)
        merged[day] = DayActivity(t.events + d.events, t.calls + d.calls, t.people | d.people)
    return merged


def daily_usage(activity: Mapping[date, DayActivity], first: date, last: date) -> dict[date, dict[str, int]]:
    """The metrics of every day from `first` to `last`. `activity` must cover `first`'s month from its 1st:
    `active_developers_month` counts the distinct people since then. Pure."""
    result: dict[date, dict[str, int]] = {}
    month: tuple[int, int] | None = None
    month_people: set[str] = set()
    for day in days(first.replace(day=1), last):
        if (day.year, day.month) != month:
            month, month_people = (day.year, day.month), set()
        a = activity.get(day, EMPTY_DAY)
        month_people |= a.people
        if day >= first:
            result[day] = {
                "active_developers": len(a.people),
                "active_developers_month": len(month_people),
                "telemetry_events": a.events,
                "decide_calls": a.calls,
            }
    return result


def telemetry_by_day(store: TelemetryStore, tenant: str, first: date, last: date) -> dict[date, DayActivity]:
    """Records and people per day of one tenant. Pseudonyms only leave the store to be counted here, never
    stored."""
    return {
        date.fromisoformat(r["day"]): DayActivity(events=r["records"], people=frozenset(r["people"]))
        for r in store.records_by_day(tenant, first, last)
    }


def decide_by_day(session: Session, tenant: str, first: date, last: date) -> dict[date, DayActivity]:
    rows = session.execute(
        select(DecideTally.day, DecideTally.user_hash, DecideTally.calls).where(
            DecideTally.tenant_id == tenant, DecideTally.day >= first, DecideTally.day <= last
        )
    ).all()
    calls: dict[date, int] = {}
    people: dict[date, set[str]] = {}
    for row in rows:
        calls[row.day] = calls.get(row.day, 0) + int(row.calls)
        people.setdefault(row.day, set()).add(row.user_hash)
    return {day: DayActivity(calls=calls[day], people=frozenset(people[day])) for day in calls}


# --- the job ------------------------------------------------------------------------------------------------


def write_usage(session: Session, tenant: str, usage: Mapping[date, Mapping[str, int]]) -> int:
    """Upsert the metrics: a value replaces the stored one (never adds to it). Returns the rows written."""
    rows = [
        {"tenant_id": tenant, "day": day, "metric": metric, "value": value}
        for day, metrics in usage.items()
        for metric, value in metrics.items()
    ]
    if not rows:
        return 0
    statement = insert(UsageDaily).values(rows)
    session.execute(
        statement.on_conflict_do_update(
            index_elements=["tenant_id", "day", "metric"],
            set_={"value": statement.excluded.value, "computed_at": func.now()},
        )
    )
    return len(rows)


@dataclass
class MeterOutcome:
    tenant: str
    days: int = 0
    telemetry: bool = False
    """Whether the telemetry store was read (False: not configured, so telemetry counted as none)."""
    error: str | None = None

    def json(self) -> dict[str, Any]:
        return {"tenant": self.tenant, "days": self.days, "telemetry": self.telemetry, "error": self.error}


def meter_tenant(
    session: Session, tenant: str, first: date, last: date, store: TelemetryStore | None
) -> MeterOutcome:
    """Meter `first`..`last` for one tenant, in `session` bound to it. A telemetry store failure writes
    nothing, so a good day is never overwritten with zeros. Commits."""
    outcome = MeterOutcome(tenant)
    since = first.replace(day=1)
    if store is not None:
        try:
            telemetry = telemetry_by_day(store, tenant, since, last)
        except (StoreUnavailable, KeyError, ValueError) as exc:
            outcome.error = f"telemetry store: {type(exc.__cause__ or exc).__name__}"
            return outcome
        outcome.telemetry = True
    else:
        telemetry = {}
    usage = daily_usage(merge(telemetry, decide_by_day(session, tenant, since, last)), first, last)
    write_usage(session, tenant, usage)
    session.execute(
        delete(DecideTally).where(
            DecideTally.tenant_id == tenant, DecideTally.day < today() - timedelta(days=TALLY_RETENTION_DAYS)
        )
    )
    session.commit()
    outcome.days = len(usage)
    return outcome


def tenants_to_meter(session: Session, only: str | None = None) -> list[str]:
    """Every tenant that is not being deleted (ids only)."""
    with system_context(session, "usage metering: tenant ids"):
        query = select(Tenant.id).where(Tenant.status != DELETING).order_by(Tenant.id)
        if only is not None:
            query = query.where(Tenant.id == only)
        return list(session.scalars(query))


def meter_everywhere(
    settings: Settings,
    first: date,
    last: date,
    store: TelemetryStore | None,
    only: str | None = None,
) -> list[MeterOutcome]:
    """Meter every tenant (or `only`), each in a session of its own bound to it."""
    factory = sessionmaker(get_engine(settings), expire_on_commit=False)
    with factory() as session:
        tenants = tenants_to_meter(session, only)
        session.commit()
    outcomes = []
    for tenant in tenants:
        with factory() as session:
            bind_tenant(session, tenant)
            try:
                outcome = meter_tenant(session, tenant, first, last, store)
            except SQLAlchemyError as exc:
                session.rollback()
                outcome = MeterOutcome(tenant, error=f"database: {type(exc).__name__}")
        if outcome.error:
            log.warning("usage metering of tenant %s failed: %s", tenant, outcome.error)
        outcomes.append(outcome)
    return outcomes


async def metering_loop(settings: Settings, first_delay: float = 300.0) -> None:
    """Every `usage_metering_minutes`, meter yesterday and today for every tenant (yesterday again so the
    telemetry that arrives after midnight is in it)."""
    await asyncio.sleep(first_delay)
    while True:
        try:
            last = today()
            outcomes = await asyncio.to_thread(
                meter_everywhere, settings, last - timedelta(days=1), last, stores.from_settings(settings)
            )
            failed = [o.tenant for o in outcomes if o.error]
            if failed:
                log.warning("usage metering: %d of %d tenants failed", len(failed), len(outcomes))
        except Exception:
            log.exception("usage metering failed")
        await asyncio.sleep(max(60.0, settings.usage_metering_minutes * 60.0))


# --- reading it ---------------------------------------------------------------------------------------------


def stored_usage(session: Session, tenant: str, first: date, last: date) -> list[UsageDaily]:
    """The tenant's metered rows (in a session bound to it)."""
    return list(
        session.scalars(
            select(UsageDaily)
            .where(UsageDaily.tenant_id == tenant, UsageDaily.day >= first, UsageDaily.day <= last)
            .order_by(UsageDaily.day, UsageDaily.metric)
        )
    )


def usage_of_every_tenant(session: Session, first: date, last: date) -> dict[str, list[UsageDaily]]:
    """Every tenant's metered rows, for the operators (counts only)."""
    with system_context(session, "operator: usage of every tenant"):
        rows = session.scalars(
            select(UsageDaily)
            .where(UsageDaily.day >= first, UsageDaily.day <= last)
            .order_by(UsageDaily.tenant_id, UsageDaily.day, UsageDaily.metric)
        ).all()
    by_tenant: dict[str, list[UsageDaily]] = {}
    for row in rows:
        by_tenant.setdefault(row.tenant_id, []).append(row)
    return by_tenant


def usage_json(rows: Sequence[UsageDaily], first: date, last: date) -> dict[str, Any]:
    """Metered days (a day the job has not metered yet is missing), the period's totals, and per calendar
    month its distinct active developers from the 1st up to the last metered day in the range."""
    by_day: dict[date, dict[str, Any]] = {}
    for row in rows:
        entry = by_day.setdefault(row.day, {"day": row.day.isoformat(), "computed_at": None})
        entry[row.metric] = int(row.value)
        computed = row.computed_at.isoformat() if row.computed_at else None
        entry["computed_at"] = max(filter(None, (entry["computed_at"], computed)), default=None)
    entries = [{m: None for m in USAGE_METRICS} | by_day[d] for d in sorted(by_day)]
    months: dict[str, dict[str, Any]] = {}
    for entry in entries:
        month = entry["day"][:7]
        months[month] = {
            "month": month,
            "active_developers": entry["active_developers_month"],
            "since": f"{month}-01",
            "through": entry["day"],
        }
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "timezone": "UTC",
        "days": entries,
        "totals": {
            "telemetry_events": sum(e["telemetry_events"] or 0 for e in entries),
            "decide_calls": sum(e["decide_calls"] or 0 for e in entries),
            "active_developers_peak": max((e["active_developers"] or 0 for e in entries), default=0),
            "metered_days": len(entries),
        },
        "months": list(months.values()),
    }


def month_active_developers(session: Session, tenant: str, month: date) -> int | None:
    """What a bill charges for (docs/metering.md): the distinct active developers of `month` (any day in
    it), from its last metered day; None when nothing of the month is metered yet."""
    first = month.replace(day=1)
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    value = session.scalar(
        select(UsageDaily.value)
        .where(
            UsageDaily.tenant_id == tenant,
            UsageDaily.metric == "active_developers_month",
            UsageDaily.day >= first,
            UsageDaily.day <= last,
        )
        .order_by(UsageDaily.day.desc())
        .limit(1)
    )
    return int(value) if value is not None else None
