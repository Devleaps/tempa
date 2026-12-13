"""The retention purge (TEMPA-285): delete each tenant's telemetry older than its retention.

ClickHouse drops a row when the retention stamped on it at ingest (`tempa.retention_days`, the TTLs in
deploy/clickhouse/views.sql) has passed. A stamp never shrinks: a row written while a tenant kept 90 days
keeps 90 days after its plan or its platform owner says 14. This job closes that gap, rows written before
the change included.

Per tenant (every tenant that is not being deleted) and per table of the telemetry store
(`TelemetryStore.retention_limits`), the store asks whether any of the tenant's rows is older than the
tenant's retention (`services.retention.telemetry_retention`: events on logs and spans, aggregates on
metrics, and on the
ClickHouse rollups' rows the retention of the raw rows they add up, #674). Only then does it delete those
rows (on ClickHouse a lightweight `DELETE FROM`, which masks the rows instead of rewriting whole parts). Once
the old rows are gone a run finds nothing and changes nothing: the purge is idempotent, and most runs send no
delete at all. Replicas may overlap: a second delete of the same rows matches nothing. A purge that deleted
something is in the tenant's audit log.

A store that may not delete (ClickHouse without `TEMPA_CLICKHOUSE_WRITER_USER`) only reports, per tenant, the
tables that hold rows beyond the retention. One tenant's failure, in Postgres or the store, is logged and the
run goes on.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import Tenant
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.services import retention as applied_retention
from tempa_api.services.tenant_status import DELETING
from tempa_api.telemetry.token import Retention
from tempa_api.telemetry_store import Limit, StoreUnavailable, stores

log = logging.getLogger(__name__)

ACTOR = "tempa:retention-purge"


class Store(Protocol):
    """The part of a `TelemetryStore` the purge uses (an in-memory twin in the tests)."""

    can_delete: bool

    def retention_limits(self, retention: Retention) -> list[Limit]: ...

    def has_older(self, tenant: str, limit: Limit) -> bool: ...

    def delete_older(self, tenant: str, limit: Limit) -> None: ...


@dataclass
class Outcome:
    tenant_id: str
    retention: Retention | None = None
    purged: list[str] = field(default_factory=list)
    """Tables a delete was sent for (a rollup as `table.kind`, `Limit.label`)."""
    pending: list[str] = field(default_factory=list)
    """Tables with rows beyond the retention that were not deleted (the store may not delete)."""
    error: str | None = None


def purge_tenant(store: Store, tenant: str, retention: Retention) -> Outcome:
    """Delete `tenant`'s telemetry older than `retention`, table by table, only where there is any. Stops at
    the first failure of the store, keeping what it purged before it (the next run picks up the rest)."""
    outcome = Outcome(tenant, retention)
    for limit in store.retention_limits(retention):
        try:
            if not store.has_older(tenant, limit):
                continue
            if not store.can_delete:
                outcome.pending.append(limit.label)
                continue
            store.delete_older(tenant, limit)
        except (StoreUnavailable, ValueError) as exc:
            outcome.error = f"telemetry store ({limit.label}): {type(exc.__cause__ or exc).__name__}"
            return outcome
        outcome.purged.append(limit.label)
    return outcome


def tenants_to_purge(session: Session) -> list[str]:
    """Every tenant that is not being deleted (ids only): a suspended tenant's telemetry ages out too."""
    with system_context(session, "retention purge: tenant ids"):
        return list(session.scalars(select(Tenant.id).where(Tenant.status != DELETING).order_by(Tenant.id)))


def _record(session: Session, outcome: Outcome, retention: Retention) -> None:
    audit.record(
        session,
        tenant_id=outcome.tenant_id,
        actor=ACTOR,
        action=audit.Action.TELEMETRY_RETENTION_PURGE,
        target=outcome.tenant_id,
        channel="job",
        details={"tables": outcome.purged} | retention.model_dump(),
    )
    session.commit()


def purge_one(session: Session, settings: Settings, store: Store, tenant: str) -> Outcome:
    """One tenant, in a session bound to it: its retention, the purge, and the audit entry when it deleted."""
    try:
        retention = applied_retention.telemetry_retention(session, settings, tenant)
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        return Outcome(tenant, error=f"database: {type(exc).__name__}")
    outcome = purge_tenant(store, tenant, retention)
    if outcome.purged:
        try:
            _record(session, outcome, retention)
        except SQLAlchemyError as exc:
            session.rollback()
            outcome.error = f"audit: {type(exc).__name__}"
    return outcome


def purge_everywhere(settings: Settings, store: Store, only: str | None = None) -> list[Outcome]:
    """One run over every tenant (or `only`), each in a session of its own bound to it."""
    factory = sessionmaker(get_engine(settings), expire_on_commit=False)
    with factory() as session:
        tenants = [t for t in tenants_to_purge(session) if only is None or t == only]
        session.commit()
    outcomes = []
    for tenant in tenants:
        with factory() as session:
            bind_tenant(session, tenant)
            outcome = purge_one(session, settings, store, tenant)
        if outcome.error:
            log.warning("retention purge of tenant %s failed: %s", tenant, outcome.error)
        elif outcome.pending:
            log.warning(
                "tenant %s keeps telemetry beyond its retention in %s: the telemetry store may not delete "
                "(TEMPA_CLICKHOUSE_WRITER_USER)",
                tenant,
                ", ".join(outcome.pending),
            )
        outcomes.append(outcome)
    return outcomes


async def retention_loop(settings: Settings, first_delay: float = 1800.0) -> None:
    """Every `telemetry_retention_purge_hours`, one purge over every tenant (`purge_everywhere`)."""
    await asyncio.sleep(first_delay)
    while True:
        try:
            store = stores.from_settings(settings)
            if store is not None:
                outcomes = await asyncio.to_thread(purge_everywhere, settings, store)
                failed = [o.tenant_id for o in outcomes if o.error]
                if failed:
                    log.warning("retention purge: %d of %d tenants failed", len(failed), len(outcomes))
                # The Postgres store's stamped retention and day partitions (ClickHouse's TTLs do this).
                await asyncio.to_thread(store.expire)
        except Exception:
            log.exception("the retention purge failed")
        await asyncio.sleep(max(3600.0, settings.telemetry_retention_purge_hours * 3600.0))
