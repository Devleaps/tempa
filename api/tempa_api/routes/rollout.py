"""Staged rollouts and kill switches (TEMPA-091).

A draft published with `canary` nodes (`POST /v1/config/drafts/{id}/publish`) starts a rollout; here it is
shown per node, promoted to everyone or aborted (`config.publish` on the tenant node). A kill switch on the
tenant or a node falls back to the last known good version or a safe minimal profile; it needs
`config.kill_switch` on that node (platform owners, node admins in their subtree). The logic is in
`services/rollouts.py` and `services/rollout_state.py`.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Path, Permission, Principal
from tempa_api.db import SessionDep
from tempa_api.db.models import Node
from tempa_api.routes.config import version_by_ref
from tempa_api.services import rollouts
from tempa_api.services.rollouts import RolloutError
from tempa_api.services.tree import node_paths

router = APIRouter(prefix="/v1/config", tags=["config"])

Reader = Annotated[Principal, Depends(require_any(Permission.CONFIG_READ))]
Publisher = Annotated[Principal, Depends(require_any(Permission.CONFIG_PUBLISH))]
Switcher = Annotated[Principal, Depends(require_any(Permission.CONFIG_KILL_SWITCH))]


async def rollout_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RolloutError)
    return JSONResponse({"detail": exc.message, **exc.extra}, status_code=exc.status)


@router.get("/rollout")
def get_rollout(principal: Reader, session: SessionDep) -> dict[str, Any]:
    """Which version every node of the live tree gets and why (`via`: live, canary, last_good or minimal),
    the active rollout, the engaged kill switches, the version a `last_good` switch would fall back to, and
    the last rollouts. Nodes outside the caller's `config.read` scope are left out."""

    def visible(path: list[str]) -> bool:
        return principal.can(Permission.CONFIG_READ, tuple(path))

    return rollouts.overview(session, principal.tenant_id, visible)


@router.post("/rollout/promote")
def promote_rollout(principal: Publisher, session: SessionDep) -> dict[str, Any]:
    """Make the staged version live on every node (audited `config.publish` with `details.rollout`)."""
    check(principal, Permission.CONFIG_PUBLISH, (principal.tenant_id,))
    rollout, version = rollouts.promote(session, principal.tenant_id, principal.actor)
    return {"rollout": rollouts.rollout_json(session, rollout), "live": rollouts.version_json(version)}


class AbortRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=rollouts.MAX_REASON)


@router.post("/rollout/abort")
def abort_rollout(body: AbortRequest, principal: Publisher, session: SessionDep) -> dict[str, Any]:
    """End the staged rollout: the canary nodes get the live version again (`config.rollout_abort`)."""
    check(principal, Permission.CONFIG_PUBLISH, (principal.tenant_id,))
    rollout = rollouts.abort(session, principal.tenant_id, principal.actor, body.reason)
    return {"rollout": rollouts.rollout_json(session, rollout)}


def _node_path(session: Session, principal: Principal, node: str | None) -> Path:
    """The path of the node a switch covers (the tenant's for None), after the caller's scope check."""
    if node is None:
        path: Path = (principal.tenant_id,)
    else:
        row = session.scalar(select(Node).where(Node.tenant_id == principal.tenant_id, Node.key == node))
        if row is None:
            raise HTTPException(404, "no such node")
        path = node_paths(session, principal.tenant_id)[row.id]
    check(principal, Permission.CONFIG_KILL_SWITCH, path)
    return path


class EngageRequest(BaseModel):
    node: str | None = Field(default=None, min_length=1, max_length=128, description="null: the whole tenant")
    mode: rollouts.Mode = Field(description="last_good: an earlier published version; minimal: nothing")
    version: str | None = Field(
        default=None,
        description="last_good: the version's id or ref; default the one live before the current",
    )
    reason: str = Field(min_length=1, max_length=rollouts.MAX_REASON)


@router.post("/kill-switches", status_code=201)
def engage_kill_switch(body: EngageRequest, principal: Switcher, session: SessionDep) -> dict[str, Any]:
    """Engage the kill switch of the tenant or a node: from the next sync its developers get the last known
    good version or the minimal profile, signed as always (audited `kill_switch.engage`)."""
    path = _node_path(session, principal, body.node)
    fallback = version_by_ref(session, principal.tenant_id, body.version) if body.version else None
    if fallback is not None and body.mode != "last_good":
        raise HTTPException(422, "a version is only for mode last_good")
    switch = rollouts.engage(
        session,
        principal.tenant_id,
        node=body.node,
        path=path,
        mode=body.mode,
        fallback=fallback,
        reason=body.reason,
        actor=principal.actor,
    )
    return {"kill_switch": rollouts.switch_json(session, switch)}


class ReleaseRequest(BaseModel):
    node: str | None = Field(default=None, min_length=1, max_length=128, description="null: the whole tenant")


@router.post("/kill-switches/release")
def release_kill_switch(body: ReleaseRequest, principal: Switcher, session: SessionDep) -> dict[str, Any]:
    """Release the kill switch of the tenant or a node: its developers get what the config says again."""
    path = _node_path(session, principal, body.node)
    switch = rollouts.release(session, principal.tenant_id, body.node, path, principal.actor)
    return {"kill_switch": rollouts.switch_json(session, switch)}
