"""GET /v1/overview: what needs the caller's attention, per role, counted in the caller's part of the tree.

Each section is there only for the roles that act on it: the team numbers and the devices for team leads,
node admins and platform owners; the join requests for node admins and platform owners; the audit log's
last 7 days and its chain check for auditors and platform owners; each active module's own section under its
id (the evidence module's report readiness, TEMPA-288, TEMPA-324). Every count comes from the same function as
the page a tile links to (the KPIs, Fleet, People, the audit log), over the same scopes, so the tile's number
is the number of rows there. Team is the lowest grain: nothing here names a developer.
"""

import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api import kpis
from tempa_api.auth.deps import PrincipalDep
from tempa_api.auth.principal import Path, Permission, Principal, is_within
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import AuditLog, Node
from tempa_api.modules import OverviewContext
from tempa_api.modules.loader import installed
from tempa_api.routes.audit import EntryFilters, entry_conditions, range_check
from tempa_api.routes.fleet import fleet_devices
from tempa_api.routes.kpis import TelemetryStoreDep
from tempa_api.services import domains, exception_requests
from tempa_api.services.config import live_version
from tempa_api.services.tree import node_paths
from tempa_api.telemetry_store import StoreUnavailable, TelemetryStore

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["overview"])

TEAM_ROLES = frozenset({"team_lead", "node_admin", "platform_owner"})
"""Who acts on a team's adoption, decisions and devices."""
ADMIN_ROLES = frozenset({"node_admin", "platform_owner"})
"""Who decides join requests and revokes devices."""
AUDIT_ROLES = frozenset({"auditor", "platform_owner"})
"""Who reads the audit log as their job."""


@dataclass(frozen=True)
class Sections:
    """What the overview holds for a caller: each a role that acts on it and the permission it reads with."""

    team: bool
    devices: bool
    join_requests: bool
    audit: bool

    def any(self) -> bool:
        return self.team or self.devices or self.join_requests or self.audit


def scoped(principal: Principal, permission: Permission, node: Path | None) -> list[Path]:
    """The caller's scopes for the permission; with a node, its whole subtree when the caller holds the
    permission there, else none (a node above the caller's scope is never counted in part)."""
    scopes = principal.scopes(permission)
    if node is None:
        return scopes
    return [node] if any(is_within(node, s) for s in scopes) else []


def _acts(
    principal: Principal, roles: frozenset[str], permission: Permission, node: Path | None = None
) -> bool:
    return any(b.role in roles for b in principal.bindings) and bool(scoped(principal, permission, node))


def sections_for(principal: Principal, node: Path | None = None) -> Sections:
    """The sections of the overview for this caller's roles. A device token keeps what it may read; the join
    requests need `member.write`, which a device token never gets. With a node (the team hub), only the
    sections counted per node, over its subtree."""
    if node is not None:
        return Sections(
            team=_acts(principal, TEAM_ROLES, Permission.KPI_READ, node),
            devices=_acts(principal, TEAM_ROLES, Permission.DEVICE_READ, node),
            join_requests=False,
            audit=False,
        )
    return Sections(
        team=_acts(principal, TEAM_ROLES, Permission.KPI_READ),
        devices=_acts(principal, TEAM_ROLES, Permission.DEVICE_READ),
        join_requests=_acts(principal, ADMIN_ROLES, Permission.MEMBER_WRITE),
        audit=_acts(principal, AUDIT_ROLES, Permission.AUDIT_READ),
    )


@dataclass(frozen=True)
class Period:
    """Days, both ends included, in UTC as the dashboard's presets count them."""

    start: date
    end: date

    def span(self) -> tuple[datetime, datetime]:
        return (
            datetime.combine(self.start, time(), UTC),
            datetime.combine(self.end + timedelta(days=1), time(), UTC),
        )

    def json(self) -> dict[str, str]:
        return {"from": self.start.isoformat(), "to": self.end.isoformat()}


def this_week(today: date) -> Period:
    """Monday to today: the dashboard's "This week"."""
    return Period(today - timedelta(days=today.weekday()), today)


def last_days(today: date, days: int) -> tuple[Period, Period]:
    """The last `days` days up to today, and the same number of days before them ("Last 7 days" and the
    period the dashboard compares it with)."""
    current = Period(today - timedelta(days=days - 1), today)
    previous = Period(current.start - timedelta(days=days), current.start - timedelta(days=1))
    return current, previous


def rate(part: float, whole: float) -> float | None:
    return round(part / whole, 4) if whole else None


def decision_counts(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    rows = list(rows)
    decisions = sum(r["decisions"] for r in rows)
    deny = sum(r["decisions"] for r in rows if r["decision"] == "deny")
    return {"decisions": decisions, "deny": deny, "deny_rate": rate(deny, decisions)}


def telemetry(
    store: TelemetryStore,
    tenant: str,
    scopes: list[Path],
    known: dict[str, int],
    today: date,
) -> dict[str, Any]:
    """Active developers this week, and Tempa's denials in the last 7 days against the 7 before; per team."""
    week = this_week(today)
    current, previous = last_days(today, 7)
    # Three independent queries at once: the page waits for the slowest instead of the sum. Each worker runs
    # in a copy of the request's context, so its queries land in the answer's Server-Timing (timing.py).
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="overview") as pool:
        active_f = pool.submit(
            copy_context().run, partial(kpis.active_use, store, known, tenant, scopes, *week.span())
        )
        now_f = pool.submit(
            copy_context().run, partial(kpis.policy_decisions, store, tenant, scopes, *current.span())
        )
        before_f = pool.submit(
            copy_context().run, partial(kpis.policy_decisions, store, tenant, scopes, *previous.span())
        )
        active, now, before = active_f.result(), now_f.result(), before_f.result()
    active_developers = sum(r["active_developers"] for r in active)
    developers = sum(known.values())
    return {
        "active": week.json()
        | {
            "active_developers": active_developers,
            "developers": developers,
            "rate": rate(active_developers, developers),
        },
        "denials": current.json()
        | decision_counts(now)
        | {"previous": previous.json() | decision_counts(before)},
    }


def team_section(
    session: Session,
    settings: Settings,
    principal: Principal,
    store: TelemetryStore | None,
    now: datetime,
    scopes: list[Path],
) -> dict[str, Any]:
    live = live_version(session, principal.tenant_id)
    rows = kpis.enrolment(
        session, settings, principal.tenant_id, scopes, live.source_ref if live else None, now
    )
    developers = sum(r["developers"] for r in rows)
    enrolled = sum(r["enrolled"] for r in rows)
    section: dict[str, Any] = {
        "scopes": [".".join(s) for s in scopes],
        "teams": len(rows),
        "enrolment": {"developers": developers, "enrolled": enrolled, "rate": rate(enrolled, developers)},
        "telemetry": None,
    }
    if store is None:
        return section
    known = {r["team"]: r["developers"] for r in rows}
    try:
        section["telemetry"] = telemetry(store, principal.tenant_id, scopes, known, now.date())
    except StoreUnavailable as exc:
        # The overview stays up without telemetry; the dashboard says why.
        log.warning("overview telemetry failed for tenant %s: %s", principal.tenant_id, type(exc).__name__)
    return section


def audit_section(session: Session, principal: Principal, today: date) -> dict[str, Any]:
    """The entries of the last 7 days in the caller's audit scope per action (the page groups them by area),
    counted with what `GET /v1/audit` filters on for the same days, and the chain check of their range."""
    period, _ = last_days(today, 7)
    start, end = period.span()
    where = entry_conditions(session, principal, EntryFilters(None, None, None, None, start, end))
    rows = session.execute(
        select(AuditLog.action, func.count(), func.min(AuditLog.id), func.max(AuditLog.id))
        .where(*where)
        .group_by(AuditLog.action)
        .order_by(AuditLog.action)
    ).all()
    actions = {action: count for action, count, _, _ in rows}
    chain = (
        range_check(session, principal, min(r[2] for r in rows), max(r[3] for r in rows)) if rows else None
    )
    return period.json() | {"total": sum(actions.values()), "actions": actions, "chain": chain}


def overview_reader(principal: PrincipalDep) -> Principal:
    """A person whose roles give the overview something to show; everyone else gets a 403 (fail closed)."""
    if principal.via == "config_token":
        raise HTTPException(403, "a config token has no overview; sign in as a person")
    if not sections_for(principal).any():
        raise HTTPException(403, "your roles have nothing on the overview")
    return principal


OverviewReader = Annotated[Principal, Depends(overview_reader)]


def node_path(session: Session, tenant_id: str, key: str) -> Path:
    found = session.scalar(select(Node.id).where(Node.tenant_id == tenant_id, Node.key == key))
    if found is None:
        raise HTTPException(404, "no such node")
    return node_paths(session, tenant_id)[found]


@router.get("/overview")
def get_overview(
    principal: OverviewReader,
    settings: SettingsDep,
    session: SessionDep,
    telemetry: TelemetryStoreDep,
    node: Annotated[
        str | None,
        Query(min_length=1, max_length=200, description="only this node's subtree: the team hub"),
    ] = None,
) -> dict[str, Any]:
    """What needs the caller's attention in their part of the tree, per role (team leads, node admins and
    platform owners): enrolment, active use this week and denials against the week before (`telemetry` is
    null without the telemetry store), stale and behind devices, pending join requests; for auditors and
    platform owners the audit entries of the last 7 days per action and their chain check; and each active
    module's own section under the module's id (the evidence module: for readers of the evidence report, its
    sections, the ones it could not fill now and the last time it was made). A section the caller's roles do
    not act on is null.

    With `node` (the team hub on tempa-web's node page): the team numbers, devices and exception requests of
    that node's subtree only, each when the caller holds its permission on the node itself; the tenant-wide
    sections are null. 404 for an unknown node, 403 when the caller's roles count nothing there."""
    path = node_path(session, principal.tenant_id, node) if node is not None else None
    sections = sections_for(principal, path)
    if path is not None and not sections.any():
        raise HTTPException(403, "your roles have nothing on the overview of this node")
    now = datetime.now(UTC)
    scopes = scoped(principal, Permission.DEVICE_READ, path)
    devices = fleet_devices(session, settings, principal, scopes) if sections.devices else []
    kpi_scopes = scoped(principal, Permission.KPI_READ, path)
    body: dict[str, Any] = {
        "today": now.date().isoformat(),
        "node": node,
        # The dashboard's numbers may be a minute old (the store's cache, per tenant).
        "team": team_section(
            session, settings, principal, telemetry.cached() if telemetry else None, now, kpi_scopes
        )
        if sections.team
        else None,
        "devices": {
            "stale": sum(1 for d in devices if d["stale"]),
            "behind": sum(1 for d in devices if d["config"] == "behind"),
            "can_revoke": bool(scoped(principal, Permission.DEVICE_REVOKE, path)),
        }
        if sections.devices
        else None,
        "join_requests": {"pending": len(domains.pending_requests(session, principal))}
        if sections.join_requests
        else None,
        # Exception requests waiting for the caller (TEMPA-278): approvers among the team roles.
        "exception_requests": {
            "open": exception_requests.open_count(
                session, principal, scoped(principal, Permission.CONFIG_APPROVE, path)
            )
        }
        if _acts(principal, TEAM_ROLES, Permission.CONFIG_APPROVE, path)
        else None,
        "audit": audit_section(session, principal, now.date()) if sections.audit else None,
        # The installation's licence for enterprise modules (TEMPA-323): its state, what it grants and the
        # notice from 30 days before it expires, for platform owners of the whole tenant; null where nothing
        # needs a licence.
        "licence": installed().licensing.owner_json()
        if path is None and principal.can(Permission.TENANT_SETTINGS, (principal.tenant_id,))
        else None,
    }
    # The active modules' sections (interface 1.4), tenant-wide only; a key the core has stays the core's.
    context = OverviewContext(session, settings, principal, telemetry is not None)
    for module in installed().running():
        if module.overview is not None and module.id not in body:
            body[module.id] = module.overview(context) if path is None else None
    return body
