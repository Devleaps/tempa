"""POST /v1/mcp/session: what the local `tempa mcp` proxy needs to reach one MCP endpoint of its profile.

Upstream credentials (for example an Orq MCP gateway key) stay on the server; the proxy asks for them per
endpoint and keeps them in memory only. An endpoint that is not in the caller's profile for the repo is 403,
which is what keeps one client's context out of another client's repo.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from tempa_api.auth.deps import PrincipalDep, rate_limited
from tempa_api.auth.principal import Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.secrets import KekDep
from tempa_api.secret_store import KekProvider
from tempa_api.services import mcp_sign_in, tenant_secrets, tenant_settings
from tempa_api.services.mcp_sign_in_http import OAuthHttp, OAuthHttpDep
from tempa_api.services.profiles import NoLiveConfig, RootOnlyDep, effective_for, may_serve_node
from tempa_api.tenancy import home_tenant

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/mcp", tags=["mcp"])

SESSION_SECONDS = 3600


class McpSessionRequest(BaseModel):
    endpoint: str
    repo: str | None = None
    harness: str = "claude-code"
    refresh: bool = False
    """The upstream refused the last session's token (a 401): for a per-user endpoint, renew it now instead of
    handing out the stored one again (TEMPA-283). Older CLIs do not send it."""


class CredentialElsewhere(Exception):
    """The endpoint's url is not on the origin its credential was set for (TEMPA-220)."""


def _check_origin(url: str, allowed: str | None, endpoint: str) -> None:
    if allowed is None or tenant_secrets.origin_of(url) != allowed:
        raise CredentialElsewhere(
            f"the credential of '{endpoint}' is for {allowed or 'the address in mcp_urls'}, not for "
            f"{tenant_secrets.origin_of(url) or url}, where this endpoint now points; a platform owner "
            f"sets mcp_credential:{endpoint} again for the new address (or puts it in mcp_urls)"
        )


def upstream_headers(
    session: Session, kek: KekProvider | None, settings: Settings, tenant_id: str, endpoint: str, url: str
) -> dict[str, str] | None:
    """An endpoint's upstream headers (TEMPA-053): the tenant's `mcp_credential:<endpoint>` secret, else for
    the home tenant only `TEMPA_MCP_CREDENTIALS`, else None. Another tenant never gets the installation's.

    Only for `url` on the origin the credential is for (TEMPA-220): a stored credential's `allowed_origin`;
    for one set before that, and for the installation's, the origin of the endpoint's `mcp_urls` entry (a
    platform setting, which no config draft or push changes). Else CredentialElsewhere."""
    stored = tenant_secrets.reveal(session, kek, tenant_id, f"mcp_credential:{endpoint}")
    pinned = tenant_secrets.origin_of(
        tenant_settings.load(session, settings, tenant_id).mcp_urls.get(endpoint)
    )
    if stored is not None:
        allowed = tenant_secrets.allowed_origin(session, tenant_id, f"mcp_credential:{endpoint}") or pinned
        _check_origin(url, allowed, endpoint)
        return tenant_secrets.mcp_headers(stored)
    if tenant_id == home_tenant(settings) and endpoint in settings.mcp_credentials:
        _check_origin(url, pinned, endpoint)
        return {k: v.get_secret_value() for k, v in settings.mcp_credentials[endpoint].items()}
    return None


def _per_user(
    body: McpSessionRequest,
    principal: Principal,
    settings: Settings,
    session: Session,
    kek: KekProvider | None,
    http: OAuthHttp,
    name: str,
    url: str,
    tools: list[str] | None,
) -> dict[str, Any] | JSONResponse:
    """The person's own access token for a `per-user` endpoint (TEMPA-283), never a shared credential and
    never the refresh token. Not connected: 428 with where to connect; `detail` says it with the link, so an
    older CLI shows it as the reason the endpoint cannot be reached."""
    try:
        token, seconds = mcp_sign_in.access_token(
            session, kek, http, principal, name, url, force=body.refresh
        )
    except mcp_sign_in.NotConnected as exc:
        log.info("mcp session: tenant %s: %s needs a sign-in (%s)", principal.tenant_id, name, exc)
        return JSONResponse(
            {
                "detail": mcp_sign_in.not_connected_message(settings, name),
                "endpoint": name,
                "connect_url": mcp_sign_in.connect_url(settings, name),
                "reason": str(exc),
            },
            status_code=428,
        )
    except mcp_sign_in.Unavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    return {
        "endpoint": name,
        "url": url,
        "headers": {"Authorization": f"Bearer {token}"},
        "tools": tools,
        "expires_in": seconds,
    }


@router.post("/session", dependencies=[Depends(rate_limited("mcp_session"))], response_model=None)
def mcp_session(
    body: McpSessionRequest,
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    kek: KekDep,
    http: OAuthHttpDep,
    root_only: RootOnlyDep = False,
) -> dict[str, Any] | JSONResponse:
    if principal.device_id is None:
        raise HTTPException(400, "MCP sessions are issued to devices; log in with tempa login")
    try:
        # The root rule (TEMPA-290) serves no MCP endpoints, so its sessions are refused below.
        now = datetime.now(UTC)
        effective = effective_for(session, settings, principal, body.repo, body.harness, now, root_only)
    except NoLiveConfig as exc:
        raise HTTPException(503, str(exc)) from exc
    endpoint = next((m for m in effective.profile.mcp if m.name == body.endpoint), None)
    if endpoint is None:
        raise HTTPException(403, f"MCP endpoint '{body.endpoint}' is not in your profile for this repo")
    # Checked again before any credential leaves (TEMPA-215): a repo never chooses another team's node.
    by_repo = effective.matched_by == "repo"
    if by_repo and not may_serve_node(session, principal, effective.model, effective.node):
        raise HTTPException(403, f"MCP endpoint '{body.endpoint}' is not in your profile for this repo")
    if endpoint.auth == "per-user":
        return _per_user(
            body, principal, settings, session, kek, http, endpoint.name, endpoint.url, endpoint.tools
        )
    headers: dict[str, str] = {}
    if endpoint.auth != "none":
        try:
            found = upstream_headers(session, kek, settings, principal.tenant_id, endpoint.name, endpoint.url)
        except CredentialElsewhere as exc:
            session.rollback()  # no last use recorded for a refusal
            log.warning(
                "mcp session: tenant %s: %s refused, url not on its origin",
                principal.tenant_id,
                endpoint.name,
            )
            raise HTTPException(409, str(exc)) from exc
        if found is None:
            raise HTTPException(503, f"no upstream credentials are configured for '{endpoint.name}'")
        headers = found
        session.commit()  # the secret's last use
    return {
        "endpoint": endpoint.name,
        "url": endpoint.url,
        "headers": headers,
        "tools": endpoint.tools,
        "expires_in": SESSION_SECONDS,
    }
