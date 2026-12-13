"""The Guardrails page (gap audit 5.4 step 7): `GET /v1/guardrails`, read-only.

Needs `config.read` (platform owners, node admins, team leads, standards owners, auditors); a developer gets
403. Only the nodes inside the caller's `config.read` scope are listed, and only the kill switches that cover
one of them. `node` narrows it to that node's subtree (the team hub links there): 404 for an unknown node,
403 for one outside the caller's scope. Changing a guardrail stays in a config draft; engaging a kill switch
and the kill list keep their own endpoints (`routes/rollout.py`, `routes/kill_list.py`). The logic is in
`services/guardrails.py`.
"""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select

from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Path, Permission, Principal
from tempa_api.db import SessionDep
from tempa_api.db.models import Node
from tempa_api.services import guardrails
from tempa_api.services.tree import node_paths

router = APIRouter(prefix="/v1", tags=["config"])

Reader = Annotated[Principal, Depends(require_any(Permission.CONFIG_READ))]


@router.get("/guardrails")
def get_guardrails(
    principal: Reader,
    session: SessionDep,
    node: Annotated[
        str | None,
        Query(min_length=1, max_length=128, description="only this node's subtree; 403 outside your scope"),
    ] = None,
) -> dict[str, Any]:
    """Per node of your part of the tree (or of `node`'s subtree): the policy bundles in force with their lock
    (`mode`) and where each comes from (`set_at`, the level's dotted path; `pack`, a library pack), the
    decision when no policy matches, the fail mode, the number of policy exceptions and how the node is served
    (`via`: live, canary, last_good or minimal). With the live version, the engaged kill switches that cover
    one of those nodes, the kill list and per harness how it carries a deny, an ask and a lock."""
    root: Path = ()
    if node is not None:
        found = session.scalar(select(Node.id).where(Node.tenant_id == principal.tenant_id, Node.key == node))
        if found is None:
            raise HTTPException(404, "no such node")
        root = node_paths(session, principal.tenant_id)[found]
        check(principal, Permission.CONFIG_READ, root)

    def visible(path: list[str]) -> bool:
        return tuple(path[: len(root)]) == root and principal.can(Permission.CONFIG_READ, tuple(path))

    return guardrails.overview(session, principal.tenant_id, datetime.now(UTC), visible)
