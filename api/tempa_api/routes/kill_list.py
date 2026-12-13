"""The kill list: assets withdrawn from every profile at the next sync, on top of any config version."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from tempa_api import audit
from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.db import SessionDep
from tempa_api.db.models import KillListEntry
from tempa_api.services.guardrails import entry_json, kill_list
from tempa_api.services.profiles import forget_profiles

router = APIRouter(prefix="/v1/kill-list", tags=["admin"])

AssetKind = Literal["standard", "skill", "command", "agent", "mcp", "bundle"]
ConfigReader = Annotated[Principal, Depends(require_any(Permission.CONFIG_READ))]
Killer = Annotated[Principal, Depends(require_any(Permission.KILL_LIST_WRITE))]


class KillRequest(BaseModel):
    kind: AssetKind
    name: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1)


@router.get("")
def list_killed(principal: ConfigReader, session: SessionDep) -> dict[str, Any]:
    return {"entries": kill_list(session, principal.tenant_id)}


@router.post("", status_code=201)
def kill(body: KillRequest, principal: Killer, session: SessionDep) -> dict[str, Any]:
    check(principal, Permission.KILL_LIST_WRITE, (principal.tenant_id,))
    existing = session.scalar(
        select(KillListEntry).where(
            KillListEntry.tenant_id == principal.tenant_id,
            KillListEntry.asset_kind == body.kind,
            KillListEntry.asset_name == body.name,
        )
    )
    if existing is not None:
        raise HTTPException(409, f"{body.kind} {body.name} is already on the kill list")
    entry = KillListEntry(
        tenant_id=principal.tenant_id,
        asset_kind=body.kind,
        asset_name=body.name,
        reason=body.reason,
        created_by=principal.actor,
    )
    session.add(entry)
    session.flush()
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.KILL_LIST_ADD,
        target=f"{body.kind}:{body.name}",
        details={"reason": body.reason},
    )
    forget_profiles(session, tenant_id=principal.tenant_id)
    session.commit()
    return entry_json(entry)


@router.delete("/{kind}/{name}", status_code=204)
def unkill(kind: AssetKind, name: str, principal: Killer, session: SessionDep) -> None:
    check(principal, Permission.KILL_LIST_WRITE, (principal.tenant_id,))
    entry = session.scalar(
        select(KillListEntry).where(
            KillListEntry.tenant_id == principal.tenant_id,
            KillListEntry.asset_kind == kind,
            KillListEntry.asset_name == name,
        )
    )
    if entry is None:
        raise HTTPException(404, f"{kind} {name} is not on the kill list")
    session.delete(entry)
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.KILL_LIST_REMOVE,
        target=f"{kind}:{name}",
    )
    forget_profiles(session, tenant_id=principal.tenant_id)
    session.commit()
