"""The history of a tenant's config syncs (TEMPA-081), shared by the replicas in `config_sync_runs`.

- A "sync now" and a verified push webhook start a run as `queued`; the sync finishes it with its outcome.
- A webhook delivery id is unique per tenant: `start` answers None for a delivery that was seen before, so a
  redelivered webhook syncs once.
- The catch-up loop keeps only the polls that did something (a new version or an error): an unchanged head
  every few minutes is noise.
- At most `KEEP` runs per tenant; older ones go when a new one starts.

Every function takes a session bound to the tenant (row-level security) and leaves the commit to the caller.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tempa_api.db.models import ConfigSyncRun
from tempa_api.services.sync_status import REPLICA, SyncRun, Trigger

KEEP = 200
"""Runs kept per tenant."""
MAX_LIST = 100


def _prune(session: Session, tenant_id: str) -> None:
    cutoff = session.scalar(
        select(ConfigSyncRun.created_at)
        .where(ConfigSyncRun.tenant_id == tenant_id)
        .order_by(ConfigSyncRun.created_at.desc())
        .offset(KEEP - 1)
        .limit(1)
    )
    if cutoff is not None:
        session.execute(
            delete(ConfigSyncRun).where(
                ConfigSyncRun.tenant_id == tenant_id, ConfigSyncRun.created_at < cutoff
            )
        )


def start(
    session: Session,
    tenant_id: str,
    trigger: Trigger,
    *,
    actor: str | None,
    sender: str | None = None,
    delivery_id: str | None = None,
    ref: str | None = None,
    outcome: str = "queued",
) -> uuid.UUID | None:
    """Record a run that starts now (`queued`, or `ignored` for a delivery that triggers nothing). None when
    the delivery id was seen before for this tenant: the caller then does nothing."""
    _prune(session, tenant_id)
    run_id = uuid.uuid4()
    statement = (
        insert(ConfigSyncRun)
        .values(
            id=run_id,
            tenant_id=tenant_id,
            trigger=trigger,
            sender=sender,
            delivery_id=delivery_id,
            ref=ref,
            outcome=outcome,
            actor=actor,
            replica=REPLICA,
            finished_at=datetime.now(UTC) if outcome != "queued" else None,
        )
        .on_conflict_do_nothing(
            index_elements=["tenant_id", "delivery_id"], index_where=ConfigSyncRun.delivery_id.is_not(None)
        )
        .returning(ConfigSyncRun.id)
    )
    return session.scalar(statement)


def finish(
    session: Session, tenant_id: str, run_id: uuid.UUID | None, run: SyncRun, actor: str | None
) -> None:
    """Record the outcome of a run: on its queued row when there is one, else as a new row (a catch-up poll
    only when it made a version or failed)."""
    row = session.get(ConfigSyncRun, run_id) if run_id is not None else None
    if row is None:
        if run.trigger == "catch_up" and run.outcome not in ("ingested", "error"):
            return
        _prune(session, tenant_id)
        row = ConfigSyncRun(tenant_id=tenant_id, trigger=run.trigger, actor=actor, replica=REPLICA)
        session.add(row)
    row.outcome = run.outcome
    row.version, row.status, row.error = run.version, run.status, run.error
    row.finished_at = run.at


def recent(session: Session, tenant_id: str, limit: int = 20) -> list[ConfigSyncRun]:
    """The tenant's last runs, newest first."""
    return list(
        session.scalars(
            select(ConfigSyncRun)
            .where(ConfigSyncRun.tenant_id == tenant_id)
            .order_by(ConfigSyncRun.created_at.desc())
            .limit(min(max(limit, 1), MAX_LIST))
        )
    )


def run_json(row: ConfigSyncRun) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "trigger": row.trigger,
        "sender": row.sender,
        "delivery_id": row.delivery_id,
        "ref": row.ref,
        "outcome": row.outcome,
        "version": row.version,
        "status": row.status,
        "error": row.error,
        "actor": row.actor,
        "replica": row.replica,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }
