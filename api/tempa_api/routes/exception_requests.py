"""My decisions and exception requests (TEMPA-278): a developer asks for an exception from one of their own
denied tool calls; an approver on their node makes a config draft from it or declines it.

| Route | Who |
|-------|-----|
| `GET /v1/me/decisions` | anyone signed in as a person: only their own denies and asks |
| `GET /v1/me/exception-requests` | the requester: their own requests with status, decline reason and draft |
| `POST /v1/exception-requests` | the requester, for their own decision only (404 for anyone else's) |
| `POST /v1/exception-requests/{id}/withdraw` | the requester, while it is open |
| `GET /v1/exception-requests` | approvers: the requests on nodes where they hold `config.approve` |
| `POST /v1/exception-requests/{id}/draft` | `config.approve` on the request's node and the draft's |
| `POST /v1/exception-requests/{id}/decline` | `config.approve` on the requester's node |

The logic is in `services/exception_requests.py`.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from tempa_api import kpis
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.fleet import PersonDep
from tempa_api.routes.kpis import TelemetryStoreDep
from tempa_api.services import exception_requests as service
from tempa_api.telemetry_store import StoreUnavailable

router = APIRouter(prefix="/v1", tags=["exceptions"])


@router.get("/me/decisions")
def my_decisions(
    principal: PersonDep,
    settings: SettingsDep,
    session: SessionDep,
    telemetry: TelemetryStoreDep,
    days: Annotated[int, Query(ge=1, le=90, description="how far back, in days")] = service.DECISIONS_DAYS,
) -> dict[str, Any]:
    """Your own recent denies and asks from Tempa's policies (at most 200, the newest first), each with
    why in words (`reason`), the policy's own reason the harness showed (`policy_reason`: only where the
    repo's profile turns on tool details, else null), whether an exception could waive it (`exception`) and
    your request for it, if any. Nobody else's."""
    store = kpis.require_store(telemetry, settings)
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    try:
        rows = service.own_decisions(store, settings, principal, start, end)
    except StoreUnavailable as exc:
        raise kpis.store_unavailable(exc, principal.tenant_id) from exc
    requests = service.requests_by_decision(session, principal, [r["id"] for r in rows])
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "decisions": [r | {"request": requests.get(r["id"])} for r in rows],
    }


@router.get("/me/exception-requests")
def my_exception_requests(principal: PersonDep, session: SessionDep) -> dict[str, Any]:
    """Your own exception requests, the newest first: status (open, drafted, declined, withdrawn), the
    decline reason and the draft made from it."""
    return {"requests": service.mine(session, principal)}


class NewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str = Field(
        min_length=1, max_length=64, description="the decision's id from GET /v1/me/decisions"
    )
    at: datetime = Field(description="the decision's time, as GET /v1/me/decisions gives it")
    reason: str = Field(min_length=1, max_length=service.MAX_REASON, description="why the call is legitimate")
    command: str | None = Field(
        default=None,
        max_length=200,
        description="the command to allow, exact or <prefix>:*; no secrets, no shell metacharacters",
    )


@router.post("/exception-requests", status_code=201)
def create_request(
    body: NewRequest,
    principal: PersonDep,
    settings: SettingsDep,
    session: SessionDep,
    telemetry: TelemetryStoreDep,
    response: Response,
) -> dict[str, Any]:
    """Ask for an exception from one of your own decisions. 201 with the new request, or 200 with your open
    request for the same rule and node. Audited `exception.request`."""
    store = kpis.require_store(telemetry, settings)
    try:
        request, created = service.create(
            session,
            settings,
            store,
            principal,
            decision=body.decision,
            at=body.at,
            reason=body.reason,
            command=body.command,
        )
    except StoreUnavailable as exc:
        raise kpis.store_unavailable(exc, principal.tenant_id) from exc
    if not created:
        response.status_code = 200
    return {"created": created, "request": service.request_json(session, request)}


@router.post("/exception-requests/{request_id}/withdraw")
def withdraw_request(request_id: str, principal: PersonDep, session: SessionDep) -> dict[str, Any]:
    """Take back your own open request. Audited `exception.withdraw`."""
    request = service.withdraw(session, principal, request_id)
    return {"request": service.request_json(session, request)}


@router.get("/exception-requests")
def list_requests(
    principal: PersonDep,
    session: SessionDep,
    status: Annotated[Literal["open", "all"], Query()] = "open",
) -> dict[str, Any]:
    """The exception requests you may decide (`config.approve` on the requester's node), the newest first, and
    `open`: how many are open. Empty when you approve config nowhere."""
    return service.inbox(session, principal, status)


class MakeDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node: str | None = Field(
        default=None, max_length=64, description="where the exception goes; default the requester's node"
    )
    command: str | None = Field(
        default=None, max_length=200, description="the command it allows; default the requester's proposal"
    )
    waives: list[str] | None = Field(
        default=None, max_length=20, description="the policies it waives; default the decision's policies"
    )


@router.post("/exception-requests/{request_id}/draft", status_code=201)
def draft_from_request(
    request_id: str, body: MakeDraft, principal: PersonDep, settings: SettingsDep, session: SessionDep
) -> dict[str, Any]:
    """Make a config draft with a policy exception from the request, linked to it. The draft then follows
    the normal approval and publish (you made it, so someone else approves it). Audited `exception.draft`
    and `config.draft_create`."""
    request, _draft = service.make_draft(
        session, principal, request_id, node=body.node, command=body.command, waives=body.waives
    )
    return {"request": service.request_json(session, request)}


class Decline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=service.MAX_REASON, description="shown to the requester")


@router.post("/exception-requests/{request_id}/decline")
def decline_request(
    request_id: str, body: Decline, principal: PersonDep, session: SessionDep
) -> dict[str, Any]:
    """Decline the request with a reason the requester sees. Audited `exception.decline`."""
    request = service.decline(session, principal, request_id, body.reason)
    return {"request": service.request_json(session, request)}
