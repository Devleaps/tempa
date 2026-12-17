"""GET /v1/work/now, /v1/work/delivered and /v1/work/items: the live work board (TEMPA-036, TEMPA-047).

With `work.read` the viewer sees the work in their part of the tree; without it (a developer) only their own.
Names follow the visibility rule in `services.work_board`.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import kpis
from tempa_api.auth.deps import PrincipalDep
from tempa_api.auth.principal import Path, Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Node
from tempa_api.routes.kpis import TelemetryStoreDep
from tempa_api.services import work_board
from tempa_api.services.config import live_version, model_of
from tempa_api.services.tree import node_paths
from tempa_api.telemetry_store import StoreUnavailable

router = APIRouter(prefix="/v1/work", tags=["work"])

DEFAULT_DELIVERED_DAYS = 7
MAX_OFFSET = 1_000_000

PolicyFilter = Annotated[
    str | None,
    Query(
        min_length=1,
        max_length=200,
        description="only work with a session in which this Tempa policy decided in the period",
    ),
]


def _scopes(session: Session, principal: Principal, node: str | None) -> tuple[list[Path], bool]:
    """The subtrees to show and whether only the viewer's own rows may be returned."""
    node_id = node or principal.tenant_id
    row = session.scalar(select(Node).where(Node.tenant_id == principal.tenant_id, Node.key == node_id))
    if row is None:
        raise HTTPException(404, "no such node")
    requested = node_paths(session, principal.tenant_id)[row.id]
    viewer = principal.scopes(Permission.WORK_READ)
    if not viewer:
        return [requested], True
    try:
        return kpis.kpi_scopes(viewer, requested), False
    except kpis.OutOfScope as exc:
        raise HTTPException(403, str(exc)) from exc


def _namer(session: Session, settings: Settings, principal: Principal, now: datetime) -> work_board.Namer:
    live = live_version(session, principal.tenant_id)
    model = model_of(live) if live is not None and live.snapshot is not None else None
    return work_board.Namer(session, settings, principal, model, live.source_ref if live else "", now)


@router.get("/now")
def work_now(
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    telemetry: TelemetryStoreDep,
    node: Annotated[str | None, Query(description="node id; defaults to the tenant")] = None,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    scopes, own_only = _scopes(session, principal, node)
    store = kpis.require_store(telemetry, settings)
    try:
        rows = work_board.now_rows(
            store, _namer(session, settings, principal, now), scopes, own_only=own_only
        )
    except StoreUnavailable as exc:
        raise kpis.store_unavailable(exc, principal.tenant_id) from exc
    return {
        "node": node or principal.tenant_id,
        "scopes": [".".join(s) for s in scopes],
        "own_only": own_only,
        "online_within_seconds": int(work_board.ONLINE_WITHIN.total_seconds()),
        "at": now.isoformat(),
        "rows": rows,
    }


@router.get("/delivered")
def work_delivered(
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    telemetry: TelemetryStoreDep,
    node: Annotated[str | None, Query(description="node id; defaults to the tenant")] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    policy: PolicyFilter = None,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    end = to or now
    start = from_ or end - timedelta(days=DEFAULT_DELIVERED_DAYS)
    if start >= end:
        raise HTTPException(422, "from must be before to")
    scopes, own_only = _scopes(session, principal, node)
    store = kpis.require_store(telemetry, settings)
    namer = _namer(session, settings, principal, now)
    try:
        rows = work_board.delivered_rows(store, namer, scopes, start, end, own_only=own_only, policy=policy)
    except StoreUnavailable as exc:
        raise kpis.store_unavailable(exc, principal.tenant_id) from exc
    return {
        "node": node or principal.tenant_id,
        "scopes": [".".join(s) for s in scopes],
        "own_only": own_only,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "policy": policy,
        "rows": rows,
    }


@router.get("/items")
def work_items(
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    telemetry: TelemetryStoreDep,
    node: Annotated[str | None, Query(description="node id; defaults to the tenant")] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    policy: PolicyFilter = None,
    limit: Annotated[
        int | None,
        Query(
            ge=1, le=work_board.MAX_PAGE, description="cards at most per column (or of the list); all without"
        ),
    ] = None,
    offset: Annotated[
        list[str] | None,
        Query(
            description="column:n, repeatable: skip the first n cards of that column (all:n with group=all)"
        ),
    ] = None,
    column_limit: Annotated[
        list[str] | None,
        Query(description="column:n, repeatable: n cards at most in that column instead of limit"),
    ] = None,
    group: Annotated[
        Literal["column", "all"],
        Query(description="column pages each kanban column on its own; all pages every item as one list"),
    ] = "column",
) -> dict[str, Any]:
    """Work items in progress or delivered in the period, one per issue: the kanban view (TEMPA-047), paged
    per column or as one list, with the total per column (#675)."""
    now = datetime.now(UTC)
    end = to or now
    start = from_ or end - timedelta(days=DEFAULT_DELIVERED_DAYS)
    if start >= end:
        raise HTTPException(422, "from must be before to")
    page = work_board.Page(
        group=group,
        limit=limit,
        limits=_per_column(column_limit, "column_limit", minimum=1, maximum=work_board.MAX_PAGE),
        offsets=_per_column(offset, "offset", minimum=0, maximum=MAX_OFFSET),
    )
    scopes, own_only = _scopes(session, principal, node)
    store = kpis.require_store(telemetry, settings)
    namer = _namer(session, settings, principal, now)
    try:
        rows, totals = work_board.item_board(
            store, namer, scopes, start, end, own_only=own_only, policy=policy, page=page
        )
    except StoreUnavailable as exc:
        raise kpis.store_unavailable(exc, principal.tenant_id) from exc
    return {
        "node": node or principal.tenant_id,
        "scopes": [".".join(s) for s in scopes],
        "own_only": own_only,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "policy": policy,
        "online_within_seconds": int(work_board.ONLINE_WITHIN.total_seconds()),
        "at": now.isoformat(),
        "group": group,
        "limit": limit,
        "totals": totals,
        "rows": rows,
    }


def _per_column(values: list[str] | None, name: str, *, minimum: int, maximum: int) -> dict[str, int]:
    """`column:n` pairs as {column: n}; 422 on anything else."""
    out: dict[str, int] = {}
    for value in values or []:
        column, _, number = value.rpartition(":")
        valid = bool(column) and number.isascii() and number.isdigit() and len(number) <= 9
        if not valid or not minimum <= int(number) <= maximum:
            raise HTTPException(
                422, f"{name} takes column:n with n from {minimum} to {maximum}, not {value!r}"
            )
        out[column] = int(number)
    return out


@router.get("/item")
def work_item(
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    telemetry: TelemetryStoreDep,
    key: Annotated[
        str, Query(min_length=1, max_length=300, description="the work item key, e.g. org/repo#45")
    ],
    node: Annotated[str | None, Query(description="node id; defaults to the tenant")] = None,
) -> dict[str, Any]:
    """The log of one work item (TEMPA-049): a summary and every event of the sessions on it, oldest first."""
    now = datetime.now(UTC)
    scopes, own_only = _scopes(session, principal, node)
    store = kpis.require_store(telemetry, settings)
    try:
        log = work_board.item_log(
            store, _namer(session, settings, principal, now), scopes, key, own_only=own_only
        )
    except StoreUnavailable as exc:
        raise kpis.store_unavailable(exc, principal.tenant_id) from exc
    if log is None:
        raise HTTPException(404, "no such work item in your part of the tree")
    return {"node": node or principal.tenant_id, "own_only": own_only, "at": now.isoformat()} | log
