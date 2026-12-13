"""The asks report (#679): `GET /v1/guardrails/asks` and `POST /v1/guardrails/asks/draft`.

Reading needs `kpi.read`, as the policy decisions on the Guardrails page (the policy_decisions KPI): the
counts cover the requested node when it is inside the viewer's scope, else the viewer's own subtrees inside it
(403 when there are none). `format=csv` gives the same rows as CSV. Drafting needs `config.edit` on the
tenant node, as changing a draft's files does, and never publishes. The logic is in `services/asks_report.py`.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from tempa_api import kpis
from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Node
from tempa_api.routes.drafts import draft_json
from tempa_api.routes.kpis import HarnessFilter, TelemetryStoreDep
from tempa_api.services import asks_report
from tempa_api.services.tree import node_paths
from tempa_api.telemetry_store import StoreUnavailable

router = APIRouter(prefix="/v1/guardrails", tags=["kpis"])

Reader = Annotated[Principal, Depends(require_any(Permission.KPI_READ))]
Editor = Annotated[Principal, Depends(require_any(Permission.CONFIG_EDIT))]
DEFAULT_DAYS = 28
MAX_DAYS = 400


@router.get("/asks", response_model=None)
def get_asks(
    principal: Reader,
    session: SessionDep,
    settings: SettingsDep,
    telemetry: TelemetryStoreDep,
    node: Annotated[str | None, Query(max_length=128, description="node id; defaults to the tenant")] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    harness: Annotated[HarnessFilter | None, Query(description="the harness whose hook asked")] = None,
    format: Annotated[Literal["json", "csv"], Query(description="csv: the rows as a CSV file")] = "json",
) -> dict[str, Any] | Response:
    """The asks in the period (default the last 28 days) per rule and command shape, the most first: how
    often, by how many developers and teams, approved, rejected or abandoned (and pending), the approval rate,
    the count in the period before (`trend`), the open exception requests for the rule and the suggestions
    (allow, narrow_allow, deny, review) with the change `Draft this change` would make."""
    end = to or datetime.now(UTC)
    start = from_ or end - timedelta(days=DEFAULT_DAYS)
    if start >= end:
        raise HTTPException(422, "from must be before to")
    if end - start > timedelta(days=MAX_DAYS):
        raise HTTPException(422, f"the period is longer than {MAX_DAYS} days")
    node_id = node or principal.tenant_id
    row = session.scalar(select(Node).where(Node.tenant_id == principal.tenant_id, Node.key == node_id))
    if row is None:
        raise HTTPException(404, "no such node")
    try:
        scopes = kpis.kpi_scopes(
            principal.scopes(Permission.KPI_READ), node_paths(session, principal.tenant_id)[row.id]
        )
    except kpis.OutOfScope as exc:
        raise HTTPException(403, str(exc)) from exc
    store = kpis.require_store(telemetry, settings)
    try:
        body = asks_report.report(store, session, principal.tenant_id, scopes, start, end, harness)
    except StoreUnavailable as exc:
        raise kpis.store_unavailable(exc, principal.tenant_id) from exc
    if format == "csv":
        filename = f"asks-{node_id}-{start:%Y%m%d}-{end:%Y%m%d}.csv"
        return Response(
            asks_report.to_csv(body["rows"]),
            media_type="text/csv",
            headers={"content-disposition": f'attachment; filename="{filename}"'},
        )
    return {
        "node": node_id,
        "scopes": [".".join(s) for s in scopes],
        "from": start.isoformat(),
        "to": end.isoformat(),
        "harness": harness,
    } | body


class AskDraft(BaseModel):
    kind: Literal["allow", "deny"] = Field(description="the suggestion: allow (a policy exception) or deny")
    policy_ids: list[str] = Field(max_length=20, description="the ask's rule, as the report gives it")
    command_shape: str = Field(min_length=1, max_length=200, description="the recorded command shape")
    tool_name: str = Field(default="Bash", max_length=128, description="the tool the shape belongs to")
    node: str = Field(min_length=1, max_length=64, description="the node the change goes on")
    command: str | None = Field(
        default=None,
        max_length=200,
        description="allow only: a narrower command than the shape's, e.g. 'gh api'",
    )


@router.post("/asks/draft", status_code=201)
def draft_from_ask(
    body: AskDraft, principal: Editor, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Draft this change: a config draft from the live version with the suggestion's change on `node` (a
    policy exception for an allow, a permission deny rule for a deny), and the policy tests on the recorded
    shape, the draft next to live. Nothing is live: the draft follows the normal approval and publish."""
    check(principal, Permission.CONFIG_EDIT, (principal.tenant_id,))
    draft, change, tests = asks_report.make_draft(
        session,
        principal,
        kind=body.kind,
        policies=body.policy_ids,
        command_shape=body.command_shape,
        tool_name=body.tool_name,
        node=body.node,
        command=body.command,
    )
    return {"draft": draft_json(session, settings, draft), "change": change, "tests": tests}
