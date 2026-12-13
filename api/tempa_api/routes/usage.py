"""Usage metering (TEMPA-072): a tenant's own usage for its platform owner, every tenant's for the
installation's operators, and metering a range again.

- `GET /v1/tenant/usage?from&to`: the caller's tenant, platform owners only (`tenant.settings` on the tenant
  node), read in the request's session (bound to the tenant).
- `GET /v1/operator/usage?from&to`: every tenant, operators only (403 for everyone else).
- `POST /v1/operator/usage/run?from&to[&tenant]`: meter the range again (idempotent), operators only, audited
  in the home tenant.

Every tenant's estimated cost next to its revenue (`GET /v1/operator/costs`, TEMPA-076) is the cloud module's.

Dates are `YYYY-MM-DD` days in UTC; `to` defaults to today, `from` to the 1st of `to`'s month. Counts only.
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import OperatorDep, check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.kpis import TelemetryStoreDep
from tempa_api.services import lifecycle, usage
from tempa_api.services.usage import UsageError
from tempa_api.tenancy import home_tenant

router = APIRouter(prefix="/v1/tenant", tags=["admin"])
operator_router = APIRouter(prefix="/v1/operator", tags=["operator"])

UsageReader = Annotated[Principal, Depends(require_any(Permission.TENANT_SETTINGS))]
From = Annotated[date | None, Query(alias="from", description="first day (UTC), YYYY-MM-DD")]
To = Annotated[date | None, Query(description="last day (UTC), YYYY-MM-DD; default today")]


def _range(first: date | None, last: date | None) -> tuple[date, date]:
    try:
        return usage.check_range(first, last)
    except UsageError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.get("/usage")
def tenant_usage(
    principal: UsageReader, session: SessionDep, from_: From = None, to: To = None
) -> dict[str, Any]:
    """The tenant's metered usage per day (active developers, telemetry events, decide calls), the period's
    totals and the month's distinct active developers. Platform owners only."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))
    first, last = _range(from_, to)
    rows = usage.stored_usage(session, principal.tenant_id, first, last)
    return {"tenant": principal.tenant_id} | usage.usage_json(rows, first, last)


def _every_tenant(session: Session, first: date, last: date) -> list[dict[str, Any]]:
    rows = usage.usage_of_every_tenant(session, first, last)
    return [
        {"tenant": t.id, "name": t.name, "status": t.status}
        | usage.usage_json(rows.get(t.id, []), first, last)
        for t in lifecycle.list_tenants(session)
    ]


@operator_router.get("/usage")
def every_tenant_usage(
    _: OperatorDep, session: SessionDep, from_: From = None, to: To = None
) -> dict[str, Any]:
    """Every tenant's metered usage in the range (tenants without any metered day too), for operators."""
    first, last = _range(from_, to)
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "timezone": "UTC",
        "tenants": _every_tenant(session, first, last),
    }


@operator_router.post("/usage/run")
def run_metering(
    operator: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    telemetry: TelemetryStoreDep,
    from_: From = None,
    to: To = None,
    tenant: Annotated[str | None, Query(description="one tenant; default every tenant")] = None,
) -> dict[str, Any]:
    """Meter the range again from the sources (replacing, never adding to, what was stored). A tenant whose
    telemetry could not be read keeps its stored days and is listed with its error."""
    first, last = _range(from_, to)
    outcomes = usage.meter_everywhere(settings, first, last, telemetry, only=tenant)
    if tenant is not None and not outcomes:
        raise HTTPException(404, f"no tenant {tenant!r}")
    results = [o.json() for o in outcomes]
    audit.record(
        session,
        tenant_id=home_tenant(settings),
        actor=operator.actor,
        action=audit.Action.USAGE_METER,
        target=tenant,
        details={
            "from": first.isoformat(),
            "to": last.isoformat(),
            "tenants": len(results),
            "failed": [r["tenant"] for r in results if r["error"]],
        },
    )
    session.commit()
    return {"from": first.isoformat(), "to": last.isoformat(), "tenants": results}
