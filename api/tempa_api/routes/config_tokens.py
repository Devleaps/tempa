"""Config tokens for CI (TEMPA-083, `services/config_tokens.py`): a platform owner makes, lists and revokes
the tokens a pipeline uses for `tempa config validate`, `diff` and `push`.

`config.tokens` on the tenant node (platform owners; `tenant.secrets` before TEMPA-238), in their own tenant
only, also from a device login (a config token can do no more than the device). A config token itself can
never get here (it holds only the config permissions). The token is in the answer that makes it, once.
"""

from typing import Any

from fastapi import APIRouter, HTTPException, Response

from tempa_api.auth.deps import PrincipalDep, check
from tempa_api.auth.principal import Permission
from tempa_api.db import SessionDep
from tempa_api.services import config_tokens as tokens
from tempa_api.services.config_tokens import NewToken, TokenError

router = APIRouter(prefix="/v1/tenant/config-tokens", tags=["admin"])


def _owner(principal: PrincipalDep) -> None:
    check(principal, Permission.CONFIG_TOKENS, (principal.tenant_id,))


@router.get("")
def list_tokens(principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """The tenant's config tokens: name, the first characters, state, who made it, expiry and last use."""
    _owner(principal)
    return {"tokens": [tokens.token_json(r) for r in tokens.listed(session, principal.tenant_id)]}


@router.post("", status_code=201)
def create_token(
    body: NewToken, principal: PrincipalDep, session: SessionDep, response: Response
) -> dict[str, Any]:
    """Make a config token (audited `config_token.create`). `token` is in this answer only: store it in the CI
    system's secret variables right away (TEMPA_CONFIG_TOKEN)."""
    _owner(principal)
    try:
        created = tokens.create(session, principal.tenant_id, body, principal.actor)
    except TokenError as exc:
        raise HTTPException(exc.status, exc.message) from None
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"token": created.token, "config_token": tokens.token_json(created.row)}


@router.post("/{token_id}/revoke")
def revoke_token(token_id: str, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """Revoke a config token: its next request is refused (audited `config_token.revoke`)."""
    _owner(principal)
    try:
        row = tokens.revoke(session, principal.tenant_id, token_id, principal.actor)
    except TokenError as exc:
        raise HTTPException(exc.status, exc.message) from None
    session.commit()
    return {"config_token": tokens.token_json(row)}
