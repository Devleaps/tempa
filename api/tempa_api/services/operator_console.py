"""The operator console (TEMPA-057): tenants at a glance, operator-only settings, a support view, health.

Builds on the tenant lifecycle (`services/lifecycle.py`, TEMPA-055) and serves `/v1/operator/...`
(`routes/operator.py`) for the installation's operators only.

- **Overview**: per tenant its counts (users, devices active in the last 30 days, nodes), the live config
  version and its age, the newest config version (the last sync's result as Postgres knows it), this
  replica's config sync loop and rate limit refusals. Read in one reviewed system context, as aggregates.
- **Operator settings**: the platform keys a tenant cannot change itself (`OPERATOR_KEYS`): its Entra
  directories (unclaimed by any other tenant, as at create) and its rate limit overrides (known names only).
  Audited in the tenant and the operator's home tenant.
- **Support view**: one tenant's tree, a node's effective profile, a fleet summary and its recent audit
  entries, read through a session of its own that is **bound to that tenant** (row-level security scopes
  every read to it, as for the export) and read-only after the access is audited in both tenants. There is no
  login-as-user: the operator sees what the tenant's platform owner would, never acts as anyone.
- **Health**: what an operator checks first; see `health`.
"""

from collections import Counter
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from alembic.script import ScriptDirectory
from sqlalchemy import Connection, event, func, select, text, true
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, SessionTransaction

import tempa_api
from tempa_api import audit, providers
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import AuditLog, ConfigVersion, Device, Node, Tenant, User
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.ratelimit import RateLimiter, default_per_minute
from tempa_api.services import lifecycle, tenant_list, tenant_settings
from tempa_api.services.devices import group_logins
from tempa_api.services.lifecycle import TENANT_ID, Conflict, NotFound
from tempa_api.services.sync_status import REPLICA, SyncTracker
from tempa_api.services.tenant_list import BilledTo
from tempa_api.services.tenant_settings import LIMIT_KEYS, Change, OperatorSettingsPatch, stored_platform
from tempa_api.services.tenant_status import DELETING
from tempa_api.tenancy import home_tenant, pinned_tenant

ACTIVE_DAYS = 30
"""A device counts as active when it sent a heartbeat in this many days."""
SUPPORT_AUDIT_ENTRIES = 50
MIGRATIONS = Path(tempa_api.__file__).resolve().parents[1] / "migrations"


def now() -> datetime:
    return datetime.now(UTC)


# --- overview -----------------------------------------------------------------------------------------------


def _by_tenant(rows: Any) -> dict[str, Any]:
    return {tenant: value for tenant, value in rows}


def overview(
    session: Session, tenant_id: str | None = None, *, among: Collection[str] | None = None
) -> dict[str, dict[str, Any]]:
    """Counts and config state per tenant (or of one, or of those `among`), as aggregates: no person's
    data."""
    cutoff = now() - timedelta(days=ACTIVE_DAYS)

    def only(column: Any) -> Any:
        if tenant_id is not None:
            return column == tenant_id
        return column.in_(list(among)) if among is not None else true()

    with system_context(session, "operator: tenant overview"):
        users = _by_tenant(
            session.execute(
                select(User.tenant_id, func.count()).where(only(User.tenant_id)).group_by(User.tenant_id)
            )
        )
        nodes = _by_tenant(
            session.execute(
                select(Node.tenant_id, func.count()).where(only(Node.tenant_id)).group_by(Node.tenant_id)
            )
        )
        logins = session.execute(
            select(Device, User.tenant_id)
            .join(User, Device.user_id == User.id)
            .where(only(User.tenant_id), Device.revoked_at.is_(None), Device.last_seen_at >= cutoff)
        ).all()
        tenant_of = {login.user_id: tenant for login, tenant in logins}
        devices = Counter(tenant_of[d.current.user_id] for d in group_logins(login for login, _ in logins))
        live = {
            row.id: row
            for row in session.execute(
                select(Tenant.id, ConfigVersion.source_ref, ConfigVersion.published_at)
                .join(ConfigVersion, Tenant.live_config_version_id == ConfigVersion.id)
                .where(only(Tenant.id))
            )
        }
        latest = {
            row.tenant_id: row
            for row in session.execute(
                select(
                    ConfigVersion.tenant_id,
                    ConfigVersion.source_ref,
                    ConfigVersion.status,
                    ConfigVersion.created_at,
                    func.jsonb_array_length(ConfigVersion.errors).label("errors"),
                )
                .where(only(ConfigVersion.tenant_id))
                .ext(distinct_on(ConfigVersion.tenant_id))
                .order_by(ConfigVersion.tenant_id, ConfigVersion.created_at.desc())
            )
        }
    at = now()
    result: dict[str, dict[str, Any]] = {}
    for tenant in set(users) | set(nodes) | set(devices) | set(live) | set(latest):
        live_row, latest_row = live.get(tenant), latest.get(tenant)
        result[tenant] = {
            "counts": {
                "users": users.get(tenant, 0),
                "devices_active_30d": devices.get(tenant, 0),
                "nodes": nodes.get(tenant, 0),
            },
            "live_config": {
                "sha": live_row.source_ref,
                "published_at": live_row.published_at.isoformat() if live_row.published_at else None,
                "age_seconds": int((at - live_row.published_at).total_seconds())
                if live_row.published_at
                else None,
            }
            if live_row
            else None,
            "latest_config": {
                "sha": latest_row.source_ref,
                "status": latest_row.status,
                "created_at": latest_row.created_at.isoformat() if latest_row.created_at else None,
                "errors": latest_row.errors or 0,
            }
            if latest_row
            else None,
        }
    return result


# --- the tenant list (TEMPA-253): searched, filtered, sorted and paged on the server ------------------------


@dataclass(frozen=True)
class TenantQuery:
    """`GET /v1/operator/tenants`: `q` is part of the id or the name (case-insensitive, taken literally);
    `partner` the partner whose clients to list."""

    q: str | None = None
    status: Literal["active", "suspended", "deleting"] | None = None
    kind: Literal["standard", "partner"] | None = None
    partner: str | None = None
    billed_to: BilledTo | None = None
    sort: tenant_list.TenantSort = "name"
    order: tenant_list.Order = "asc"
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True)
class TenantPage:
    tenants: list[Tenant]
    total: int
    """Every tenant that matches, counted on the server."""
    owners: dict[str, tenant_list.OwnerState]
    """Per tenant on the page: whether it has a platform owner of its own (a state, never who)."""


def _tenant_conditions(query: TenantQuery) -> list[Any]:
    where: list[Any] = tenant_list.matching(query.q)
    if query.status is not None:
        where.append(Tenant.status == query.status)
    if query.kind is not None:
        where.append(func.coalesce(Tenant.kind, "standard") == query.kind)
    if query.partner is not None:
        where.append(Tenant.partner_id == query.partner)
    if query.billed_to is not None:
        where.append(Tenant.billed_to == query.billed_to)
    return where


def tenant_page(session: Session, query: TenantQuery) -> TenantPage:
    """One page of the installation's tenants that match `query`, in its order (ties by id), with the count
    of every match and each tenant's owner state. Operators only, in a reviewed system context."""
    where = _tenant_conditions(query)
    with system_context(session, "operator: a page of tenants"):
        total = session.scalar(select(func.count()).select_from(Tenant).where(*where)) or 0
        tenants = list(
            session.scalars(
                select(Tenant)
                .where(*where)
                .order_by(*tenant_list.ordering(query.sort, query.order))
                .offset(query.offset)
                .limit(query.limit)
            )
        )
        owners = tenant_list.owner_states(session, [t.id for t in tenants])
    return TenantPage(tenants, total, owners)


EMPTY = {
    "counts": {"users": 0, "devices_active_30d": 0, "nodes": 0},
    "live_config": None,
    "latest_config": None,
}


def tenant_summary(
    tenant: Tenant,
    settings: Settings,
    facts: Mapping[str, Any] | None,
    limiter: RateLimiter,
    tracker: SyncTracker,
) -> dict[str, Any]:
    """A tenant in the operator's list: the lifecycle view plus counts, config, sync and rate limits."""
    return (
        lifecycle.tenant_json(tenant, settings)
        | dict(facts or EMPTY)
        | {
            "config_sync": tracker.of(tenant.id),
            "rate_limits": limiter.refusals_json(tenant.id),
        }
        # What a module adds: the cloud module's plan that applies (TEMPA-071).
        | providers.active().extras.operator_tenant(settings, tenant)
    )


def tenant_detail(
    tenant: Tenant,
    settings: Settings,
    facts: Mapping[str, Any] | None,
    limiter: RateLimiter,
    tracker: SyncTracker,
) -> dict[str, Any]:
    """One tenant for operators: the summary plus its operator settings and every limit as it applies."""
    stored = stored_platform(tenant.platform_settings)
    overrides: dict[str, int] = {str(key): value for key, value in (stored.limits or {}).items()}
    limits = []
    for key in LIMIT_KEYS:
        name = key.removesuffix("_per_minute")
        default = (
            settings.telemetry_ingest_per_minute if name == "ingest" else default_per_minute(settings, name)
        )
        limits.append({"key": key, "default": default, "override": overrides.get(key)})
    return tenant_summary(tenant, settings, facts, limiter, tracker) | {
        "operator_settings": {
            "entra_tenant_ids": sorted(stored.entra_tenant_ids or []),
            "limits": dict(overrides),
        },
        "limits": limits,
        # A single-tenant installation (TEMPA-322): no partner relationships, so tempa-web hides them.
        "dedicated": pinned_tenant(settings) is not None,
    }


# --- operator settings --------------------------------------------------------------------------------------


def update_operator_settings(
    session: Session, settings: Settings, tenant_id: str, patch: OperatorSettingsPatch, operator: str
) -> tuple[Tenant, Change]:
    """Change a tenant's operator keys (`patch` is tri-state), audited in the tenant and the operator's home
    tenant. Directories must not belong to another tenant (409). Commits."""
    home = home_tenant(settings)
    with system_context(session, "operator: change a tenant's operator settings"):
        tenant = session.get(Tenant, tenant_id)
        if tenant is None:
            raise NotFound(f"no tenant {tenant_id!r}")
        if tenant.status == DELETING:
            raise Conflict(f"tenant {tenant_id!r} is being deleted; finish the delete")
        if patch.entra_tenant_ids:
            lifecycle.refuse_claimed(session, settings, set(patch.entra_tenant_ids), for_tenant=tenant_id)
        new, change = tenant_settings.apply_patch(tenant.platform_settings or {}, patch)
        if not change:
            return tenant, change
        tenant.platform_settings = new  # a new dict, so SQLAlchemy sees the JSONB change
        values = {key: new.get(key) for key in (*change.set, *change.cleared)}
        details = {"set": list(change.set), "cleared": list(change.cleared), "values": values}
        audit.record(
            session,
            tenant_id=tenant_id,
            actor=operator,
            action=audit.Action.TENANT_OPERATOR_SETTINGS,
            target=tenant_id,
            details=details | {"by_operator": True},
        )
    audit.record(
        session,
        tenant_id=home,
        actor=operator,
        action=audit.Action.TENANT_OPERATOR_SETTINGS,
        target=tenant_id,
        details=details,
    )
    session.commit()
    return tenant, change


# --- support view -------------------------------------------------------------------------------------------

_READ_ONLY = "tempa.support.read_only"


def _read_only(session: Session, transaction: SessionTransaction, connection: Connection) -> None:
    if session.info.get(_READ_ONLY) and connection.dialect.name == "postgresql":
        connection.exec_driver_sql("SET TRANSACTION READ ONLY")


@contextmanager
def support_session(
    settings: Settings, home_session: Session, tenant_id: str, operator: str, view: Mapping[str, Any]
) -> Iterator[Session]:
    """A session for one support read of `tenant_id`: bound to that tenant (row-level security shows it
    nothing else), the access audited in the tenant and in the operator's home tenant (through
    `home_session`, the operator's own request session), then read-only (`SET TRANSACTION READ ONLY` on every
    later transaction, so a mistake in a view cannot write)."""
    if not TENANT_ID.match(tenant_id):
        raise NotFound(f"no tenant {tenant_id!r}")
    with Session(get_engine(settings), expire_on_commit=False) as session:
        event.listen(session, "after_begin", _read_only)
        bind_tenant(session, tenant_id)
        if session.get(Tenant, tenant_id) is None:
            raise NotFound(f"no tenant {tenant_id!r}")
        audit.record(
            session,
            tenant_id=tenant_id,
            actor=operator,
            action=audit.Action.TENANT_SUPPORT_VIEW,
            target=tenant_id,
            details=dict(view) | {"by_operator": True},
        )
        session.commit()
        audit.record(
            home_session,
            tenant_id=home_tenant(settings),
            actor=operator,
            action=audit.Action.TENANT_SUPPORT_VIEW,
            target=tenant_id,
            details=dict(view),
        )
        home_session.commit()
        session.info[_READ_ONLY] = True
        yield session


def fleet_summary(session: Session, settings: Settings, tenant_id: str) -> dict[str, Any]:
    """The tenant's devices as counts (no person, no device name): active, stale, revoked, versions."""
    at = now()
    stale_after = timedelta(seconds=settings.device_stale_after_seconds)
    active_after = at - timedelta(days=ACTIVE_DAYS)
    logins = session.scalars(
        select(Device).join(User, Device.user_id == User.id).where(User.tenant_id == tenant_id)
    )
    # A device counts once, by its last seen login; as revoked when none of its logins is left.
    rows = [device.current for device in group_logins(logins)]
    current = [r for r in rows if r.revoked_at is None]
    return {
        "devices": len(current),
        "revoked": len(rows) - len(current),
        "active_30d": sum(1 for r in current if r.last_seen_at and r.last_seen_at >= active_after),
        "stale": sum(1 for r in current if r.last_seen_at is None or at - r.last_seen_at > stale_after),
        "cli_versions": dict(Counter(r.cli_version or "unknown" for r in current).most_common()),
        "harnesses": dict(Counter(r.harness or "unknown" for r in current).most_common()),
        "latest_cli_version": settings.latest_cli_version,
    }


def config_versions(session: Session, tenant_id: str, limit: int = 5) -> list[dict[str, Any]]:
    versions = session.scalars(
        select(ConfigVersion)
        .where(ConfigVersion.tenant_id == tenant_id)
        .order_by(ConfigVersion.created_at.desc())
        .limit(limit)
    )
    return [
        {
            "sha": v.source_ref,
            "source": v.source,
            "status": v.status,
            "errors": v.errors,
            "created_at": v.created_at.isoformat() if v.created_at else None,
            "published_at": v.published_at.isoformat() if v.published_at else None,
        }
        for v in versions
    ]


def recent_audit(session: Session, tenant_id: str, limit: int = SUPPORT_AUDIT_ENTRIES) -> list[AuditLog]:
    return list(
        session.scalars(
            select(AuditLog).where(AuditLog.tenant_id == tenant_id).order_by(AuditLog.id.desc()).limit(limit)
        )
    )


# --- health -------------------------------------------------------------------------------------------------


def migration_state(session: Session) -> dict[str, Any]:
    """The database's migration revision and the newest one this release knows."""
    try:
        current = session.scalar(text("SELECT version_num FROM alembic_version"))
    except SQLAlchemyError:
        session.rollback()
        current = None
    try:
        heads = sorted(ScriptDirectory(str(MIGRATIONS)).get_heads())
    except Exception:  # the migrations are not next to the package (an unusual install)
        heads = []
    expected = heads[0] if len(heads) == 1 else None
    return {
        "current": current,
        "expected": expected,
        "up_to_date": current is not None and current == expected,
    }


def _source_name(source: tenant_settings.AnySourceSettings) -> str:
    return source.repo if isinstance(source, tenant_settings.ConfigSourceSettings) else source.host


def config_sync(session: Session, settings: Settings, tracker: SyncTracker) -> dict[str, Any]:
    """The config sync loop per tenant with a config source, as this replica saw it."""
    sources = tenant_settings.config_sources(session, settings)
    tenants = sorted(set(sources) | set(tracker.tenants()))
    return {
        "replica": REPLICA,
        # The loop always runs since TEMPA-079 (tenants' own credentials, git sources).
        "enabled": True,
        "tenants": [
            {
                "tenant": tenant,
                "kind": sources[tenant].kind if tenant in sources else None,
                # A github source's owner/name, a git source's host (the URL's path stays with the tenant).
                "repo": _source_name(sources[tenant]) if tenant in sources else None,
                "interval_seconds": sources[tenant].sync_interval_seconds if tenant in sources else None,
            }
            | (tracker.of(tenant) or {"last_run": None, "last_error": None})
            for tenant in tenants
        ],
    }
