"""The public status page and the operators' incidents (TEMPA-131).

- `GET /v1/status`: public, no sign-in: each component's status (the API's from `/readyz`'s checks, every
  component also from the open incidents that name it), the overall status and the incidents of the last
  week. Cached per replica for 15 seconds (`incidents.PublicStatusCache`): a crowd costs one read per
  interval.
- `/v1/operator/incidents...`: the installation's operators only (403 for everyone else), every change audited
  in the home tenant: list, open an incident, post an update (a resolve is an update with status `resolved`),
  and draft the customer e-mail to the tenant admins. Draft, don't send: nothing is mailed.

Process: docs/operations/incidents.md.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from tempa_api import audit
from tempa_api.auth.deps import OperatorDep
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Incident
from tempa_api.routes.health import readiness
from tempa_api.services import incidents
from tempa_api.services.incidents import IncidentError, IncidentUpdate, NewIncident, PublicStatusCache
from tempa_api.tenancy import home_tenant

router = APIRouter(tags=["status"])
operator_router = APIRouter(prefix="/v1/operator", tags=["operator"])


def status_cache(request: Request) -> PublicStatusCache:
    cache: PublicStatusCache = request.app.state.public_status
    return cache


@router.get("/v1/status")
def public_status(request: Request, session: SessionDep) -> dict[str, Any]:
    """The installation's status for everyone, no sign-in needed: components, overall status, incidents of
    the last week (what operators wrote for customers, never who)."""

    def compute() -> dict[str, Any]:
        at = incidents.now()
        live: dict[str, incidents.ComponentStatus] = {}
        if readiness(session)["database"] != "ok":
            live["api"] = "outage"
        try:
            shown = incidents.shown_incidents(session, at)
        except SQLAlchemyError:
            session.rollback()
            shown, live["api"] = [], "outage"
        return incidents.status_page(live, shown, at)

    return status_cache(request).get(compute)


# --- operators ----------------------------------------------------------------------------------------------


def _http(exc: IncidentError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


def _details(incident: Incident) -> dict[str, Any]:
    return {
        "title": incident.title,
        "severity": incident.severity,
        "status": incident.status,
        "components": list(incident.components),
    }


@operator_router.get("/incidents")
def list_incidents(_: OperatorDep, session: SessionDep) -> dict[str, Any]:
    """The 50 newest incidents, open and resolved, newest first."""
    return {
        "incidents": [incidents.incident_json(i) for i in incidents.list_incidents(session)],
        "components": dict(incidents.COMPONENTS),
    }


@operator_router.post("/incidents", status_code=201)
def create_incident(
    body: NewIncident, operator: OperatorDep, session: SessionDep, settings: SettingsDep, request: Request
) -> dict[str, Any]:
    """Open an incident on the public status page with its first update. Audited as `incident.create`."""
    incident = incidents.create_incident(session, body, operator.actor)
    audit.record(
        session,
        tenant_id=home_tenant(settings),
        actor=operator.actor,
        action=audit.Action.INCIDENT_CREATE,
        target=str(incident.id),
        details=_details(incident),
    )
    session.commit()
    status_cache(request).forget()
    return incidents.incident_json(incident)


@operator_router.post("/incidents/{incident_id}/updates")
def update_incident(
    incident_id: uuid.UUID,
    body: IncidentUpdate,
    operator: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    request: Request,
) -> dict[str, Any]:
    """Post a public update; `status`, `severity`, `components` and `title` change with it when given. Status
    `resolved` resolves it (no updates after that: 409). Audited as `incident.update`."""
    try:
        incident = incidents.update_incident(session, incident_id, body)
    except IncidentError as exc:
        raise _http(exc) from exc
    audit.record(
        session,
        tenant_id=home_tenant(settings),
        actor=operator.actor,
        action=audit.Action.INCIDENT_UPDATE,
        target=str(incident.id),
        details=_details(incident),
    )
    session.commit()
    status_cache(request).forget()
    return incidents.incident_json(incident)


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenants: list[Annotated[str, Field(min_length=1, max_length=64)]] | None = Field(
        default=None, max_length=500
    )
    """Only these tenants' admins; default every active tenant's."""


@operator_router.post("/incidents/{incident_id}/notification-draft")
def draft_notification(
    incident_id: uuid.UUID,
    operator: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    body: Annotated[DraftRequest | None, Body()] = None,
) -> dict[str, Any]:
    """The customer e-mail for the incident's current state, to the platform owners of every active tenant
    (or of `tenants`) in BCC. Drafted only: tempa-api never sends it; an operator does, from their own
    mailbox. Audited as `incident.notification_draft` (the number of recipients, not their addresses)."""
    try:
        incident = incidents.get_incident(session, incident_id)
    except IncidentError as exc:
        raise _http(exc) from exc
    recipients = incidents.tenant_admins(session, body.tenants if body else None)
    draft = incidents.notification_draft(
        incident, recipients, f"{settings.web_url.rstrip('/')}/status", operator.actor
    )
    audit.record(
        session,
        tenant_id=home_tenant(settings),
        actor=operator.actor,
        action=audit.Action.INCIDENT_NOTIFICATION_DRAFT,
        target=str(incident.id),
        details={"status": incident.status, "recipients": len(recipients), "sent": False},
    )
    session.commit()
    return draft
