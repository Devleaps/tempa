"""GET /v1/kpis/{kpi}: team-level numbers for the viewer's part of the tree."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select

from tempa_api import kpis
from tempa_api.auth.deps import require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Node
from tempa_api.services.config import live_version
from tempa_api.services.tree import node_paths
from tempa_api.telemetry_store import StoreUnavailable, TelemetryStore, stores

router = APIRouter(prefix="/v1/kpis", tags=["kpis"])

KpiReader = Annotated[Principal, Depends(require_any(Permission.KPI_READ))]

# The event schema's harnesses, and `unknown` for telemetry no harness can be told for (TEMPA-136).
HarnessFilter = Literal["claude-code", "codex", "gemini-cli", "copilot", "antigravity", "unknown"]


def get_telemetry_store(settings: SettingsDep) -> TelemetryStore | None:
    """The installation's telemetry store (TEMPA-328), or None without one. Every query names the caller's
    tenant, and the store answers with that tenant's rows only (TEMPA-054)."""
    return stores.from_settings(settings)


TelemetryStoreDep = Annotated[TelemetryStore | None, Depends(get_telemetry_store)]


@router.get("")
def list_kpis(principal: KpiReader) -> dict[str, Any]:
    return {"kpis": [{"name": d.name, "title": d.title} for d in kpis.kpi_defs().values()]}


@router.get("/{kpi}")
def get_kpi(
    kpi: str,
    principal: KpiReader,
    settings: SettingsDep,
    session: SessionDep,
    telemetry: TelemetryStoreDep,
    node: Annotated[str | None, Query(description="node id; defaults to the tenant")] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    harness: Annotated[
        HarnessFilter | None,
        Query(description="one coding harness (telemetry KPIs only; 'unknown' for events without one)"),
    ] = None,
) -> dict[str, Any]:
    if kpi not in kpis.kpi_defs():
        raise HTTPException(404, f"unknown KPI '{kpi}'")
    if harness and kpis.kpi_defs()[kpi].engine != kpis.TELEMETRY:
        raise HTTPException(422, "the harness filter applies to the telemetry KPIs only")
    now = datetime.now(UTC)
    end = to or now
    start = from_ or end - timedelta(days=28)
    if start >= end:
        raise HTTPException(422, "from must be before to")

    node_id = node or principal.tenant_id
    row = session.scalar(select(Node).where(Node.tenant_id == principal.tenant_id, Node.key == node_id))
    if row is None:
        raise HTTPException(404, "no such node")
    requested = node_paths(session, principal.tenant_id)[row.id]
    try:
        scopes = kpis.kpi_scopes(principal.scopes(Permission.KPI_READ), requested)
    except kpis.OutOfScope as exc:
        raise HTTPException(403, str(exc)) from exc

    live = live_version(session, principal.tenant_id)

    def enrolment() -> list[dict[str, Any]]:
        return kpis.enrolment(
            session, settings, principal.tenant_id, scopes, live.source_ref if live else None, now
        )

    if kpi == "enrolment":
        rows = enrolment()
    elif kpi == "account_kinds":
        rows = kpis.account_kinds(session, settings, principal.tenant_id, scopes, now)
    else:
        # The dashboard asks for the same days again on every visit: reuse a minute-old answer (per tenant).
        store = kpis.require_store(telemetry, settings).cached()
        try:
            if kpi == "active_use":
                developers = {r["team"]: r["developers"] for r in enrolment()}
                rows = kpis.active_use(store, developers, principal.tenant_id, scopes, start, end, harness)
            elif kpi == "harness_use":
                rows = kpis.harness_use(store, principal.tenant_id, scopes, start, end, harness)
            else:
                rows = kpis.policy_decisions(store, principal.tenant_id, scopes, start, end, harness)
        except StoreUnavailable as exc:
            raise kpis.store_unavailable(exc, principal.tenant_id) from exc
    return {
        "kpi": kpi,
        "title": kpis.kpi_defs()[kpi].title,
        "node": node_id,
        "scopes": [".".join(s) for s in scopes],
        "from": start.isoformat(),
        "to": end.isoformat(),
        "grain": "team",
        "harness": harness,
        "live_version": live.source_ref if live else None,
        "rows": rows,
    }
