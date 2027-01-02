"""The decision trail check on pull requests (docs/trail-check.md).

- `GET /v1/trail-checks`: the pull requests the check knows and the repos it applies to, with whether the host
  requires it there. For the readers of the decision trails.
- `GET /v1/trail-checks/{id}`: one pull request: per commit what is known, the declarations, what the check
  said. For everyone who may work on the repo's node, so its author can see what to do; no transcript, and not
  whose session it was.
- `POST /v1/trail-checks/{id}/declarations`: a person declares commits. Only from a sign-in in the browser: an
  agent that has the CLI's login or an MCP connection must not be able to declare its own work.
- `GET`, `PUT /v1/trail-checks/connections`, `DELETE .../{id}`: the Git hosts, for platform owners. The token
  is the tenant secret `pull_request_token:<organization>`.
- `POST /v1/trail-checks/webhook/{tenant}`: a service hook, which only makes the next look come sooner.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tempa_api import audit
from tempa_api.auth.deps import MCP_CHANNELS, PrincipalDep, check, forbidden
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep, get_engine
from tempa_api.db.models import GitConnection, TrailCheckPull, TrailCheckRepo
from tempa_api.db.rls import bind_tenant
from tempa_api.routes.config import verified_delivery
from tempa_api.routes.decision_trails import reader
from tempa_api.services import tenant_secrets, trail_check
from tempa_api.services import trail_check_sync as sync
from tempa_api.services.config import live_model
from tempa_api.services.profiles import may_serve_node
from tempa_api.services.trail_chain import Label, repo_key
from tempa_api.services.trail_check import Declaration

router = APIRouter(prefix="/v1/trail-checks", tags=["decision trail"])


def connection_owner(principal: PrincipalDep) -> Principal:
    """A platform owner of the whole tenant."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))
    return principal


ConnectionOwner = Annotated[Principal, Depends(connection_owner)]


@router.get("")
def list_checks(
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    repo: Annotated[Label, Query(max_length=500)] = None,
    status: Literal["open", "merged", "abandoned", "off"] | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    """The pull requests, newest first, with what the check said last (`total` counted on the server), and the
    repos it applies to. `not_enforced`: the setting is `block`, but the host completes a pull request without
    the status."""
    reader(principal, session, settings, "checks", None)
    tenant = principal.tenant_id
    pulls, total = trail_check.listing(session, tenant, repo_key(repo) if repo else None, status, limit)
    repos = session.scalars(
        select(TrailCheckRepo).where(TrailCheckRepo.tenant_id == tenant).order_by(TrailCheckRepo.repo)
    )
    return {"checks": pulls, "total": total, "repos": [sync.repo_json(row) for row in repos]}


# --- the Git hosts ------------------------------------------------------------------------------------------


class ConnectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["azure_devops"] = "azure_devops"
    organization: str = Field(description="the organisation's name, as in https://dev.azure.com/<name>")
    enabled: bool = True

    @field_validator("organization")
    @classmethod
    def _a_name(cls, value: str) -> str:
        name = value.strip().lower()
        if not sync.ORGANIZATION.match(name):
            raise ValueError("the organisation's name only: letters, digits and hyphens, at most 50")
        return name


def _connections(session: Session, settings: Settings, tenant: str) -> dict[str, Any]:
    rows = session.scalars(
        select(GitConnection).where(GitConnection.tenant_id == tenant).order_by(GitConnection.organization)
    )
    secrets = tenant_secrets.names(session, tenant)
    return {
        "connections": [sync.connection_json(row, secrets) for row in rows],
        "interval_seconds": settings.trail_check_seconds,
        "webhook_path": f"/v1/trail-checks/webhook/{tenant}",
    }


def _audit_connection(session: Session, principal: Principal, row: GitConnection, op: str) -> None:
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.GIT_CONNECTION_CHANGE,
        target=str(row.id),
        details={"op": op, "kind": row.kind, "organization": row.organization, "enabled": row.enabled},
    )


@router.get("/connections")
def list_connections(
    principal: ConnectionOwner, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """The Git hosts whose pull requests are checked, and how the last look went (platform owners)."""
    return _connections(session, settings, principal.tenant_id)


@router.put("/connections")
def put_connection(
    body: ConnectionBody, principal: ConnectionOwner, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Connect an organisation, or turn its checks on or off (platform owners). Store its token first, as the
    secret `pull_request_token:<organization>` (422 without). Audited as `git_connection.change`."""
    tenant = principal.tenant_id
    name = sync.secret_name(body.organization)
    if name not in tenant_secrets.names(session, tenant):
        raise HTTPException(422, f"store the token first (PUT /v1/tenant/secrets/{name})")
    row = session.scalar(
        select(GitConnection)
        .where(
            GitConnection.tenant_id == tenant,
            GitConnection.kind == body.kind,
            GitConnection.organization == body.organization,
        )
        .with_for_update()
    )
    op = "update" if row else "create"
    if row is None:
        row = GitConnection(id=uuid.uuid4(), tenant_id=tenant, kind=body.kind, organization=body.organization)
        session.add(row)
    row.enabled, row.updated_by, row.updated_at = body.enabled, principal.actor, datetime.now(UTC)
    row.failures, row.last_error, row.next_attempt_at = 0, None, None
    session.flush()
    _audit_connection(session, principal, row, op)
    session.commit()
    return _connections(session, settings, tenant)


@router.delete("/connections/{connection_id}")
def remove_connection(
    connection_id: uuid.UUID, principal: ConnectionOwner, session: SessionDep
) -> dict[str, Any]:
    """Stop checking an organisation's pull requests (platform owners). What the check said and the
    declarations stay, as evidence; the token stays in the secret store until it is deleted there."""
    row = session.scalar(
        select(GitConnection).where(
            GitConnection.tenant_id == principal.tenant_id, GitConnection.id == connection_id
        )
    )
    if row is None:
        raise HTTPException(404, "no such connection")
    _audit_connection(session, principal, row, "remove")
    session.delete(row)
    session.commit()
    return {"removed": True}


def _hook(settings: Settings, tenant: str) -> None:
    """Look now, in a session of its own: after the answer."""
    with sessionmaker(get_engine(settings))() as session:
        bind_tenant(session, tenant)
        sync.look_now(session, tenant, sync.utc_now())
    sync.look_everywhere(settings, tenant=tenant)


@router.post("/webhook/{tenant}", status_code=202)
async def service_hook(
    tenant: str, request: Request, background: BackgroundTasks, settings: SettingsDep
) -> dict[str, Any]:
    """A service hook of the Git host (Azure DevOps: pull request created, updated, merge attempted), verified
    with the tenant's `webhook_secret` like the config source's webhook: every refusal is the same bare 401.
    What it says is not used; it only makes Tempa look sooner. So a delivery that is repeated, late or out of
    order does no harm."""
    await verified_delivery(tenant, request, settings)
    if settings.trail_check_seconds > 0:
        background.add_task(asyncio.to_thread, _hook, settings, tenant)
    return {"status": "accepted"}


# --- one pull request ---------------------------------------------------------------------------------------


def _pull(session: Session, principal: Principal, pull_id: uuid.UUID) -> TrailCheckPull:
    """The pull request, for who may work on its node or read the decision trails; 404 for anyone else."""
    row = session.scalar(
        select(TrailCheckPull).where(
            TrailCheckPull.tenant_id == principal.tenant_id, TrailCheckPull.id == pull_id
        )
    )
    if row is not None:
        if principal.can(Permission.DECISION_TRAIL_READ, (principal.tenant_id,)):
            return row
        live = live_model(session, principal.tenant_id)
        if live is not None and may_serve_node(session, principal, live[1], row.node):
            return row
    raise HTTPException(404, "no such pull request check")


@router.get("/{pull_id}")
def get_check(pull_id: uuid.UUID, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """One pull request: per commit `outcome` (`trail`, `declared`, `arriving`, `incomplete`, `missing`), its
    declarations and what the check said before."""
    return trail_check.detail_json(session, _pull(session, principal, pull_id), datetime.now(UTC))


@router.post("/{pull_id}/declarations", status_code=201)
def add_declaration(
    pull_id: uuid.UUID,
    body: Declaration,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    background: BackgroundTasks,
) -> dict[str, Any]:
    """Declare commits of the pull request: made without an agent, or why their trail is missing. Kept with
    who and when, audited, and never changed or removed. 403 for a device token or an MCP connection; 409 for
    a commit that is not in the pull request now."""
    if principal.via != "entra" or audit.current_channel.get() in MCP_CHANNELS:
        raise forbidden("a person declares commits in the web console, signed in there")
    pull = _pull(session, principal, pull_id)
    now = datetime.now(UTC)
    trail_check.declare(session, pull, body, actor=principal.actor, user_id=principal.user_id, now=now)
    session.commit()
    if settings.trail_check_seconds > 0:
        background.add_task(_hook, settings, principal.tenant_id)
    return trail_check.detail_json(session, pull, now)
