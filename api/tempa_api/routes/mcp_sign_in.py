"""Signing in to MCP servers yourself (TEMPA-283): the person's connections and the OAuth callback.

- `GET /v1/me/connections`: the per-user endpoints of your profile and your sign-ins (status, since when,
  last used); anyone signed in, only their own. Never a token.
- `POST /v1/me/connections/{endpoint}/start`: begin connecting (tempa-web's Connect button). The body carries
  the hash of the binding cookie tempa-web set in your browser; the answer is the authorization server's URL.
  Not with a device token: a sign-in starts in the browser.
- `DELETE /v1/me/connections/{endpoint}`: disconnect (revoked at the server when it offers revocation).
- `GET /v1/tenant/connections`: per endpoint how many people are connected; platform owners, counts only.
- `GET /v1/connections/callback`: where the authorization server sends the browser back. It needs the state
  of a flow that has not been used or expired, from the browser that started it (the binding cookie).
  From tempa-web it returns to the MCP servers page; from the `tempa login` confirmation page it goes on to
  the next endpoint to connect, or ends on "All set".
"""

import hmac
import html
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from tempa_api.auth.deps import PrincipalDep, check
from tempa_api.auth.principal import Permission
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import McpConnectState, User
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.routes.device import (
    clear_connect_binding,
    connections_link,
    device_chain,
    page,
    page_refused,
)
from tempa_api.routes.secrets import KekDep
from tempa_api.secret_store import KekProvider
from tempa_api.services import mcp_sign_in as sign_in
from tempa_api.services.mcp_sign_in_http import OAuthHttp, OAuthHttpDep
from tempa_api.services.users import principal_for

router = APIRouter(tags=["mcp"])


class StartRequest(BaseModel):
    binding_hash: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="sha256 (hex) of the binding cookie set in the browser"
    )


def _fail(exc: sign_in.SignInError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


def _failed(settings: Settings, message: str, status: int = 400) -> HTMLResponse:
    return page(
        "Not connected",
        f"<p>{html.escape(message)}</p><p>Nothing was connected. Try again from "
        f"{connections_link(settings)}.</p>",
        status,
    )


@router.get("/v1/me/connections")
def my_connections(principal: PrincipalDep, settings: SettingsDep, session: SessionDep) -> dict[str, Any]:
    return {"connections": sign_in.connections_of(session, settings, principal)}


@router.post("/v1/me/connections/{endpoint}/start")
def start_connection(
    endpoint: str,
    body: StartRequest,
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    kek: KekDep,
    http: OAuthHttpDep,
) -> dict[str, Any]:
    if principal.via == "device":
        raise HTTPException(403, "connect in the browser: tempa-web, Me, MCP servers")
    try:
        url = sign_in.start(session, kek, http, settings, principal, endpoint, body.binding_hash, "web")
    except sign_in.SignInError as exc:
        session.rollback()
        raise _fail(exc) from exc
    session.commit()
    return {"endpoint": endpoint, "authorize_url": url}


@router.delete("/v1/me/connections/{endpoint}")
def disconnect_connection(
    endpoint: str, principal: PrincipalDep, session: SessionDep, kek: KekDep, http: OAuthHttpDep
) -> dict[str, Any]:
    ended = sign_in.disconnect(
        session, kek, http, principal.tenant_id, principal.user_id, endpoint, principal.actor, "disconnected"
    )
    if not ended:
        raise HTTPException(404, f"you are not connected to '{endpoint}'")
    session.commit()
    return {"endpoint": endpoint, "disconnected": True}


@router.get("/v1/tenant/connections")
def tenant_connections(principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """Platform owners of the whole tenant: per endpoint how many people signed in, never who or a token."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))
    return {"endpoints": sign_in.counts(session, principal.tenant_id)}


# --- the browser's return ---------------------------------------------------------------------------------


@router.get(sign_in.CALLBACK_PATH, response_model=None)
def connect_callback(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    kek: KekDep,
    http: OAuthHttpDep,
    state: Annotated[str, Query(max_length=256)] = "",
    code: Annotated[str | None, Query(max_length=4096)] = None,
    error: Annotated[str | None, Query(max_length=256)] = None,
) -> Response:
    if refused := page_refused(request, settings):
        return refused
    cookie = request.cookies.get(sign_in.CONNECT_COOKIE) or ""
    with system_context(session, "mcp sign-in: callback"):
        flow = sign_in.pending(session, state)
        if flow is None or flow.used_at is not None or flow.expires_at < sign_in.now():
            return _failed(settings, "This sign-in has expired or was already used.")
        if not cookie or not hmac.compare_digest(sign_in.binding_hash(cookie), flow.binding_hash):
            # Someone else's sign-in link: it stays usable for the browser that started it.
            return _failed(
                settings,
                "This sign-in was not started in this browser, so it cannot connect anything to your account",
                403,
            )
        flow.used_at = sign_in.now()  # single use: a replayed state or code finds it used
        session.commit()
    bind_tenant(session, flow.tenant_id)
    if error or not code:
        return _failed(settings, f"The server did not sign you in ({error or 'no code returned'}).")
    try:
        sign_in.finish(session, kek, http, flow, code)
        session.commit()
    except sign_in.SignInError as exc:
        session.rollback()
        return _failed(settings, str(exc), exc.status)
    return _after(session, kek, http, settings, flow, cookie)


def _after(
    session: Session,
    kek: KekProvider | None,
    http: OAuthHttp,
    settings: Settings,
    flow: McpConnectState,
    cookie: str,
) -> Response:
    if flow.flow == "web":
        query = urlencode({"connected": flow.endpoint})
        target = f"{settings.web_url.rstrip('/')}{sign_in.CONNECTIONS_PAGE}?{query}"
        response: Response = RedirectResponse(target, status_code=303)
        clear_connect_binding(response, settings)
        return response
    user = session.get(User, flow.user_id)
    if user is None:
        return _failed(settings, "Your account is gone.", 404)
    principal = principal_for(session, settings, user, via="device")
    before = f"<p><strong>{html.escape(flow.endpoint)}</strong> is connected.</p>"
    return device_chain(session, kek, http, settings, principal, cookie, before=before)
