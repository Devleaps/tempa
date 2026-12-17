"""Reading the audit log, scoped by role; exporting, verifying and forwarding it (TEMPA-133).

For auditors (TEMPA-275): a server-side total, the actors in their scope, a chain check of a range and an
export of the filtered entries, all within the caller's audit scope.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, func, or_, select, true
from sqlalchemy.orm import Session

from tempa_api import audit as audit_log
from tempa_api.audit import export as audit_export
from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Path, Permission, Principal, is_within
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep, get_engine
from tempa_api.db.models import AuditForwarding, AuditLog, Node
from tempa_api.db.rls import bind_tenant
from tempa_api.services import audit_forwarding as forwarding
from tempa_api.services.tree import ltree_path, node_paths

router = APIRouter(prefix="/v1", tags=["admin"])
tenant_router = APIRouter(prefix="/v1/tenant/audit", tags=["admin"])

AuditReader = Annotated[Principal, Depends(require_any(Permission.AUDIT_READ))]


def _within(path: Path) -> ColumnElement[bool]:
    return AuditLog.node_path.op("<@")(ltree_path(path))


def scope_filter(principal: Principal) -> ColumnElement[bool]:
    """Rows inside the caller's audit scopes. Tenant-wide rows (no node) need a scope on the tenant."""
    scopes = principal.scopes(Permission.AUDIT_READ)
    if (principal.tenant_id,) in scopes:
        return true()
    return or_(*[_within(s) for s in scopes])


def node_path_of(session: Session, tenant_id: str, node_id: str) -> Path:
    node = session.scalar(select(Node).where(Node.tenant_id == tenant_id, Node.key == node_id))
    if node is None:
        raise HTTPException(404, "no such node")
    return node_paths(session, tenant_id)[node.id]


def entry_json(row: AuditLog) -> dict[str, Any]:
    return {
        "id": row.id,
        "at": row.at.isoformat(),
        "actor": row.actor,
        "action": row.action,
        "target": row.target,
        "node": row.details.get("node"),
        "channel": row.channel,
        "details": row.details,
        "hash": row.hash,
    }


@dataclass(frozen=True)
class EntryFilters:
    """The filters of `GET /v1/audit`, its export and its count: one definition, so they cannot drift."""

    action: list[str] | None
    actor: str | None
    target: str | None
    node: str | None
    from_: datetime | None
    to: datetime | None

    def used(self) -> list[str]:
        """The names of the filters in use (never their values: an actor is a person)."""
        values = {"action": self.action, "actor": self.actor, "target": self.target, "node": self.node}
        return sorted(k for k, v in {**values, "from": self.from_, "to": self.to}.items() if v)


def entry_filters(
    action: Annotated[list[str] | None, Query(description="Any of these actions (repeatable)")] = None,
    actor: str | None = None,
    target: str | None = None,
    node: Annotated[str | None, Query(description="Only this node's subtree")] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
) -> EntryFilters:
    return EntryFilters(action, actor, target, node, from_, to)


FiltersDep = Annotated[EntryFilters, Depends(entry_filters)]


def entry_conditions(session: Session, principal: Principal, f: EntryFilters) -> list[ColumnElement[bool]]:
    """The rows of the caller's tenant inside their audit scope that match the filters; a node outside the
    scope is a 403."""
    where = [AuditLog.tenant_id == principal.tenant_id, scope_filter(principal)]
    if f.node is not None:
        path = node_path_of(session, principal.tenant_id, f.node)
        if not any(is_within(path, s) or is_within(s, path) for s in principal.scopes(Permission.AUDIT_READ)):
            raise HTTPException(403, "outside your part of the tree")
        where.append(_within(path))
    if f.action:
        where.append(AuditLog.action.in_(f.action))
    if f.actor:
        where.append(AuditLog.actor == f.actor)
    if f.target:
        where.append(AuditLog.target == f.target)
    if f.from_:
        where.append(AuditLog.at >= f.from_)
    if f.to:
        where.append(AuditLog.at < f.to)
    return where


@router.get("/audit")
def list_audit(
    principal: AuditReader,
    session: SessionDep,
    filters: FiltersDep,
    before: Annotated[int | None, Query(description="Return rows with a lower id (paging)")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    """The entries in the caller's audit scope, newest first, and `total`: how many match the filters on
    every page together (counted on the server)."""
    where = entry_conditions(session, principal, filters)
    page = where + [AuditLog.id < before] if before else where
    rows = session.scalars(select(AuditLog).where(*page).order_by(AuditLog.id.desc()).limit(limit)).all()
    return {
        "entries": [entry_json(r) for r in rows],
        "next_before": rows[-1].id if len(rows) == limit else None,
        "total": session.scalar(select(func.count()).select_from(AuditLog).where(*where)) or 0,
    }


@router.get("/audit/actors")
def list_audit_actors(
    principal: AuditReader,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> dict[str, Any]:
    """Who acted in the caller's audit scope, most recently active first: suggestions for the actor filter.
    Only actors of entries the caller may read, so a person outside their part of the tree never shows."""
    last = func.max(AuditLog.id)
    query = (
        select(AuditLog.actor)
        .where(AuditLog.tenant_id == principal.tenant_id, scope_filter(principal))
        .group_by(AuditLog.actor)
        .order_by(last.desc())
        .limit(limit)
    )
    return {"actors": list(session.scalars(query))}


@router.get("/audit/verify")
def verify_audit_range(
    principal: AuditReader,
    session: SessionDep,
    first: Annotated[int, Query(ge=1, description="The oldest entry's id of the range")],
    last: Annotated[int, Query(ge=1, description="The newest entry's id of the range")],
) -> dict[str, Any]:
    """Recompute the hash chain from entry `first` to entry `last` (the range a page shows), linked to the
    entry before it. The tenant has one chain, so every row in between counts, also those outside the caller's
    scope; a broken row outside it is reported without its id (`outside_scope`)."""
    if first > last:
        raise HTTPException(400, "first must not be after last")
    return range_check(session, principal, first, last)


def range_check(session: Session, principal: Principal, first: int, last: int) -> dict[str, Any]:
    """The chain check of a range as the caller may see it: a broken row outside their scope has no id."""
    result = audit_log.verify_range(session, principal.tenant_id, first, last)
    broken = result.broken_at
    visible = broken is not None and session.scalar(
        select(AuditLog.id).where(AuditLog.id == broken, scope_filter(principal))
    )
    return {
        "ok": result.ok,
        "first": first,
        "last": last,
        "checked": result.checked,
        "broken_at": broken if visible else None,
        "outside_scope": broken is not None and not visible,
        "reason": result.reason,
    }


EXPORT_BATCH = 500


def _export_span(
    session: Session, where: list[ColumnElement[bool]], limit: int | None
) -> tuple[int, int, int]:
    """How many rows the export holds, and its first and last id. The last row is fixed before the export is
    recorded, so the file holds exactly the rows counted here and never the export's own entry."""
    nth = select(AuditLog.id).where(*where).order_by(AuditLog.id).offset((limit or 1) - 1).limit(1)
    newest = select(func.max(AuditLog.id)).where(*where)
    last = (session.scalar(nth) if limit else None) or session.scalar(newest) or 0
    rows, first = session.execute(
        select(func.count(), func.min(AuditLog.id)).where(*where, AuditLog.id <= last)
    ).one()
    return rows, first, last


@router.get("/audit/export", response_model=None)
def export_audit_entries(
    principal: AuditReader,
    session: SessionDep,
    settings: SettingsDep,
    filters: FiltersDep,
    format: Literal["csv", "json", "jsonl"] = "csv",
    after: Annotated[int, Query(ge=0, description="Only rows with a higher id (paging)")] = 0,
    limit: Annotated[int | None, Query(ge=1, description="At most this many rows; all when absent")] = None,
) -> StreamingResponse:
    """The entries `GET /v1/audit` filters, in the caller's audit scope, oldest first, streamed in batches
    read on the server: CSV, JSON or JSONL, every row with its hashes. Audited as `audit.export` (kind
    `entries`) before the first row, so the export is never part of itself."""
    where = entry_conditions(session, principal, filters) + [AuditLog.id > after]
    rows, first, last = _export_span(session, where, limit)
    next_after = last if limit and rows == limit else None
    tenant = principal.tenant_id
    audit_log.record(
        session,
        tenant_id=tenant,
        actor=principal.actor,
        action=audit_log.Action.AUDIT_EXPORT,
        target=tenant,
        details={
            "kind": "entries",
            "format": format,
            "filters": filters.used(),
            "after": after,
            "rows": rows,
            "first": first,
            "last": last if rows else None,
        },
    )
    session.commit()
    bounded = [*where, AuditLog.id <= last]
    chunks = _export_chunks(settings, tenant, bounded, format, {"rows": rows, "next_after": next_after})
    day = datetime.now(UTC).strftime("%Y%m%d")
    headers = {
        "Cache-Control": "no-store",
        "Content-Disposition": f'attachment; filename="tempa-audit-{tenant}-{day}.{format}"',
        "X-Tempa-Rows": str(rows),
    }
    if next_after is not None:
        headers["X-Tempa-Next-After"] = str(next_after)
    return StreamingResponse(chunks, media_type=audit_export.MEDIA_TYPES[format], headers=headers)


def _batches(settings: Settings, tenant: str, where: list[ColumnElement[bool]]) -> Iterator[list[AuditLog]]:
    """The rows in id order, `EXPORT_BATCH` at a time, from a session of the stream's own that is bound to
    the tenant (row-level security), open only while the response streams."""
    with Session(get_engine(settings)) as session:
        bind_tenant(session, tenant)
        cursor = 0
        while True:
            query = select(AuditLog).where(*where, AuditLog.id > cursor).order_by(AuditLog.id)
            batch = list(session.scalars(query.limit(EXPORT_BATCH)))
            if not batch:
                return
            yield batch
            cursor = batch[-1].id


def _export_chunks(
    settings: Settings, tenant: str, where: list[ColumnElement[bool]], format: str, meta: dict[str, Any]
) -> Iterator[str]:
    if format == "csv":
        yield audit_export.to_csv([])
    if format == "json":
        # The counts first, so a reader knows them before the entries stream in.
        yield json.dumps({"tenant": tenant, **meta})[:-1] + ', "entries": ['
    separator = ""
    for batch in _batches(settings, tenant, where):
        entries = [audit_export.export_row(r) for r in batch]
        if format == "csv":
            yield audit_export.to_csv(entries, header=False)
        elif format == "jsonl":
            yield audit_export.to_jsonl(entries)
        else:
            yield separator + ",".join(json.dumps(e, ensure_ascii=False) for e in entries)
            separator = ","
    if format == "json":
        yield "]}"


# --- export, verification and forwarding (TEMPA-133) -------------------------------------------------------

Exporter = Annotated[Principal, Depends(require_any(Permission.TENANT_EXPORT))]
SettingsOwner = Annotated[Principal, Depends(require_any(Permission.TENANT_SETTINGS))]
MAX_EXPORT_ROWS = 5000


def head_json(session: Session, tenant_id: str) -> dict[str, Any]:
    """The tenant's newest row (the chain head): its id and hash, or the genesis for an empty log."""
    head = forwarding.chain_head(session, tenant_id)
    return {"id": head.id, "hash": head.hash} if head else {"id": 0, "hash": audit_log.GENESIS}


@tenant_router.get("/export", response_model=None)
def export_audit(
    principal: Exporter,
    session: SessionDep,
    format: Literal["jsonl", "csv", "json"] = "jsonl",
    action: Annotated[list[str] | None, Query()] = None,
    actor: str | None = None,
    target: str | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    after: Annotated[int, Query(ge=0, description="Return rows with a higher id (paging)")] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_EXPORT_ROWS)] = 1000,
) -> Response | dict[str, Any]:
    """The tenant's audit log in chain order (oldest first), every row with its `prev_hash` and `hash`, for
    platform owners (`tenant.export` on the tenant node). `X-Tempa-Chain-Head` is the newest row when the page
    was read and `X-Tempa-Next-After` the `after` of the next page. Audited as `audit.export`."""
    check(principal, Permission.TENANT_EXPORT, (principal.tenant_id,))
    tenant = principal.tenant_id
    query = select(AuditLog).where(AuditLog.tenant_id == tenant, AuditLog.id > after)
    if action:
        query = query.where(AuditLog.action.in_(action))
    if actor:
        query = query.where(AuditLog.actor == actor)
    if target:
        query = query.where(AuditLog.target == target)
    if from_:
        query = query.where(AuditLog.at >= from_)
    if to:
        query = query.where(AuditLog.at < to)
    rows = session.scalars(query.order_by(AuditLog.id).limit(limit)).all()
    entries = [audit_export.export_row(r) for r in rows]
    head = head_json(session, tenant)
    next_after = rows[-1].id if len(rows) == limit else None
    filters = {"action": action, "actor": actor, "target": target, "from": from_, "to": to}
    audit_log.record(
        session,
        tenant_id=tenant,
        actor=principal.actor,
        action=audit_log.Action.AUDIT_EXPORT,
        target=tenant,
        details={
            "format": format,
            "filters": sorted(k for k, v in filters.items() if v),
            "after": after,
            "rows": len(entries),
            "first": entries[0]["id"] if entries else None,
            "last": entries[-1]["id"] if entries else None,
        },
    )
    session.commit()
    if format == "json":
        return {"tenant": tenant, "entries": entries, "next_after": next_after, "head": head}
    headers = {
        "Cache-Control": "no-store",
        "X-Tempa-Chain-Head": f"{head['id']}:{head['hash']}",
        "Content-Disposition": f'attachment; filename="tempa-audit-{tenant}-{after}.{format}"',
    }
    if next_after is not None:
        headers["X-Tempa-Next-After"] = str(next_after)
    body = audit_export.to_jsonl(entries) if format == "jsonl" else audit_export.to_csv(entries)
    return Response(body, media_type=audit_export.MEDIA_TYPES[format], headers=headers)


@tenant_router.get("/verify")
def verify_audit(principal: AuditReader, session: SessionDep) -> dict[str, Any]:
    """Recompute the tenant's own hash chain (row-level security shows no other tenant's rows), for whoever
    reads the whole tenant's audit log (`audit.read` on the tenant node)."""
    check(principal, Permission.AUDIT_READ, (principal.tenant_id,))
    result = audit_log.verify(session)
    return {
        "ok": result.ok,
        "checked": result.checked,
        "broken_at": result.broken_at,
        "reason": result.reason,
        "head": head_json(session, principal.tenant_id),
    }


class ForwardingBody(BaseModel):
    """`PUT /v1/tenant/audit/forwarding`: the destination. Its secret is a tenant secret, never in here."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["webhook", "otlp"]
    url: str
    enabled: bool = True
    start: Literal["now", "beginning"] | None = None
    """`now`: from the next entry; `beginning`: the whole log; absent: keep the position (`now` when new)."""


def _forwarding_answer(session: Session, settings: SettingsDep, tenant_id: str) -> dict[str, Any]:
    row = session.scalar(select(AuditForwarding).where(AuditForwarding.tenant_id == tenant_id))
    return {
        "forwarding": forwarding.forwarding_json(session, row),
        "secret_names": dict(forwarding.SECRET_NAMES),
        "interval_seconds": settings.audit_forward_seconds,
    }


@tenant_router.get("/forwarding")
def get_forwarding(principal: SettingsOwner, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """Where the tenant's audit log is forwarded, and how far delivery got (platform owners)."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))
    return _forwarding_answer(session, settings, principal.tenant_id)


@tenant_router.put("/forwarding")
def set_forwarding(
    body: ForwardingBody, principal: SettingsOwner, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Set or change the destination (platform owners): a `webhook` (HMAC-signed with the tenant secret
    `audit_webhook_secret`) or an `otlp` logs endpoint (headers in `audit_otlp_credential`); store the secret
    first. Audited as `audit.forwarding_change`."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))
    try:
        row, new = forwarding.put(
            session,
            principal.tenant_id,
            principal.actor,
            kind=body.kind,
            url=body.url,
            enabled=body.enabled,
            start=body.start,
        )
    except forwarding.ForwardingError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    audit_log.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit_log.Action.AUDIT_FORWARDING_CHANGE,
        target=principal.tenant_id,
        details={
            "op": "create" if new else "update",
            "kind": row.kind,
            "host": forwarding.host_of(row.url),
            "secret": row.secret_name,
            "enabled": row.enabled,
            "start": body.start,
        },
    )
    session.commit()
    return _forwarding_answer(session, settings, principal.tenant_id)


@tenant_router.delete("/forwarding")
def remove_forwarding(principal: SettingsOwner, session: SessionDep) -> dict[str, Any]:
    """Stop forwarding and forget the destination (platform owners); its secret stays in the secret store."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))
    row = forwarding.remove(session, principal.tenant_id)
    if row is None:
        raise HTTPException(404, "no forwarding destination is set")
    audit_log.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit_log.Action.AUDIT_FORWARDING_CHANGE,
        target=principal.tenant_id,
        details={"op": "remove", "kind": row.kind, "host": forwarding.host_of(row.url)},
    )
    session.commit()
    return {"removed": True}
