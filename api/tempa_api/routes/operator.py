"""The installation operator's API (TEMPA-055, TEMPA-057): tenants, their lifecycle, operator settings, a
read-only support view and the installation's health, under `/v1/operator`.

Only the installation's operators get here (`TEMPA_OPERATORS`, signed in to the home tenant through its own
Entra directory, `tenancy.is_operator`); everyone else gets 403, a tenant's platform owner included. The
operator's request is bound to the home tenant; work on the target tenant runs in a reviewed system context
(`services/lifecycle.py`, `services/operator_console.py`), and the export and the support view read through a
session of their own bound to the target tenant.

Runbook: docs/operations.md, "Tenant lifecycle" and "Operator console".
"""

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tempa_api import audit, providers
from tempa_api.auth.deps import (
    OperatorDep,
    StepUpOperatorDep,
    tenant_action_allowed,
)
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep, get_engine
from tempa_api.db.models import Tenant
from tempa_api.db.rls import bind_tenant
from tempa_api.ratelimit import RateLimiterDep, TenantOverrides
from tempa_api.routes.audit import entry_json
from tempa_api.routes.health import db_role, rls_mode
from tempa_api.routes.nodes import tree_json
from tempa_api.routes.profile import effective_json, resolve_node_profile
from tempa_api.secret_store import kek_provider
from tempa_api.services import config_store, lifecycle, operator_search, tenant_list, tenant_restore
from tempa_api.services import operator_console as console
from tempa_api.services.lifecycle import LifecycleError, TelemetryWriter
from tempa_api.services.sync_status import REPLICA, TRACKER
from tempa_api.services.tenant_list import BilledTo
from tempa_api.services.tenant_settings import OperatorSettingsPatch
from tempa_api.services.tenant_status import ACTIVE, SUSPENDED, StatusCacheDep
from tempa_api.services.tenant_transfer import MAX_PASSPHRASE, MIN_PASSPHRASE, seal_secrets
from tempa_api.telemetry_store import stores
from tempa_api.tenancy import home_tenant, pinned_tenant

router = APIRouter(prefix="/v1/operator", tags=["operator"])


def may_suspend(settings: SettingsDep) -> None:
    tenant_action_allowed(settings, "suspend")


def may_delete(settings: SettingsDep) -> None:
    tenant_action_allowed(settings, "delete")


MaySuspend = Depends(may_suspend)
"""Suspending and reactivating a tenant: 404 where the tenant lifecycle has none (Community, TEMPA-321)."""
MayDelete = Depends(may_delete)
"""Deleting a tenant: 404 where the tenant lifecycle has none (Community, TEMPA-321)."""


def get_telemetry_writer(settings: SettingsDep) -> TelemetryWriter | None:
    """The telemetry store when it may delete a deleted tenant's telemetry, else None."""
    return stores.deleter(settings)


WriterDep = Annotated[TelemetryWriter | None, Depends(get_telemetry_writer)]


class Suspension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)
    """For operators: kept in the home tenant's audit log and on the tenant row, never shown to the tenant."""


def _http(exc: LifecycleError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


TelemetryProbe = Callable[[Settings], dict[str, Any]]


def get_telemetry_probe() -> TelemetryProbe:
    return stores.probe


TelemetryProbeDep = Annotated[TelemetryProbe, Depends(get_telemetry_probe)]


@router.get("/tenants")
def list_tenants(
    _: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    q: Annotated[str | None, Query(max_length=100, description="part of the tenant's id or name")] = None,
    status: Annotated[Literal["active", "suspended", "deleting"] | None, Query()] = None,
    kind: Annotated[Literal["standard", "partner"] | None, Query()] = None,
    partner: Annotated[
        str | None, Query(min_length=1, max_length=63, description="the partner whose clients to list")
    ] = None,
    billed_to: Annotated[BilledTo | None, Query(description="who pays: client or partner")] = None,
    sort: Annotated[tenant_list.TenantSort, Query()] = "name",
    order: Annotated[tenant_list.Order, Query()] = "asc",
    limit: Annotated[int, Query(ge=1, le=tenant_list.MAX_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """One page of the installation's tenants (TEMPA-253), searched (`q` in the id or name), filtered
    (`status`, `kind`, `partner`, `billed_to`), sorted (`sort`, `order`; ties by id) and paged (`limit`,
    `offset`) on the server; `total` counts every match and `next_offset` is the next page's offset (null on
    the last). Per tenant its status, counts (users, devices active in 30 days, nodes), live and newest
    config version, this replica's config sync and rate limit refusals, its partner, who pays and `owner`
    (whether it has a platform owner of its own: joined, invited, expired or none). With the cloud module
    (`TenantExtras`) also the plan that applies (TEMPA-071) per tenant, and `plans`, `default_plan` and
    `billing_enabled` for the create dialog."""
    query = console.TenantQuery(q, status, kind, partner, billed_to, sort, order, limit, offset)
    page = console.tenant_page(session, query)
    facts = console.overview(session, among=[t.id for t in page.tenants]) if page.tenants else {}
    return {
        "dedicated": pinned_tenant(settings) is not None,  # TEMPA-059: tempa-web hides "New tenant"
        "replica": REPLICA,
        "tenants": [
            console.tenant_summary(t, settings, facts.get(t.id), limiter, TRACKER)
            | {"owner": page.owners[t.id]}
            for t in page.tenants
        ],
        "total": page.total,
        "offset": offset,
        "limit": limit,
        "next_offset": tenant_list.next_offset(offset, len(page.tenants), page.total),
    } | providers.active().extras.operator_list(settings)


SearchQuery = Annotated[
    str,
    Query(description="part of a tenant's id or name, a person's e-mail address, or a device's name or id"),
]


@router.get("/search")
def search(
    q: SearchQuery, operator: OperatorDep, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """One search across every tenant (TEMPA-282): tenants by id or name, people by e-mail, devices by name or
    id (a prefix), at most 20 per kind (`truncated` when there were more), each with the tenant it belongs to.
    Audited `operator.search` in the home tenant with the query and the counts."""
    query = q.strip()
    if not operator_search.MIN_LENGTH <= len(query) <= operator_search.MAX_LENGTH:
        raise HTTPException(
            400,
            f"search for {operator_search.MIN_LENGTH} to {operator_search.MAX_LENGTH} characters",
        )
    found = operator_search.search(session, query)
    audit.record(
        session,
        tenant_id=home_tenant(settings),
        actor=operator.actor,
        action=audit.Action.OPERATOR_SEARCH,
        details={"query": query, "found": found.counts(), "truncated": found.truncated},
    )
    session.commit()
    return {"query": query} | found.json()


@router.get("/tenants/{tenant_id}")
def get_tenant(
    tenant_id: str, _: OperatorDep, session: SessionDep, settings: SettingsDep, limiter: RateLimiterDep
) -> dict[str, Any]:
    """One tenant: the list's fields plus its operator settings and every rate limit (default, override)."""
    try:
        tenant = lifecycle.get_tenant(session, tenant_id)
    except LifecycleError as exc:
        raise _http(exc) from exc
    facts = console.overview(session, tenant_id).get(tenant_id)
    return console.tenant_detail(tenant, settings, facts, limiter, TRACKER) | partner_facts(
        session, settings, tenant_id
    )


def partner_facts(session: Session, settings: Settings, tenant_id: str) -> dict[str, Any]:
    """A tenant's partner relationships for operators (TEMPA-168): its clients, and what a module adds (the
    cloud module's directory requests)."""
    clients = [t.id for t in lifecycle.list_tenants(session) if t.partner_id == tenant_id]
    return {"clients": clients} | providers.active().extras.operator_detail(session, settings, tenant_id)


@router.patch("/tenants/{tenant_id}/settings")
def update_operator_settings(
    tenant_id: str,
    body: OperatorSettingsPatch,
    operator: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    request: Request,
    limiter: RateLimiterDep,
) -> dict[str, Any]:
    """The operator-only platform keys: `entra_tenant_ids` (none may belong to another tenant) and `limits`
    (rate limit overrides by name, `<limit>_per_minute`). Per key: absent leaves it, null clears it, a value
    replaces it whole. Audited in the tenant and the home tenant."""
    try:
        tenant, change = console.update_operator_settings(session, settings, tenant_id, body, operator.actor)
    except LifecycleError as exc:
        raise _http(exc) from exc
    if "limits" in (*change.set, *change.cleared):
        overrides: TenantOverrides = request.app.state.tenant_overrides
        overrides.forget(tenant_id)  # this replica at once, the others within a minute
    facts = console.overview(session, tenant_id).get(tenant_id)
    return console.tenant_detail(tenant, settings, facts, limiter, TRACKER) | {
        "changed": {"set": list(change.set), "cleared": list(change.cleared)}
    }


@router.get("/tenants/{tenant_id}/support")
def tenant_support(
    tenant_id: str, operator: OperatorDep, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Read-only support view of one tenant, without signing in as anyone: its tree, recent config versions,
    a fleet summary (counts, no people) and its newest audit entries. Read through a session bound to the
    tenant; audited in the tenant and the home tenant."""
    try:
        with console.support_session(settings, session, tenant_id, operator.actor, {"view": "overview"}) as s:
            tenant = s.get(Tenant, tenant_id)
            assert tenant is not None
            return {
                "tenant": {"id": tenant.id, "name": tenant.name, "status": tenant.status},
                "tree": tree_json(s, tenant_id),
                "config_versions": console.config_versions(s, tenant_id),
                "fleet": console.fleet_summary(s, settings, tenant_id),
                "audit": [entry_json(row) for row in console.recent_audit(s, tenant_id)],
            }
    except LifecycleError as exc:
        raise _http(exc) from exc


@router.get("/tenants/{tenant_id}/support/nodes/{node_id}/effective")
def tenant_support_effective(
    tenant_id: str,
    node_id: str,
    operator: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    user: Annotated[str | None, Query(description="e-mail of a user, for their view of this node")] = None,
) -> dict[str, Any]:
    """The effective profile of one of the tenant's nodes (optionally as one of its users sees it), with the
    why: what the tenant's platform owner sees on the node's page. Read-only and audited, like the support
    view."""
    view = {"view": "effective_profile", "node": node_id} | ({"user": user} if user else {})
    try:
        with console.support_session(settings, session, tenant_id, operator.actor, view) as s:
            profile, model = resolve_node_profile(s, settings, tenant_id, node_id, user, authorize=_anywhere)
            return effective_json(node_id, profile, model)
    except LifecycleError as exc:
        raise _http(exc) from exc


def _anywhere(_: tuple[str, ...]) -> None:
    """The operator's support view sees the whole tenant (the session is bound to it)."""


@router.get("/health")
def installation_health(
    _: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    probe: TelemetryProbeDep,
    writer: WriterDep,
) -> dict[str, Any]:
    """The installation at a glance for operators: version, database (migration, row-level security), the
    telemetry store (`telemetry_store`: its kind and whether it answers; `clickhouse` is the same answer under
    its older name), the config sync loop per tenant, mail, the secret store, telemetry and rate limit
    refusals. Per-process facts (sync loop, refusals) are this replica's."""
    try:
        rls, role = rls_mode(session), db_role(session)
    except SQLAlchemyError:
        session.rollback()
        rls = role = "unknown"
    pending = len(lifecycle.telemetry_deletions(session, pending_only=True))
    store = probe(settings)
    return {
        "version": settings.version,
        "replica": REPLICA,
        "database": {"rls": rls, "db_role": role, "migration": console.migration_state(session)},
        "telemetry_store": {"kind": settings.telemetry_store_kind} | store,
        "clickhouse": {"configured": False, "reachable": None, "error": None}
        if settings.telemetry_store_kind == "postgres"
        else store,
        "config_sync": console.config_sync(session, settings, TRACKER),
        "mail": {"transport": settings.mail_transport, "configured": settings.mail_transport != "none"},
        # TODO(TEMPA-053): read whether the secret store's key encryption key is configured once it lands.
        "secret_store": {"kek_configured": None, "note": "the per-tenant secret store comes with TEMPA-053"},
        "telemetry": {
            "ingest_configured": bool(
                settings.telemetry_token_secret and settings.telemetry_pseudonym_secret
            ),
            "deletion_writer_configured": writer is not None,
            "pending_deletions": pending,
        },
        "operators": len([o for o in settings.operators if o.strip()]),
        "rate_limits": limiter.refusals_json(),
    }


def _set_status(
    tenant_id: str,
    status: str,
    operator: OperatorDep,
    session: Session,
    settings: Settings,
    statuses: StatusCacheDep,
    reason: str | None = None,
) -> dict[str, Any]:
    try:
        tenant = lifecycle.set_status(session, settings, tenant_id, status, operator.actor, reason)
    except LifecycleError as exc:
        raise _http(exc) from exc
    statuses.forget(tenant_id)  # this process's ingest follows at once, other replicas within 30 s
    return lifecycle.tenant_json(tenant, settings)


@router.post("/tenants/{tenant_id}/suspend", dependencies=[MaySuspend])
def suspend_tenant(
    tenant_id: str,
    operator: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    statuses: StatusCacheDep,
    body: Annotated[Suspension | None, Body()] = None,
) -> dict[str, Any]:
    reason = body.reason if body else None
    return _set_status(tenant_id, SUSPENDED, operator, session, settings, statuses, reason)


@router.post("/tenants/{tenant_id}/reactivate", dependencies=[MaySuspend])
def reactivate_tenant(
    tenant_id: str,
    operator: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    statuses: StatusCacheDep,
) -> dict[str, Any]:
    return _set_status(tenant_id, ACTIVE, operator, session, settings, statuses)


def export_response(settings: Settings, tenant_id: str, exported_by: str) -> StreamingResponse:
    """The tenant's export, streamed from a session of its own that is bound to the tenant (row-level
    security keeps every other tenant out of it), open only while the response streams."""

    def body() -> Iterator[bytes]:
        with Session(get_engine(settings)) as session:
            bind_tenant(session, tenant_id)
            yield from lifecycle.export_tenant(session, tenant_id, exported_by)

    day = datetime.now(UTC).strftime("%Y%m%d")
    return StreamingResponse(
        body(),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="tempa-export-{tenant_id}-{day}.json"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/tenants/{tenant_id}/export")
def export_tenant(
    tenant_id: str, operator: StepUpOperatorDep, session: SessionDep, settings: SettingsDep
) -> StreamingResponse:
    try:
        lifecycle.record_export(session, settings, tenant_id, operator.actor, operator=True)
    except LifecycleError as exc:
        raise _http(exc) from exc
    return export_response(settings, tenant_id, operator.actor)


class SecretsExport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passphrase: Annotated[str, Field(min_length=MIN_PASSPHRASE, max_length=MAX_PASSPHRASE)]


@router.post("/tenants/{tenant_id}/export/secrets")
def export_tenant_secrets(
    tenant_id: str,
    body: SecretsExport,
    operator: StepUpOperatorDep,
    session: SessionDep,
    settings: SettingsDep,
) -> JSONResponse:
    """The tenant's secrets for a move to another installation (TEMPA-337): their values, decrypted with this
    installation's KEK and sealed with the passphrase (`services/tenant_transfer.py`), next to the export.
    Audited with the secrets' names. 503 without a KEK, 404 for an unknown tenant."""
    kek = kek_provider(settings)
    if kek is None:
        raise HTTPException(
            503, "the secret store is not configured on this installation (TEMPA_SECRETS_KEK)"
        )
    with Session(get_engine(settings)) as tenant_session:
        bind_tenant(tenant_session, tenant_id)  # row-level security: this tenant's secrets only
        if tenant_session.get(Tenant, tenant_id) is None:
            raise HTTPException(404, f"no tenant {tenant_id!r}")
        try:
            document = seal_secrets(tenant_session, kek, tenant_id, body.passphrase)
        except LifecycleError as exc:
            raise _http(exc) from exc
        names = {"names": document["names"]}
        audit.record(
            tenant_session,
            tenant_id=tenant_id,
            actor=operator.actor,
            action=audit.Action.TENANT_EXPORT_SECRETS,
            target=tenant_id,
            details={"by_operator": True} | names,
        )
        tenant_session.commit()
    if home_tenant(settings) != tenant_id:
        audit.record(
            session,
            tenant_id=home_tenant(settings),
            actor=operator.actor,
            action=audit.Action.TENANT_EXPORT_SECRETS,
            target=tenant_id,
            details=names,
        )
        session.commit()
    day = datetime.now(UTC).strftime("%Y%m%d")
    return JSONResponse(
        document,
        headers={
            "Content-Disposition": f'attachment; filename="tempa-secrets-{tenant_id}-{day}.json"',
            "Cache-Control": "no-store",
        },
    )


class TenantImport(BaseModel):
    """An export of another installation (TEMPA-337), with its secrets file and passphrase when the secrets
    come along."""

    model_config = ConfigDict(extra="forbid")

    export: dict[str, Any]
    confirm: Annotated[str, Field(min_length=1, max_length=64)]
    """The export's tenant id again."""
    secrets: dict[str, Any] | None = None
    passphrase: Annotated[str | None, Field(min_length=MIN_PASSPHRASE, max_length=MAX_PASSPHRASE)] = None
    activate: bool = False
    """Active at once; else suspended for an operator to check (a dedicated installation: always active)."""


@router.post("/tenants/import", status_code=201)
def import_tenant(body: TenantImport, operator: StepUpOperatorDep, settings: SettingsDep) -> dict[str, Any]:
    """Import a tenant exported on another installation (TEMPA-337, `tenant_restore.import_tenant`): 400 for
    a document that is no export of this release, a wrong `confirm` or passphrase, or another tenant than a
    dedicated installation's; 409 when the tenant exists or a row clashes with another tenant's."""
    if body.export.get("tenant") != body.confirm:
        raise HTTPException(400, f"confirm must be the export's tenant id ({body.export.get('tenant')!r})")
    # A session of its own, bound to no tenant: the import binds it to the arriving tenant.
    with Session(get_engine(settings), expire_on_commit=False) as fresh:
        try:
            imported = tenant_restore.import_tenant(
                fresh,
                settings,
                body.export,
                operator.actor,
                secrets=body.secrets,
                passphrase=body.passphrase,
                activate=body.activate,
            )
        except LifecycleError as exc:
            raise _http(exc) from exc
    return {
        "tenant": imported.tenant_id,
        "status": imported.status,
        "rows": imported.rows,
        "not_imported": imported.not_restored,
        "snapshots": imported.snapshots,
        "seconds": imported.seconds,
        "warnings": imported.warnings,
    }


@router.delete("/tenants/{tenant_id}", dependencies=[MayDelete])
def delete_tenant(
    tenant_id: str,
    operator: StepUpOperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    statuses: StatusCacheDep,
    writer: WriterDep,
    confirm: Annotated[str | None, Query(description="the tenant id again")] = None,
) -> dict[str, Any]:
    try:
        deleted = lifecycle.delete_tenant(session, settings, tenant_id, confirm, operator.actor, writer)
    except LifecycleError as exc:
        raise _http(exc) from exc
    finally:
        statuses.forget(tenant_id)
    return {
        "tenant": deleted.tenant_id,
        "deleted": deleted.rows,
        "telemetry": deleted.telemetry,
        "telemetry_job": str(deleted.telemetry_job),
        "audit_log": deleted.audit_log,
    }


@router.post("/tenants/{tenant_id}/config-store/gc")
def collect_config_garbage(
    tenant_id: str,
    operator: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    grace_hours: Annotated[int, Query(ge=0, le=24 * 365)] = 24,
) -> dict[str, Any]:
    """Garbage-collect the tenant's config store (TEMPA-078): bundles no config version uses that are older
    than `grace_hours`, then the blobs no bundle uses. Runs in a session bound to the tenant; audited as
    `config.gc` in the tenant and the home tenant."""
    try:
        lifecycle.get_tenant(session, tenant_id)
    except LifecycleError as exc:
        raise _http(exc) from exc
    grace = timedelta(hours=grace_hours)
    with Session(get_engine(settings), expire_on_commit=False) as tenant_session:
        bind_tenant(tenant_session, tenant_id)
        collected = config_store.collect_garbage(tenant_session, tenant_id, grace)
        details = collected.json() | {"grace_hours": grace_hours}
        audit.record(
            tenant_session,
            tenant_id=tenant_id,
            actor=operator.actor,
            action=audit.Action.CONFIG_GC,
            target=tenant_id,
            details=details | {"by_operator": True},
        )
        tenant_session.commit()
        store = config_store.usage(tenant_session, tenant_id)
    audit.record(
        session,
        tenant_id=home_tenant(settings),
        actor=operator.actor,
        action=audit.Action.CONFIG_GC,
        target=tenant_id,
        details=details,
    )
    session.commit()
    return {"tenant": tenant_id, "collected": collected.json(), "store": store}


@router.get("/telemetry-deletions")
def list_telemetry_deletions(
    _: OperatorDep, session: SessionDep, pending: Annotated[bool, Query()] = False
) -> dict[str, Any]:
    jobs = lifecycle.telemetry_deletions(session, pending_only=pending)
    return {"deletions": [lifecycle.telemetry_deletion_json(j) for j in jobs]}


@router.post("/telemetry-deletions/run")
def run_telemetry_deletions(
    operator: OperatorDep, session: SessionDep, settings: SettingsDep, writer: WriterDep
) -> dict[str, Any]:
    """Retry every pending deletion, for example after configuring the writer."""
    if writer is None:
        raise HTTPException(
            503, "no telemetry writer is configured (ClickHouse: TEMPA_CLICKHOUSE_WRITER_USER)"
        )
    results: list[dict[str, Any]] = []
    for job in lifecycle.telemetry_deletions(session, pending_only=True):
        job_id: uuid.UUID = job.id
        lifecycle.run_telemetry_deletion(session, settings, job_id, writer, operator.actor)
        results.append(lifecycle.telemetry_deletion_json(job))
    return {"deletions": results}
