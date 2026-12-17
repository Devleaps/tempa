"""The public status page and incidents (TEMPA-131).

- **Components** (`COMPONENTS`): what a customer sees. The API's own state comes from `/readyz`'s checks
  (`routes/health.readiness`); every component also takes the impact of the open incidents that name it.
- **Incidents**: posted and updated by the installation's operators only (`/v1/operator/incidents`), audited
  in the home tenant. `incidents` is a global, system-only table: every read and write runs in a reviewed
  system context. The public view (`public_incident`) has what operators wrote for customers, never who.
- **Customer notification**: draft, don't send. `notification_draft` writes the e-mail (subject, body, the
  tenant admins' addresses as BCC) for an operator to send from their own mailbox; tempa-api never mails it,
  whatever the mail transport. docs/operations/incidents.md is the process around it.
"""

import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from tempa_api.db.models import Incident, Member, Node, Tenant, User
from tempa_api.db.rls import system_context
from tempa_api.services.tenant_status import ACTIVE

ComponentStatus = Literal["operational", "degraded", "outage"]
Severity = Literal["sev1", "sev2", "sev3", "sev4"]
Status = Literal["investigating", "identified", "monitoring", "resolved"]

COMPONENTS: Mapping[str, str] = {
    "api": "API: profiles, policy decisions and sign-in",
    "web": "Admin console",
    "telemetry": "Telemetry and dashboards",
    "mcp": "MCP server and proxy",
}
"""What the status page lists, in order. `api` also follows `/readyz`."""

IMPACT: Mapping[str, ComponentStatus] = {
    "sev1": "outage",
    "sev2": "degraded",
    "sev3": "degraded",
    "sev4": "operational",
}
"""What an open incident of a severity does to the components it names (sev4: a notice only)."""

SEVERITY_LABELS: Mapping[str, str] = {
    "sev1": "SEV1, critical",
    "sev2": "SEV2, major",
    "sev3": "SEV3, minor",
    "sev4": "SEV4, notice",
}
STATUS_LABELS: Mapping[str, str] = {
    "investigating": "Investigating",
    "identified": "Identified",
    "monitoring": "Monitoring",
    "resolved": "Resolved",
}
RANK: Mapping[str, int] = {"operational": 0, "degraded": 1, "outage": 2}
RECENT = timedelta(days=7)
"""How long a resolved incident stays on the status page."""


class IncidentError(Exception):
    status = 400


class NotFound(IncidentError):
    status = 404


class Conflict(IncidentError):
    status = 409


def _known_components(value: list[str]) -> list[str]:
    unknown = sorted(set(value) - set(COMPONENTS))
    if unknown:
        raise ValueError(f"unknown components: {', '.join(unknown)} (known: {', '.join(COMPONENTS)})")
    return [c for c in COMPONENTS if c in value]


class NewIncident(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=200)
    severity: Severity
    components: list[str] = Field(min_length=1, max_length=len(COMPONENTS))
    message: str = Field(min_length=1, max_length=4000)
    """The first public update, for customers: what they notice and what we do."""
    status: Status = "investigating"
    started_at: datetime | None = None

    _components = field_validator("components")(_known_components)


class IncidentUpdate(BaseModel):
    """A new public update; status, severity, components and title change with it when given."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    status: Status | None = None
    severity: Severity | None = None
    components: list[str] | None = Field(default=None, min_length=1, max_length=len(COMPONENTS))
    title: str | None = Field(default=None, min_length=3, max_length=200)

    @field_validator("components")
    @classmethod
    def _components(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _known_components(value)


def now() -> datetime:
    return datetime.now(UTC)


# --- operators ----------------------------------------------------------------------------------------------


def list_incidents(session: Session, limit: int = 50) -> list[Incident]:
    with system_context(session, "operator: incidents"):
        return list(session.scalars(select(Incident).order_by(Incident.started_at.desc()).limit(limit)))


def get_incident(session: Session, incident_id: uuid.UUID) -> Incident:
    with system_context(session, "operator: incidents"):
        incident = session.get(Incident, incident_id)
    if incident is None:
        raise NotFound(f"no incident {incident_id}")
    return incident


def _update(at: datetime, status: str, message: str) -> dict[str, str]:
    return {"at": at.isoformat(), "status": status, "message": message}


def create_incident(session: Session, body: NewIncident, operator: str) -> Incident:
    """A new incident with its first update (flushed, not committed)."""
    at = now()
    started = body.started_at or at
    incident = Incident(
        title=body.title,
        severity=body.severity,
        status=body.status,
        components=body.components,
        updates=[_update(at, body.status, body.message)],
        started_at=started,
        resolved_at=at if body.status == "resolved" else None,
        created_by=operator,
    )
    with system_context(session, "operator: incidents"):
        session.add(incident)
    return incident


def update_incident(session: Session, incident_id: uuid.UUID, body: IncidentUpdate) -> Incident:
    """Add a public update (and change what it says). A resolved incident takes no more updates (409): post
    a new one. Flushed, not committed."""
    with system_context(session, "operator: incidents"):
        incident = session.get(Incident, incident_id)
        if incident is None:
            raise NotFound(f"no incident {incident_id}")
        if incident.status == "resolved":
            raise Conflict("the incident is resolved; post a new one")
        at = now()
        status = body.status or incident.status
        incident.status = status
        incident.severity = body.severity or incident.severity
        incident.components = body.components or incident.components
        incident.title = body.title or incident.title
        incident.updates = [
            *incident.updates,
            _update(at, status, body.message),
        ]  # a new list: a JSONB change
        incident.updated_at = at
        if status == "resolved":
            incident.resolved_at = at
    return incident


def incident_json(incident: Incident) -> dict[str, Any]:
    """For operators: the public view plus who opened it."""
    return public_incident(incident) | {"created_by": incident.created_by}


# --- the public status page ---------------------------------------------------------------------------------


def public_incident(incident: Incident) -> dict[str, Any]:
    return {
        "id": str(incident.id),
        "title": incident.title,
        "severity": incident.severity,
        "status": incident.status,
        "components": list(incident.components),
        "started_at": incident.started_at.isoformat(),
        "resolved_at": incident.resolved_at.isoformat() if incident.resolved_at else None,
        "updates": list(reversed(incident.updates)),  # newest first, as status pages show them
    }


def shown_incidents(session: Session, at: datetime) -> list[Incident]:
    """Open incidents, and the ones resolved in the last week."""
    with system_context(session, "public status: incidents"):
        return list(
            session.scalars(
                select(Incident)
                .where(or_(Incident.resolved_at.is_(None), Incident.resolved_at >= at - RECENT))
                .order_by(Incident.started_at.desc())
            )
        )


def worst(statuses: Sequence[ComponentStatus]) -> ComponentStatus:
    return max(statuses, key=lambda s: RANK[s], default="operational")


def status_page(
    live: Mapping[str, ComponentStatus], incidents: Sequence[Incident], at: datetime
) -> dict[str, Any]:
    """The public status: each component's status (the worst of its live check and the open incidents that
    name it), the overall status, and the incidents to show. Pure."""
    each: dict[str, ComponentStatus] = {}
    for key in COMPONENTS:
        impacts: list[ComponentStatus] = [live.get(key, "operational")]
        impacts += [IMPACT[i.severity] for i in incidents if i.status != "resolved" and key in i.components]
        each[key] = worst(impacts)
    return {
        "status": worst(list(each.values())),
        "components": [{"id": key, "name": COMPONENTS[key], "status": each[key]} for key in COMPONENTS],
        "incidents": [public_incident(i) for i in incidents],
        "updated_at": at.isoformat(),
    }


class PublicStatusCache:
    """The public status, computed at most every `ttl` seconds per replica: the page is public, so a crowd
    of readers costs one database read per interval. Operators' changes forget it at once (this replica)."""

    def __init__(self, ttl: float = 15.0) -> None:
        self.ttl = ttl
        self._value: dict[str, Any] | None = None
        self._at = 0.0
        self._lock = threading.Lock()

    def get(self, compute: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        with self._lock:
            if self._value is None or time.monotonic() - self._at > self.ttl:
                self._value, self._at = compute(), time.monotonic()
            return self._value

    def forget(self) -> None:
        with self._lock:
            self._value = None


# --- customer notification: drafted, never sent -------------------------------------------------------------


def tenant_admins(session: Session, tenants: Sequence[str] | None = None) -> list[str]:
    """The e-mail addresses of the platform owners of every active tenant (or of `tenants`), on the tenant
    node, deduplicated and sorted. Demo users are left out."""
    query = (
        select(User.email)
        .join(Member, Member.user_id == User.id)
        .join(Node, Node.id == Member.node_id)
        .join(Tenant, Tenant.id == User.tenant_id)
        .where(
            Member.role == "platform_owner",
            Member.source != "demo",
            Node.kind == "tenant",
            Node.tenant_id == User.tenant_id,
            Tenant.status == ACTIVE,
        )
        .distinct()
    )
    if tenants is not None:
        query = query.where(User.tenant_id.in_(list(tenants)))
    with system_context(session, "operator: incident notification recipients"):
        return sorted({e.strip().lower() for e in session.scalars(query) if e})


SUBJECTS: Mapping[str, str] = {
    "investigating": "[Tempa] Investigating: {title}",
    "identified": "[Tempa] Identified: {title}",
    "monitoring": "[Tempa] Fix in place, monitoring: {title}",
    "resolved": "[Tempa] Resolved: {title}",
}


def notification_draft(
    incident: Incident, recipients: Sequence[str], status_url: str, sender: str
) -> dict[str, Any]:
    """The customer e-mail for the incident's current state, from the templates in
    docs/operations/incidents.md. Pure; nothing is sent."""
    latest = str(incident.updates[-1]["message"]) if incident.updates else ""
    affected = ", ".join(COMPONENTS[c] for c in incident.components if c in COMPONENTS)
    lines = [
        "Hello,",
        "",
        f"{STATUS_LABELS[incident.status]}: {incident.title}.",
        "",
        latest,
        "",
        f"Affected: {affected}.",
        f"Severity: {SEVERITY_LABELS[incident.severity]}.",
        f"Started: {incident.started_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC.",
    ]
    if incident.resolved_at is not None:
        lines.append(f"Resolved: {incident.resolved_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC.")
    lines += [
        "",
        "Developers keep working while Tempa is unavailable: the CLI falls back to the last profile it synced"
        " and its offline rules.",
        "",
        f"Follow the status page for updates: {status_url}",
        "",
        "You receive this as a platform owner of a Tempa organisation. Reply to this e-mail with questions.",
        "",
        "The operators of this Tempa installation",
    ]
    return {
        "sent": False,
        "subject": SUBJECTS[incident.status].format(title=incident.title),
        "to": [sender],
        "bcc": list(recipients),
        "body": "\n".join(lines),
        "note": (
            "Drafted only: tempa-api never sends incident mail (draft, don't send; the installation has no "
            "SMTP for it). Send it from your own mailbox with the addresses in BCC, then record that it went "
            "out in the incident's next update."
        ),
    }
