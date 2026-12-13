"""The Context page (gap audit 5.4, step 8): `GET /v1/context`, the tenant's MCP endpoints in the live config
and which endpoints and tools each node's developers get. Anyone with `config.read` somewhere (403 without):
every endpoint of the config, as the config versions show them, and the nodes in their `config.read` scope.
Who signed in stays `GET /v1/tenant/connections` (counts, platform owners). The logic is in
`services/context.py`.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from tempa_api.auth.deps import require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.services import context as context_service

router = APIRouter(prefix="/v1", tags=["config"])

Reader = Annotated[Principal, Depends(require_any(Permission.CONFIG_READ))]


@router.get("/context")
def get_context(principal: Reader, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """The live version (null before the first publish), whether strict mode keeps MCP endpoints from repos no
    node registered (`strict_repos`, TEMPA-290), every MCP endpoint of the config (`endpoints`: name,
    description, url, auth, scope, tools, source, pack, withdrawn) and per node in the caller's `config.read`
    scope its endpoints with their tools and the level that set each (`nodes`, parents first)."""

    def visible(path: list[str]) -> bool:
        return principal.can(Permission.CONFIG_READ, tuple(path))

    return context_service.context(session, settings, principal.tenant_id, visible)
