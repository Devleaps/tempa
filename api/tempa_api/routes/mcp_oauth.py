"""OAuth for the Tempa MCP server (TEMPA-092): tempa-api is the authorisation server of `/mcp`.

MCP clients (claude.ai connectors, Claude Code, Codex, Gemini CLI, Copilot) connect with the URL alone:

1. `/mcp` answers 401 with `WWW-Authenticate: Bearer resource_metadata="…"`; the client reads the protected
   resource metadata (RFC 9728) and the authorization server metadata (RFC 8414).
2. It registers itself (`POST /v1/oauth/register`, RFC 7591): a public client, redirect URIs `https` or
   loopback `http`.
3. It sends the browser to `GET /v1/oauth/authorize` (code flow, PKCE S256, `resource` = the `/mcp` URL,
   RFC 8707). The person signs in with one of Tempa's logins (Microsoft, Google, GitHub, e-mail: the sign-in
   of `routes/signin.py` with `flow: mcp`), the tenant is chosen as for every login (`choose_tenant`, a
   choice page for several), and a consent page names the client, the account, the tenant and the scopes.
4. Allowed: the browser returns to the client with a code (and `iss`, RFC 9207), which the client redeems at
   `POST /v1/oauth/token` with its PKCE verifier; refresh tokens rotate there. `POST /v1/oauth/revoke`
   (RFC 7009) ends a connection.

The tokens and grants: `auth/mcp_oauth.py` and `services/mcp_oauth.py`. Rate limits (TEMPA-056): the
authorization and consent pages count against the per-address `signin` limit, registration against
`oauth_register`, the token and revocation endpoints against `oauth_token`.
"""

import hmac
import html
import logging
import secrets
import uuid
from typing import Annotated, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from tempa_api import csp
from tempa_api.auth import mcp_oauth as oauth
from tempa_api.auth.deps import (
    TENANT_HEADER,
    OperatorDep,
    PrincipalDep,
    Verifier,
    authenticate,
    bearer_token,
    check,
    requested_tenant,
)
from tempa_api.auth.entra import InvalidToken, entra_identity
from tempa_api.auth.oidc import pkce_pair
from tempa_api.auth.principal import Permission, Principal
from tempa_api.auth.tokens import is_device_token
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Tenant, User
from tempa_api.db.rls import bind_tenant
from tempa_api.providers import signup_open
from tempa_api.routes.device import ExchangerDep, cross_site, cross_site_page, ip_limited, page, require_entra
from tempa_api.routes.signin import (
    BROWSER_LIMIT,
    LoginProvidersDep,
    _drop_state,
    _expired,
    _fail,
    _read_state,
    _set_state,
    continue_sign_in,
    link_confirmation,
    link_pending,
    new_pending,
)
from tempa_api.services import mcp_oauth as grants
from tempa_api.services import tenant_settings
from tempa_api.services.accounts import SignInConflict, tenants_of
from tempa_api.services.login_policy import mfa_proven_entra
from tempa_api.services.signin_tenant import entra_email_verified
from tempa_api.services.tenant_status import TenantInactive, ensure_active
from tempa_api.services.users import record_role_changes, sync_entra_user
from tempa_api.tenancy import NoTenant, tenant_for_entra

log = logging.getLogger(__name__)

router = APIRouter(tags=["mcp-oauth"])
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
MAX_STATE = 1024
MAX_ALSO = 100
"""At most this many other tenants allowed on one consent (#579); a person in more connects again."""


def _json(body: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _oauth_error(exc: grants.OAuthError) -> JSONResponse:
    return _json({"error": exc.error, "error_description": exc.description}, exc.status)


# --- metadata (RFC 9728, RFC 8414) --------------------------------------------------------------------------


@router.get(oauth.RESOURCE_METADATA_PATH)
@router.get(f"{oauth.RESOURCE_METADATA_PATH}/mcp")
def protected_resource(settings: SettingsDep) -> dict[str, Any]:
    """The MCP endpoint as a protected resource: which authorisation server issues its tokens."""
    return {
        "resource": oauth.resource(settings),
        "authorization_servers": [oauth.issuer(settings)],
        "scopes_supported": list(oauth.SCOPES),
        "bearer_methods_supported": ["header"],
        "resource_name": "Tempa",
        "resource_documentation": "https://github.com/Devleaps/tempa/blob/main/docs/mcp-server.md",
    }


@router.get(oauth.SERVER_METADATA_PATH)
def authorization_server(settings: SettingsDep) -> dict[str, Any]:
    base = oauth.base_url(settings)
    return {
        "issuer": oauth.issuer(settings),
        "authorization_endpoint": f"{base}{oauth.AUTHORIZE_PATH}",
        "token_endpoint": f"{base}{oauth.TOKEN_PATH}",
        "registration_endpoint": f"{base}{oauth.REGISTER_PATH}",
        "revocation_endpoint": f"{base}{oauth.REVOKE_PATH}",
        "scopes_supported": list(oauth.SCOPES),
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": list(grants.GRANT_TYPES),
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": ["S256"],
        "authorization_response_iss_parameter_supported": True,
        "service_documentation": "https://github.com/Devleaps/tempa/blob/main/docs/mcp-server.md",
    }


# --- dynamic client registration (RFC 7591) -----------------------------------------------------------------


@router.post(oauth.REGISTER_PATH, response_model=None, dependencies=[Depends(ip_limited("oauth_register"))])
def register(
    settings: SettingsDep, session: SessionDep, metadata: Annotated[dict[str, Any], Body()]
) -> JSONResponse:
    """Register a public MCP client. Nobody is signed in: the per-address limit and the cap on unused
    registrations keep it from being a way to fill the database."""
    try:
        client = grants.register_client(session, settings, metadata)
    except grants.OAuthError as exc:
        return _oauth_error(exc)
    log.info("MCP client registered: %s", client.id)
    return _json(grants.client_json(client), 201)


# --- the authorization endpoint -----------------------------------------------------------------------------


def _with_query(uri: str, values: dict[str, str | None]) -> str:
    """The redirect URI with the response parameters added to whatever query it already has."""
    parts = urlsplit(uri)
    query = parse_qsl(parts.query, keep_blank_values=True)
    query += [(k, v) for k, v in values.items() if v is not None]
    return urlunsplit(parts._replace(query=urlencode(query)))


def _redirect_error(
    settings: Settings, redirect_uri: str, state: str | None, error: str, description: str
) -> RedirectResponse:
    target = _with_query(
        redirect_uri,
        {"error": error, "error_description": description, "state": state, "iss": oauth.issuer(settings)},
    )
    return RedirectResponse(target, status_code=303)


def _refused(title: str, message: str, status: int = 400) -> HTMLResponse:
    return page(title, f"<p>{html.escape(message)}</p>", status)


def _login_buttons(
    settings: Settings, signed: str, providers: list[tuple[str, str]], *, entra: bool, email: bool
) -> str:
    hidden = f'<input type="hidden" name="mcp" value="{html.escape(signed)}">'
    choices = ([("entra", "Microsoft")] if entra else []) + providers
    buttons = "".join(
        f'<form method="get" action="/v1/auth/{html.escape(name)}/start">{hidden}'
        f'<button type="submit" class="provider">Sign in with {html.escape(label)}</button></form>'
        for name, label in choices
    )
    if email:
        action = html.escape(f"/v1/auth/email/start?{urlencode({'mcp': signed})}")
        buttons += (
            f'<form method="post" action="{action}"><p>{"Or get" if choices else "Get"} a sign-in link by '
            'e-mail:</p><input class="addr" type="email" name="email" placeholder="you@company.com" '
            'autocomplete="email" required><button type="submit" class="provider">E-mail me a sign-in link'
            "</button></form>"
        )
    return buttons


@router.get(oauth.AUTHORIZE_PATH, response_model=None, dependencies=BROWSER_LIMIT)
def authorize(
    settings: SettingsDep,
    session: SessionDep,
    logins: LoginProvidersDep,
    exchanger: ExchangerDep,
    client_id: Annotated[str | None, Query(max_length=64)] = None,
    redirect_uri: Annotated[str | None, Query(max_length=2000)] = None,
    response_type: Annotated[str | None, Query(max_length=32)] = None,
    code_challenge: Annotated[str | None, Query(max_length=128)] = None,
    code_challenge_method: Annotated[str | None, Query(max_length=16)] = None,
    state: Annotated[str | None, Query(max_length=MAX_STATE)] = None,
    scope: Annotated[str | None, Query(max_length=256)] = None,
    resource: Annotated[str | None, Query(max_length=2000)] = None,
) -> Response:
    """Check the request, then let the person sign in. Until the client and its redirect URI are known good,
    errors are shown here and never redirected (RFC 6749 §4.1.2.1)."""
    client = grants.find_client(session, client_id)
    if client is None:
        return _refused("Cannot connect", "This application is not registered with Tempa. Connect it again.")
    registered = list(client.redirect_uris)
    if redirect_uri is None and len(registered) == 1:
        redirect_uri = registered[0]
    if redirect_uri is None or not oauth.redirect_matches(registered, redirect_uri):
        return _refused(
            "Cannot connect", "The application asked to return to an address it did not register."
        )
    if response_type != "code":
        return _redirect_error(
            settings, redirect_uri, state, "unsupported_response_type", "use response_type=code"
        )
    if code_challenge_method != "S256" or not oauth.valid_challenge(code_challenge):
        return _redirect_error(settings, redirect_uri, state, "invalid_request", "PKCE with S256 is required")
    try:
        scopes = oauth.parse_scope(scope)
    except oauth.InvalidScope as exc:
        return _redirect_error(settings, redirect_uri, state, "invalid_scope", str(exc))
    if resource is not None and not oauth.same_resource(settings, resource):
        return _redirect_error(
            settings,
            redirect_uri,
            state,
            "invalid_target",
            f"this server protects {oauth.resource(settings)}",
        )
    assert code_challenge is not None
    request = oauth.AuthorizationRequest(
        client_id=client.id,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        state=state,
        scope=" ".join(scopes),
        resource=oauth.resource(settings),
    )
    signed = oauth.encode_request(settings, request)
    providers = [(p.name, p.label) for p in logins.values()]
    email = settings.email_login_on()
    if exchanger is None and not providers and not email:
        return _refused("Cannot connect", "No sign-in is configured on this Tempa installation.", 503)
    body = (
        f"<p><strong>{html.escape(client.name)}</strong> wants to connect to Tempa. Sign in with the account "
        "you use for Tempa; you choose what it may do next.</p>"
        + _login_buttons(settings, signed, providers, entra=exchanger is not None, email=email)
    )
    # Framing refused and no script: the page policy from SecurityHeadersMiddleware (TEMPA-129, TEMPA-175).
    return page("Connect to Tempa", body)


# --- Microsoft sign-in for an MCP connection ----------------------------------------------------------------


def entra_callback_uri(settings: Settings) -> str:
    """The redirect URI registered in the Entra app registration for this sign-in (docs/operations.md)."""
    return f"{settings.public_url.rstrip('/')}/v1/auth/entra/callback"


@router.get("/v1/auth/entra/start", response_model=None, dependencies=BROWSER_LIMIT)
def entra_start(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    exchanger: ExchangerDep,
    mcp: Annotated[str | None, Query(max_length=4096)] = None,
    state: Annotated[str | None, Query(max_length=128)] = None,
    code_challenge: Annotated[str | None, Query(max_length=64)] = None,
    signup: Annotated[str | None, Query(max_length=1)] = None,
    link: Annotated[str | None, Query(max_length=2048)] = None,
) -> Response:
    """Microsoft sign-in for an MCP connection, for a signup from tempa-web (TEMPA-105: only with signup
    and Microsoft for any organisation on), or for adding a Microsoft login (TEMPA-212, `link`); 404
    otherwise. tempa-web runs its own Entra sign-in and the device page has `/device/callback`. The pending
    sign-in goes into the sign-in cookie."""
    web_signup = signup == "1" and signup_open(settings) and settings.entra_multi_tenant
    if mcp is None and link is None and not web_signup:
        raise HTTPException(404, "Not Found")
    if (mcp is not None or link is not None) and cross_site(request):
        return cross_site_page()  # another site may not start these for its visitor (TEMPA-211, TEMPA-212)
    entra = require_entra(exchanger)
    if link is not None:
        pending = link_pending(settings, "entra", link)
    elif mcp is not None:
        pending = new_pending(session, "entra", None, None, None, None, None, mcp=mcp, settings=settings)
    else:
        pending = new_pending(session, "entra", state, code_challenge, None, None, None, signup=True)
    if isinstance(pending, HTMLResponse):
        return pending
    verifier, challenge = pkce_pair()
    pending |= {"state": secrets.token_urlsafe(24), "nonce": secrets.token_urlsafe(24), "verifier": verifier}
    url = entra.authorize_url(
        redirect_uri=entra_callback_uri(settings),
        state=pending["state"],
        nonce=pending["nonce"],
        code_challenge=challenge,
    )
    response = RedirectResponse(url, status_code=303)
    _set_state(response, settings, pending)
    return response


@router.get("/v1/auth/entra/callback", response_model=None, dependencies=BROWSER_LIMIT)
def entra_callback(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    exchanger: ExchangerDep,
    state: str = "",
    code: str | None = None,
    error: str | None = None,
) -> Response:
    entra = require_entra(exchanger)
    pending = _read_state(request, settings)
    signing_up = pending is not None and pending.get("flow") == "web" and bool(pending.get("signup"))
    if (
        pending is None
        or pending.get("provider") != "entra"
        or (pending.get("flow") not in ("mcp", "link") and not signing_up)
        or not state
        or not hmac.compare_digest(str(pending.get("state", "")), state)
    ):
        return _expired(settings, drop=False)
    if error or not code:
        return _fail(settings, pending, "cancelled", "Microsoft did not complete the sign-in.")
    try:
        claims = entra.exchange(
            code=code,
            redirect_uri=entra_callback_uri(settings),
            code_verifier=str(pending["verifier"]),
            nonce=str(pending["nonce"]),
        )
    except InvalidToken as exc:
        log.info("entra sign-in for MCP failed: %s", exc)
        return _fail(settings, pending, "failed", f"The sign-in with Microsoft failed: {exc}.")
    mfa = mfa_proven_entra(claims.auth_methods, claims.auth_contexts, settings.entra_mfa_auth_contexts)
    if pending.get("flow") == "link":
        # Adding a Microsoft login to the signed-in person's account (TEMPA-212): no tenant is entered.
        try:
            directory: str | None = tenant_for_entra(session, settings, claims.tenant_id)
        except NoTenant:
            directory = None
        verified = entra_email_verified(session, claims, directory_tenant=directory)
        login = entra_identity(claims, email_verified=verified, mfa=mfa)
        return link_confirmation(session, settings, pending, login)
    try:
        own = tenant_for_entra(session, settings, claims.tenant_id)
    except NoTenant as exc:
        if exc.ambiguous:
            return _fail(settings, pending, "no_organisation", str(exc), 403)
        # A directory no tenant claims (TEMPA-061): the tenant is chosen as for a Google or GitHub login, and
        # `_finish` applies that tenant's login policy.
        verified = entra_email_verified(session, claims, directory_tenant=None)
        login = entra_identity(claims, email_verified=verified, mfa=mfa)
        if signing_up:
            # The directory verified the address's domain (`xms_edov`): enough to start an organisation.
            pending["signup_email_proven"] = claims.email_domain_verified
        return continue_sign_in(session, settings, pending, login, unassigned=exc)
    if signing_up:
        # The directory already belongs to a tenant (TEMPA-105): its people sign in there, no second one.
        return _fail(
            settings,
            pending,
            "signup_directory_taken",
            "Your organisation's Microsoft directory is already connected to Tempa. Sign in instead, or ask "
            "your organisation's Tempa admin for access.",
            409,
        )
    bind_tenant(session, own)
    try:
        ensure_active(session, own)
    except TenantInactive as exc:
        return _fail(settings, pending, "suspended", str(exc), 403)
    if refused := tenant_settings.login_refusal(session, settings, own, "entra", mfa):
        # The tenant's login policy (TEMPA-067), before anything is created or synced there.
        return _fail(settings, pending, refused.reason, refused.message, 403)
    verified = entra_email_verified(session, claims, directory_tenant=own)
    try:
        user, changes = sync_entra_user(session, own, claims, email_verified=verified)
    except SignInConflict as exc:
        session.rollback()
        return _fail(settings, pending, "conflict", str(exc), 409)
    record_role_changes(session, user, changes)
    session.commit()
    return consent_page(session, settings, pending, user, "entra", mfa=mfa)


# --- the consent page ---------------------------------------------------------------------------------------


def _request_of(pending: dict[str, Any]) -> oauth.AuthorizationRequest:
    return oauth.AuthorizationRequest(**pending["mcp"])


def other_tenants(session: Session, user: User) -> str:
    """The person's other tenants, unticked: the ones they tick, the connection may later switch to with the
    `switch_tenant` tool (#579). Nothing for someone in one tenant."""
    others = (
        [m for m in tenants_of(session, user.account_id) if m.tenant_id != user.tenant_id]
        if user.account_id is not None
        else []
    )
    if not others:
        return ""
    boxes = "".join(
        f'<label class="also"><input type="checkbox" name="also_tenant" value="{html.escape(m.tenant_id)}"> '
        f"{html.escape(m.name)} (<code>{html.escape(m.tenant_id)}</code>)</label>"
        for m in others
    )
    return (
        '<p class="also">Also allow it to switch to your other organisations later. Leave them unticked to '
        "keep it in this one.</p>" + boxes
    )


def consent_page(
    session: Session,
    settings: Settings,
    pending: dict[str, Any],
    user: User,
    provider: str,
    *,
    mfa: bool,
) -> Response:
    """After the sign-in (the session is bound to the user's tenant, and the login policy let it in): what the
    client asks, for whom, where. The decision posts back with the sign-in cookie, which holds who signed in
    and how (`provider`, `mfa`)."""
    request = _request_of(pending)
    client = grants.find_client(session, request.client_id)
    if client is None:
        return _drop_state(_refused("Cannot connect", "This application is no longer registered."), settings)
    tenant = session.get(Tenant, user.tenant_id)
    where = tenant.name if tenant is not None else user.tenant_id
    days = settings.mcp_session_days
    items = "".join(
        f"<li>{html.escape(oauth.SCOPE_DESCRIPTIONS[s].format(days=days))}</li>"
        for s in request.scope.split()
    )
    body = (
        f"<p><strong>{html.escape(client.name)}</strong> wants to use Tempa as "
        f"<strong>{html.escape(user.email)}</strong> in <strong>{html.escape(where)}</strong>.</p>"
        f"<p>It may:</p><ul>{items}</ul>"
        f"<p>The name is what the application says about itself. If you allow it, your browser goes back to "
        f"<code>{html.escape(oauth.redirect_host(request.redirect_uri))}</code>. Only allow applications you "
        "are connecting right now.</p>"
        '<form method="post" action="/v1/auth/mcp/consent"><input type="hidden" name="decision" '
        f'value="allow"><button type="submit" class="provider">Allow</button>{other_tenants(session, user)}'
        "</form>"
        '<form method="post" action="/v1/auth/mcp/consent"><input type="hidden" name="decision" '
        'value="deny"><button type="submit" class="provider">Deny</button></form>'
    )
    response = page("Allow access to Tempa", body)
    # Allow and Deny redirect to the client: `form-action` must name its redirect URI (TEMPA-175).
    response.headers.update(csp.headers(settings, form_targets=[request.redirect_uri]))
    consent = {"tenant": user.tenant_id, "user": str(user.id), "provider": provider, "mfa": mfa}
    _set_state(response, settings, pending | {"consent": consent})
    return response


def mcp_refused(settings: Settings, pending: dict[str, Any], message: str, status: int) -> Response:
    """A sign-in for an MCP connection that cannot go on (not a member, suspended, cancelled): the reason, and
    the way back to the application with `access_denied`."""
    request = _request_of(pending)
    back = _with_query(
        request.redirect_uri,
        {
            "error": "access_denied",
            "error_description": message[:200],
            "state": request.state,
            "iss": oauth.issuer(settings),
        },
    )
    body = f'<p>{html.escape(message)}</p><p><a href="{html.escape(back)}">Back to the application</a></p>'
    return page("Cannot connect", body, status)


def _from_tempas_page(request: Request, settings: Settings) -> bool:
    """Whether the consent was posted from Tempa's own consent page (TEMPA-230): `Sec-Fetch-Site:
    same-origin`, or, from a browser that sends no Fetch Metadata, an `Origin` of Tempa's public URL.
    `same-site` (another host under the same site), `cross-site`, `none` and a post with neither header are
    refused."""
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site.strip().lower() == "same-origin"
    sent = csp.origin(request.headers.get("origin", ""))
    return sent is not None and sent == csp.origin(settings.public_url)


@router.post("/v1/auth/mcp/consent", response_model=None, dependencies=BROWSER_LIMIT)
def consent(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    decision: Annotated[str, Form(max_length=8)],
    also_tenant: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """Allow or deny. Only in the browser that signed in: the sign-in cookie (signed, httpOnly, SameSite=Lax,
    so another site cannot post it) holds the authorization request and who signed in. `also_tenant`: the
    other tenants ticked on the page (#579); only the person's own memberships count."""
    if not _from_tempas_page(request, settings):
        return _refused("Cannot connect", "Answer on Tempa's own page.", 403)
    pending = _read_state(request, settings)
    if pending is None or pending.get("flow") != "mcp" or "consent" not in pending:
        return _expired(settings)
    oauth_request = _request_of(pending)
    if decision != "allow":
        response: Response = _redirect_error(
            settings,
            oauth_request.redirect_uri,
            oauth_request.state,
            "access_denied",
            "the person denied access",
        )
        return _drop_state(response, settings)
    who = pending["consent"]
    bind_tenant(session, str(who["tenant"]))
    try:
        ensure_active(session, str(who["tenant"]))
    except TenantInactive as exc:
        return _drop_state(mcp_refused(settings, pending, str(exc), 403), settings)
    user_id = _uuid(who["user"])
    user = session.get(User, user_id) if user_id is not None else None
    client = grants.find_client(session, oauth_request.client_id)
    if user is None or user.tenant_id != who["tenant"] or client is None:
        return _expired(settings)
    if not oauth.redirect_matches(list(client.redirect_uris), oauth_request.redirect_uri):
        return _expired(settings)
    provider, mfa = str(who["provider"]), who.get("mfa") is True
    # The login policy again (TEMPA-067): it may have changed while the consent page was open.
    if refused := tenant_settings.login_refusal(session, settings, user.tenant_id, provider, mfa):
        return _drop_state(mcp_refused(settings, pending, str(refused), 403), settings)
    also = [t[:64] for t in (also_tenant or [])[:MAX_ALSO]]
    code = grants.create_grant(
        session, settings, oauth_request, user, provider=provider, mfa=mfa, client=client, also=also
    )
    log.info("MCP client %s connected for user %s in tenant %s", client.id, user.id, user.tenant_id)
    target = _with_query(
        oauth_request.redirect_uri,
        {"code": code, "state": oauth_request.state, "iss": oauth.issuer(settings)},
    )
    return _drop_state(RedirectResponse(target, status_code=303), settings)


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


# --- the token and revocation endpoints ---------------------------------------------------------------------


@router.post(oauth.TOKEN_PATH, response_model=None, dependencies=[Depends(ip_limited("oauth_token"))])
def token(
    settings: SettingsDep,
    session: SessionDep,
    grant_type: Annotated[str, Form(max_length=64)],
    client_id: Annotated[str | None, Form(max_length=64)] = None,
    code: Annotated[str | None, Form(max_length=256)] = None,
    redirect_uri: Annotated[str | None, Form(max_length=2000)] = None,
    code_verifier: Annotated[str | None, Form(max_length=256)] = None,
    refresh_token: Annotated[str | None, Form(max_length=256)] = None,
    scope: Annotated[str | None, Form(max_length=256)] = None,
    resource: Annotated[str | None, Form(max_length=2000)] = None,
) -> JSONResponse:
    """Public clients name themselves with `client_id`; PKCE stands in for a secret."""
    if not client_id or grants.find_client(session, client_id) is None:
        return _json({"error": "invalid_client", "error_description": "unknown client_id"}, 401)
    try:
        if grant_type == "authorization_code" and code:
            body = grants.redeem_code(
                session,
                settings,
                code=code,
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_verifier=code_verifier,
                resource=resource,
            )
        elif grant_type == "refresh_token" and refresh_token:
            body = grants.refresh(
                session,
                settings,
                refresh_token=refresh_token,
                client_id=client_id,
                scope=scope,
                resource=resource,
            )
        else:
            return _json(
                {
                    "error": "unsupported_grant_type",
                    "error_description": "use authorization_code (with code) or refresh_token",
                },
                400,
            )
    except grants.OAuthError as exc:
        return _oauth_error(exc)
    return _json(body)


@router.post(oauth.REVOKE_PATH, response_model=None, dependencies=[Depends(ip_limited("oauth_token"))])
def revoke(
    settings: SettingsDep,
    session: SessionDep,
    token: Annotated[str, Form(max_length=4096)],
    client_id: Annotated[str | None, Form(max_length=64)] = None,
    token_type_hint: Annotated[str | None, Form(max_length=32)] = None,
) -> Response:
    """RFC 7009: the connection the token belongs to ends. 200 whatever the token was (unknown, expired,
    another client's), so the endpoint tells nothing about tokens."""
    del token_type_hint  # both kinds are looked up; the hint changes nothing
    grants.revoke(session, settings, token=token, client_id=client_id)
    return Response(status_code=200, headers=NO_STORE)


# --- the check of every /mcp request ------------------------------------------------------------------------


@router.get("/v1/mcp/auth", include_in_schema=False)
def mcp_auth(
    request: Request, settings: SettingsDep, session: SessionDep, verifier: Verifier
) -> dict[str, Any]:
    """Who a request to `/mcp` is: the Tempa MCP server asks this, in-process, before it handles a request,
    and relays a 401 with the challenge that points clients at the OAuth metadata. MCP access tokens are
    accepted only from the server itself (`deps.MCP_CHANNELS`)."""
    try:
        principal = authenticate(request, settings, session, verifier, tenant=requested_tenant(request))
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        presented = bool(request.headers.get("authorization"))
        error = "invalid_token" if presented else None
        raise HTTPException(
            401, exc.detail, headers={"WWW-Authenticate": oauth.challenge(settings, error, str(exc.detail))}
        ) from exc
    return {"tenant": principal.tenant_id, "user": str(principal.user_id)}


# --- switching an MCP connection's tenant (TEMPA-093) -------------------------------------------------------


class TenantSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant: str = Field(min_length=1, max_length=64, description="the tenant to work in from now on")


@router.post("/v1/mcp/connection/tenant")
def switch_connection_tenant(
    body: TenantSwitch,
    request: Request,
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
) -> dict[str, Any]:
    """The Tempa MCP server's `switch_tenant` tool: an OAuth connection (an MCP access token, accepted only on
    the MCP server's own calls) moves to another tenant of the person (`grants.switch_tenant`). A pasted token
    cannot be moved: 409 with what to do instead."""
    token = bearer_token(request)
    if not oauth.is_mcp_token(settings, token):
        how = (
            f"run 'tempa login --tenant {body.tenant}' and use that login's token"
            if is_device_token(settings, token)
            else f"send the header {TENANT_HEADER}: {body.tenant} with your token instead"
        )
        raise HTTPException(
            409, f"This connection uses a pasted token, bound to {principal.tenant_id}: {how}."
        )
    try:
        claims = oauth.verify_access_token(settings, token)
        switched = grants.switch_tenant(session, settings, claims, body.tenant, principal.actor)
    except oauth.InvalidMcpToken as exc:
        raise HTTPException(401, str(exc)) from exc
    except grants.SwitchRefused as exc:
        raise HTTPException(exc.status, exc.message) from exc
    if switched.grant is None:
        return {"tenant": switched.tenant, "previous": switched.previous, "switched": False}
    log.info("MCP connection %s moved to tenant %s", switched.grant.client_id, switched.tenant)
    return {
        "tenant": switched.tenant,
        "previous": switched.previous,
        "switched": True,
        "next": (
            f"This client's token for {switched.previous} stopped working. The client renews it with its "
            f"refresh token and goes on in {switched.tenant}; if it asks you to sign in instead, choose "
            f"{switched.tenant} on Tempa's page."
        ),
    }


# --- the person's own connections: "Connected apps" (TEMPA-099) ---------------------------------------------


@router.get("/v1/me/mcp-connections")
def my_mcp_connections(principal: PrincipalDep, settings: SettingsDep, session: SessionDep) -> dict[str, Any]:
    """The MCP clients connected as you (Tempa's OAuth) in this tenant, for tempa-web's Connected apps page
    and the `list_mcp_connections` tool. Anyone signed in; only their own."""
    found = grants.connections_of(session, settings, principal.tenant_id, principal.user_id)
    return {"tenant": principal.tenant_id, "connections": found}


@router.post("/v1/me/mcp-connections/{connection_id}/revoke")
def disconnect_mcp_connection(
    connection_id: str, principal: PrincipalDep, settings: SettingsDep, session: SessionDep
) -> dict[str, Any]:
    """End one of your own MCP connections (as revoking it at the client would, RFC 7009): the client signs in
    again to use Tempa. 404 for an id that is not one of your live connections."""
    try:
        ended = grants.disconnect(
            session, settings, principal.tenant_id, principal.user_id, connection_id, principal.actor
        )
    except grants.NoConnection as exc:
        raise HTTPException(404, "no such connection of yours") from exc
    return {"connection": ended}


# --- every member's connections: Settings, "Connected apps" -------------------------------------------------


def _tenant_owner(principal: Principal) -> None:
    """Platform owners of the whole tenant (`tenant.settings` on the tenant node), like the other Settings."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))


@router.get("/v1/tenant/mcp-connections")
def tenant_mcp_connections(
    principal: PrincipalDep, settings: SettingsDep, session: SessionDep
) -> dict[str, Any]:
    """Every member's MCP connections (Tempa's OAuth) in this tenant, each with the person it acts as, for
    tempa-web's Settings and the `list_tenant_mcp_connections` tool. Platform owners of the whole tenant;
    403 for anyone else."""
    _tenant_owner(principal)
    found = grants.tenant_connections(session, settings, principal.tenant_id)
    return {"tenant": principal.tenant_id, "connections": found}


@router.post("/v1/tenant/mcp-connections/{connection_id}/revoke")
def disconnect_tenant_mcp_connection(
    connection_id: str, principal: PrincipalDep, settings: SettingsDep, session: SessionDep
) -> dict[str, Any]:
    """End any member's MCP connection in this tenant: the client signs in again to use Tempa. Platform owners
    of the whole tenant (403 otherwise); 404 for an id that is not a live connection here."""
    _tenant_owner(principal)
    try:
        ended = grants.disconnect_any(session, settings, principal.tenant_id, connection_id, principal.actor)
    except grants.NoConnection as exc:
        raise HTTPException(404, "no such connection in this organisation") from exc
    return {"connection": ended}


# --- the operators' view ------------------------------------------------------------------------------------


@router.get("/v1/operator/mcp-clients")
def operator_mcp_clients(principal: OperatorDep, session: SessionDep) -> dict[str, Any]:
    """Operators only: every MCP client that registered itself, with its redirect URIs and how many active
    connections it has (counts only, across tenants)."""
    del principal
    return {"clients": grants.list_clients(session)}
