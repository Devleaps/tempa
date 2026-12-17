"""Google and GitHub sign-in for tempa-web and the device page (TEMPA-062).

tempa-api runs the provider's login itself and is the session authority for it (`auth/user_tokens.py`):

1. **Start** `GET /v1/auth/<provider>/start`: from tempa-web (`state` and `code_challenge` of tempa-web's own
   PKCE pair, optionally `tenant` and `invite`) or from the device page (`device=<user code>`). The pending
   sign-in (state, nonce, PKCE verifier, the flow) goes into a signed httpOnly cookie, then the browser goes
   to the provider.
   An MCP client's sign-in (TEMPA-092) starts with `mcp=<signed authorization request>` from
   `/v1/oauth/authorize` instead (`routes/mcp_oauth.py`), and finishes at its consent page.
2. **Callback** `GET /v1/auth/<provider>/callback`: the state must match the cookie's; the code is exchanged
   (PKCE) for the person's `ProviderIdentity`. The tenant is chosen (`services/signin_tenant.py`; several
   memberships show a choice, `POST /v1/auth/choose`), then `sign_in` creates or links the account and user
   there (invites and verified domains apply as for every login).
3. **Finish**: tempa-web gets a 60-second login code at `<TEMPA_WEB_URL>/api/auth/provider/callback`, which
   its server redeems at `POST /v1/auth/token` with its PKCE verifier for a user access token and refresh
   token; the device page approves the device authorization, as an Entra sign-in does.

A provider without a complete configuration does not exist here: its routes answer 404 and it is not listed.
The browser's routes (start, callback, choice) count against the per-address `signin` limit (TEMPA-056).
"""

import dataclasses
import hmac
import html
import logging
import re
import secrets
import uuid
from dataclasses import asdict
from datetime import timedelta
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import bearer_token
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.mcp_oauth import InvalidMcpToken, decode_request
from tempa_api.auth.oidc import pkce_pair
from tempa_api.auth.providers import LoginProvider, ProviderError, get_login_providers
from tempa_api.auth.user_tokens import (
    InvalidUserToken,
    LinkRequest,
    decode_link_request,
    decode_state,
    encode_state,
    issue_login_code,
    issue_user_tokens,
    new_sign_in,
    redeem_login_code,
    verify_refresh_token,
    verify_user_token,
)
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import User
from tempa_api.db.rls import bind_tenant
from tempa_api.providers import active as active_providers
from tempa_api.providers import signup_open
from tempa_api.routes.device import (
    ExchangerDep,
    approve_authorization,
    browser_bound,
    cross_site,
    cross_site_page,
    deny_authorization,
    ip_limited,
    oauth_error,
    page,
    pending_authorization,
    unbound_page,
)
from tempa_api.services import tenant_settings, user_sessions
from tempa_api.services.accounts import LoginError, SignInConflict, add_login, sign_in
from tempa_api.services.login_policy import refusal as login_refusal
from tempa_api.services.memberships import MembershipError, invitation_tenant, not_admitted
from tempa_api.services.signin_tenant import Choose, Enter, choose_tenant, oidc_directory
from tempa_api.services.tenant_status import TenantInactive, ensure_active
from tempa_api.services.users import record_role_changes, sync_group_roles
from tempa_api.tenancy import NoTenant

log = logging.getLogger(__name__)

router = APIRouter(tags=["sign-in"])
BROWSER_LIMIT = [Depends(ip_limited("signin"))]
"""The per-address `signin` limit (TEMPA-056) on the routes a browser calls. Not on `/v1/auth/providers` and
`/v1/auth/token`: tempa-web calls those from its server for everyone, so one address would be all users."""

STATE_COOKIE = "tempa_signin"
COOKIE_PATH = "/v1/auth/"
WEB_CALLBACK_PATH = "/api/auth/provider/callback"
_STATE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_TENANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

LoginProvidersDep = Annotated[dict[str, LoginProvider], Depends(get_login_providers)]


def callback_uri(settings: Settings, provider: str) -> str:
    """The redirect URI registered with the provider: exactly this one, for tempa-web and the device page."""
    return f"{settings.public_url.rstrip('/')}/v1/auth/{provider}/callback"


def web_callback(settings: Settings) -> str:
    return f"{settings.web_url.rstrip('/')}{WEB_CALLBACK_PATH}"


def _provider(logins: dict[str, LoginProvider], name: str) -> LoginProvider:
    provider = logins.get(name)
    if provider is None:
        raise HTTPException(404, "Not Found")  # not configured: the route does not exist
    return provider


@router.get("/v1/auth/providers")
def providers(settings: SettingsDep, logins: LoginProvidersDep) -> dict[str, Any]:
    """The logins besides Entra this installation offers, for the login pages (no secrets). `email`
    (TEMPA-063) asks for an address instead of sending the browser to a provider."""
    listed = [{"id": p.name, "name": p.label} for p in logins.values()]
    if settings.email_login_on():
        listed.append({"id": "email", "name": "E-mail"})
    return {"providers": listed}


# --- 1. start ---------------------------------------------------------------------------------------------


def _set_state(response: Response, settings: Settings, pending: dict[str, Any]) -> None:
    response.set_cookie(
        STATE_COOKIE,
        encode_state(settings, pending),
        max_age=600,
        path=COOKIE_PATH,
        secure=settings.public_url.startswith("https://"),
        httponly=True,
        samesite="lax",
    )


def _drop_state(response: Response, settings: Settings) -> Response:
    response.delete_cookie(
        STATE_COOKIE, path=COOKIE_PATH, secure=settings.public_url.startswith("https://"), httponly=True
    )
    return response


def new_pending(
    session: Session,
    provider: str,
    state: str | None,
    code_challenge: str | None,
    tenant: str | None,
    invite: str | None,
    device: str | None,
    *,
    mcp: str | None = None,
    settings: Settings | None = None,
    signup: bool = False,
) -> dict[str, Any] | HTMLResponse:
    """The pending sign-in a start describes: tempa-web's (its state and S256 challenge, a requested tenant,
    the invite's tenant, and whether the person came to sign up, TEMPA-105), the device page's (the pending
    device authorization) or an MCP client's (the signed authorization request of `/v1/oauth/authorize`,
    TEMPA-092). An error page for a device code that is unknown or expired, or an MCP request that is not
    valid any more; 400 for a tempa-web start without its state and challenge."""
    pending: dict[str, Any] = {"provider": provider}
    if mcp is not None:
        assert settings is not None, "an MCP sign-in needs the settings that signed its request"
        try:
            request = decode_request(settings, mcp)
        except InvalidMcpToken:
            return page(
                "Sign-in failed",
                "<p>This connection request has expired. Start connecting again from your application.</p>",
                400,
            )
        return pending | {"flow": "mcp", "mcp": asdict(request)}
    if device is not None:
        auth = pending_authorization(session, user_code=device)
        if auth is None:
            return page(
                "Sign-in failed",
                "<p>That code is unknown or has expired. Run <code>tempa login</code> again.</p>",
                400,
            )
        pending |= {"flow": "device", "device": str(auth.id)}
        if auth.requested_tenant is not None:
            pending["tenant"] = auth.requested_tenant  # `tempa login --tenant` (TEMPA-113)
        return pending
    if not state or not _STATE.match(state) or not code_challenge or not _CHALLENGE.match(code_challenge):
        raise HTTPException(400, "state and code_challenge (S256) are required")
    pending |= {"flow": "web", "web_state": state, "web_challenge": code_challenge}
    if signup:
        pending["signup"] = True
    if tenant and _TENANT.match(tenant):
        pending["tenant"] = tenant
    if invite:
        try:
            # The invite's tenant is the one to enter. A spent or unknown token is ignored here: the invite
            # page says what is wrong with it after the sign-in.
            invited = invitation_tenant(session, invite)
        except MembershipError:
            invited = None
        if invited is not None:
            pending["invited"] = invited
    return pending


def unbound_device(request: Request, settings: Settings, pending: dict[str, Any]) -> HTMLResponse | None:
    """A device sign-in starts only in the browser that entered the code on the device page (TEMPA-211):
    else a link to this start would sign its visitor in for someone else's device. The refusal, or None."""
    if pending.get("flow") == "device" and not browser_bound(request, settings, pending.get("device")):
        return unbound_page()
    return None


@router.get("/v1/auth/{provider}/start", response_model=None, dependencies=BROWSER_LIMIT)
def start(
    provider: str,
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    logins: LoginProvidersDep,
    state: Annotated[str | None, Query(max_length=128)] = None,
    code_challenge: Annotated[str | None, Query(max_length=64)] = None,
    tenant: Annotated[str | None, Query(max_length=64)] = None,
    invite: Annotated[str | None, Query(max_length=200)] = None,
    device: Annotated[str | None, Query(max_length=16)] = None,
    mcp: Annotated[str | None, Query(max_length=4096)] = None,
    signup: Annotated[str | None, Query(max_length=1)] = None,
    link: Annotated[str | None, Query(max_length=2048)] = None,
) -> HTMLResponse | RedirectResponse:
    login = _provider(logins, provider)
    if (device is not None or mcp is not None or link is not None) and cross_site(request):
        # Another site may not start a device, MCP or add-a-login sign-in for its visitor (TEMPA-211).
        return cross_site_page()
    if link is not None:
        pending: dict[str, Any] | HTMLResponse = link_pending(settings, provider, link)
    else:
        pending = new_pending(
            session,
            provider,
            state,
            code_challenge,
            tenant,
            invite,
            device,
            mcp=mcp,
            settings=settings,
            signup=signup == "1",
        )
    if isinstance(pending, HTMLResponse):
        return pending
    if refused := unbound_device(request, settings, pending):
        return refused
    verifier, challenge = pkce_pair()
    pending |= {"state": secrets.token_urlsafe(24), "nonce": secrets.token_urlsafe(24), "verifier": verifier}
    url = login.authorize_url(
        redirect_uri=callback_uri(settings, provider),
        state=pending["state"],
        nonce=pending["nonce"],
        code_challenge=challenge,
    )
    response = RedirectResponse(url, status_code=303)
    _set_state(response, settings, pending)
    return response


# --- 2. callback ------------------------------------------------------------------------------------------


def _read_state(request: Request, settings: Settings) -> dict[str, Any] | None:
    value = request.cookies.get(STATE_COOKIE)
    if not value:
        return None
    try:
        return decode_state(settings, value)
    except InvalidUserToken:
        return None


def _expired(settings: Settings, *, drop: bool = True) -> Response:
    response = page(
        "Sign-in failed",
        "<p>This sign-in could not be matched to this browser, or it took too long. Start it again "
        "(<code>tempa login</code>, or the Tempa sign-in page).</p>",
        400,
    )
    return _drop_state(response, settings) if drop else response


def _fail(
    settings: Settings, pending: dict[str, Any], reason: str, message: str, status: int = 400
) -> Response:
    """tempa-web shows its own page for `reason`; the device page shows the message; an MCP connection
    (TEMPA-092) shows it with the way back to the application."""
    if pending.get("flow") == "mcp":
        from tempa_api.routes.mcp_oauth import mcp_refused  # builds on this module

        return _drop_state(mcp_refused(settings, pending, message, status), settings)
    if pending.get("flow") == "web":
        query = urlencode({"error": reason, "state": pending.get("web_state", "")})
        return _drop_state(RedirectResponse(f"{web_callback(settings)}?{query}", status_code=303), settings)
    titles = {
        "cancelled": "Sign-in cancelled",
        "failed": "Sign-in failed",
        "join_pending": "Request sent",  # TEMPA-216
        "join_denied": "Request declined",
    }
    return _drop_state(
        page(titles.get(reason, "Sign-in refused"), f"<p>{html.escape(message)}</p>", status), settings
    )


@router.get("/v1/auth/{provider}/callback", response_model=None, dependencies=BROWSER_LIMIT)
def callback(
    provider: str,
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    logins: LoginProvidersDep,
    state: str = "",
    code: str | None = None,
    error: str | None = None,
) -> Response:
    login = _provider(logins, provider)
    pending = _read_state(request, settings)
    if (
        pending is None
        or pending.get("provider") != provider
        or not state
        or not hmac.compare_digest(str(pending.get("state", "")), state)
    ):
        # The cookie stays: a forged callback (another site can send the browser here) must not end the
        # person's real sign-in in progress.
        return _expired(settings, drop=False)
    if error or not code:
        return _fail(settings, pending, "cancelled", f"{login.label} did not complete the sign-in.")
    try:
        identity = login.exchange(
            code=code,
            redirect_uri=callback_uri(settings, provider),
            code_verifier=str(pending["verifier"]),
            nonce=str(pending["nonce"]),
        )
    except ProviderError as exc:
        log.info("%s sign-in failed: %s", provider, exc)
        return _fail(settings, pending, "failed", f"The sign-in with {login.label} failed: {exc}.")
    return continue_sign_in(session, settings, pending, identity)


def continue_sign_in(
    session: Session,
    settings: Settings,
    pending: dict[str, Any],
    identity: ProviderIdentity,
    *,
    unassigned: NoTenant | None = None,
) -> Response:
    """Choose the tenant for a verified login and finish there (or show the choice). Also the device page's
    Entra sign-in from a directory no tenant claims (TEMPA-061, `unassigned`: its message leads a refusal)."""
    if (
        pending.get("flow") == "device"
        and pending_authorization(session, auth_id=pending.get("device")) is None
    ):
        return _expired(settings)
    if pending.get("flow") == "link":
        return link_confirmation(session, settings, pending, identity)
    if pending.get("signup") and signup_open(settings):
        # The module that opens signup (Tempa Cloud's, TEMPA-105) shows its form, a refusal, or nothing.
        offered = active_providers().tenants.offer_signup(session, settings, pending, identity)
        if offered is not None:
            return offered
    choice = choose_tenant(
        session,
        identity,
        requested=pending.get("tenant"),
        invited=pending.get("invited"),
        directory=oidc_directory(session, settings, identity),
    )
    if isinstance(choice, Enter):
        return _finish(session, settings, pending, identity, choice.tenant_id)
    if isinstance(choice, Choose):
        pending |= {"login": asdict(identity), "choices": [t.tenant_id for t in choice.tenants]}
        response = page("Choose an organisation", _choice_form(choice), 200)
        _set_state(response, settings, pending)
        return response
    message = f"{unassigned} {choice.message}" if unassigned is not None else choice.message
    if pending.get("flow") == "device" and choice.reason == "not_a_member":
        # The code asked for a tenant the person is not in (TEMPA-113): final, so the CLI hears it now.
        deny_authorization(session, pending.get("device"))
        message += " Run 'tempa login' without --tenant to use your own tenant."
    return _fail(settings, pending, choice.reason, message, 403)


def pending_identity(raw: dict[str, Any]) -> ProviderIdentity:
    """The verified login a sign-in cookie holds (the choice page, the signup form)."""
    fields: dict[str, Any] = {k: raw.get(k) for k in ProviderIdentity.__dataclass_fields__}
    groups = raw.get("groups")
    return ProviderIdentity(
        **fields
        | {
            "mfa": raw.get("mfa") is True,
            "groups": tuple(str(g) for g in groups) if isinstance(groups, list | tuple) else (),
        }
    )


def _choice_form(choice: Choose) -> str:
    rows = []
    for t in choice.tenants:
        label = html.escape(t.name if t.name == t.tenant_id else f"{t.name} ({t.tenant_id})")
        if t.status != "active":
            rows.append(f'<button class="tenant" disabled>{label}, {html.escape(t.status)}</button>')
            continue
        rows.append(
            f'<form method="post" action="/v1/auth/choose"><input type="hidden" name="tenant" '
            f'value="{html.escape(t.tenant_id)}"><button type="submit" class="tenant">{label}</button></form>'
        )
    return (
        "<p>You belong to more than one organisation in Tempa. Which one do you want to work in?</p>"
        + "".join(rows)
    )


@router.post("/v1/auth/choose", response_model=None, dependencies=BROWSER_LIMIT)
def choose(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    logins: LoginProvidersDep,
    exchanger: ExchangerDep,
    tenant: Annotated[str, Form(max_length=64)],
) -> Response:
    """The tenant picked on the choice page. Only one the callback offered: the cookie (signed, this browser's
    own, SameSite=Lax so another site cannot post it) holds the verified login and the choices. Besides
    Google and GitHub, the device page's Entra sign-in from a directory no tenant claims (TEMPA-061)."""
    pending = _read_state(request, settings)
    if pending is None or "login" not in pending:
        return _expired(settings)
    provider = str(pending.get("provider"))
    # Microsoft through tempa-api: the device page, an MCP connection, or a signup from tempa-web (TEMPA-105).
    entra_flow = pending.get("flow") in ("device", "mcp") or bool(pending.get("signup"))
    entra = provider == "entra" and entra_flow and exchanger is not None
    email = provider == "email" and settings.email_login_on()  # TEMPA-063
    if provider not in logins and not entra and not email:
        return _expired(settings)
    if tenant not in pending.get("choices", []):
        return _fail(settings, pending, "not_a_member", f"You are not a member of tenant {tenant}.", 403)
    identity = pending_identity(pending["login"])
    if (
        pending.get("flow") == "device"
        and pending_authorization(session, auth_id=pending.get("device")) is None
    ):
        return _expired(settings)
    return _finish(session, settings, pending, identity, tenant)


# --- 3. finish --------------------------------------------------------------------------------------------


def _finish(
    session: Session, settings: Settings, pending: dict[str, Any], identity: ProviderIdentity, tenant_id: str
) -> Response:
    bind_tenant(session, tenant_id)
    try:
        ensure_active(session, tenant_id)  # nobody signs in to a suspended organisation (TEMPA-055)
    except TenantInactive as exc:
        return _fail(settings, pending, "suspended", str(exc), 403)
    effective = tenant_settings.load(session, settings, tenant_id)
    if refused := login_refusal(effective.policy, identity.provider, identity.mfa):
        # The tenant's login policy (TEMPA-067), before anything is created there: no user, no accepted
        # invite, no domain join. On the device page the code stays pending for another login.
        log.info("%s sign-in refused by the login policy of tenant %s", identity.provider, tenant_id)
        return _fail(settings, pending, refused.reason, refused.message, 403)
    try:
        # Only a membership, an accepted invite or a domain join admits; anything else waits (TEMPA-216).
        result = sign_in(session, identity, tenant_id, admitted=False)
    except SignInConflict as exc:
        session.rollback()
        return _fail(settings, pending, "conflict", str(exc), 409)
    user = result.user
    if identity.provider == "oidc" and settings.oidc_group_roles(tenant_id):
        # The home tenant's directory (TEMPA-336): its groups replace the person's group roles, as Entra's do.
        changes = sync_group_roles(session, tenant_id, user, identity.groups)
        record_role_changes(session, user, changes, actor="oidc-sync")
    session.commit()
    log.info("%s sign-in of user %s into tenant %s", identity.provider, user.id, tenant_id)
    waiting = not_admitted(session, user)
    # tempa-web keeps a sign-in through an invite link (TEMPA-216): its /invite page accepts the invite with
    # it, and until then every route refuses it. Everything else that is not admitted gets nothing.
    if waiting is not None and not (waiting.reason == "invite_pending" and pending.get("flow") == "web"):
        log.info(
            "sign-in of user %s into tenant %s: not admitted yet (%s)", user.id, tenant_id, waiting.reason
        )
        if pending.get("flow") == "device":
            deny_authorization(session, pending.get("device"))
        return _fail(settings, pending, waiting.reason, waiting.message, 403)
    if pending.get("flow") == "device":
        auth = pending_authorization(session, auth_id=pending.get("device"))
        if auth is None:
            return _expired(settings)
        approved = approve_authorization(
            session, settings, auth, user, provider=identity.provider, mfa=identity.mfa
        )
        return _drop_state(approved, settings)
    if pending.get("flow") == "mcp":
        from tempa_api.routes.mcp_oauth import consent_page  # builds on this module

        return consent_page(session, settings, pending, user, identity.provider, mfa=identity.mfa)
    claims = new_sign_in(
        settings,
        user_id=user.id,
        tenant_id=tenant_id,
        account_id=result.account.id,
        provider=identity.provider,
        identity=identity.subject,
        email=user.email,
        mfa=identity.mfa,
        session_seconds=effective.session_hours * 3600,
    )
    code = issue_login_code(
        settings,
        claims,
        code_challenge=str(pending["web_challenge"]),
        accepted=[a.json() for a in result.accepted],
    )
    query = urlencode({"code": code, "state": pending["web_state"]})
    return _drop_state(RedirectResponse(f"{web_callback(settings)}?{query}", status_code=303), settings)


# --- add a login (TEMPA-212) -----------------------------------------------------------------------------

LINK_PAGE_PATH = "/settings/logins"
"""tempa-web's *Your logins* page, where an added login (or a cancelled one) comes back to."""


def link_pending(settings: Settings, provider: str, link: str) -> dict[str, Any] | HTMLResponse:
    """The pending sign-in of *Add a login* (`POST /v1/me/logins/start`): the signed link request names the
    account, user and tenant the login is added to. An error page when it is forged or expired."""
    try:
        request = decode_link_request(settings, link)
    except InvalidUserToken:
        return page(
            "Cannot add the login",
            "<p>This request has expired. Start again from Your logins in Tempa.</p>",
            400,
        )
    return {"provider": provider, "flow": "link", "link": asdict(request)}


def link_confirmation(
    session: Session, settings: Settings, pending: dict[str, Any], identity: ProviderIdentity
) -> Response:
    """After the provider's sign-in: ask the person to confirm the login goes to this account. A link request
    someone else made for their own account would otherwise add the visitor's login to theirs."""
    link = LinkRequest(**pending["link"])
    bind_tenant(session, link.tenant_id)
    user = session.get(User, uuid.UUID(link.user_id))
    if user is None or str(user.account_id) != link.account_id:
        return _expired(settings)
    confirm = secrets.token_urlsafe(24)
    pending |= {"login": asdict(identity), "confirm": confirm}
    label = PROVIDER_LABELS.get(identity.provider, identity.provider)
    body = (
        f"<p>Add your <strong>{html.escape(label)}</strong> login <strong>{html.escape(identity.email)}"
        f"</strong> to the Tempa account of <strong>{html.escape(user.email)}</strong>?</p>"
        "<p>After this, signing in with it opens that account. Only continue if you started this from Your "
        "logins in Tempa yourself.</p>"
        '<form method="post" action="/v1/auth/link/confirm"><input type="hidden" name="confirm" '
        f'value="{html.escape(confirm)}"><input type="hidden" name="decision" value="add">'
        '<button type="submit" class="provider">Add this login</button></form>'
        '<form method="post" action="/v1/auth/link/confirm"><input type="hidden" name="confirm" '
        f'value="{html.escape(confirm)}"><input type="hidden" name="decision" value="cancel">'
        '<button type="submit" class="provider">Cancel</button></form>'
    )
    response = page("Add a login?", body)
    _set_state(response, settings, pending)
    return response


PROVIDER_LABELS = {
    "entra": "Microsoft",
    "google": "Google",
    "github": "GitHub",
    "oidc": "single sign-on",
    "email": "e-mail",
}


def _back_to_logins(settings: Settings, **query: str) -> Response:
    target = f"{settings.web_url.rstrip('/')}{LINK_PAGE_PATH}"
    return _drop_state(RedirectResponse(f"{target}?{urlencode(query)}", status_code=303), settings)


@router.post("/v1/auth/link/confirm", response_model=None, dependencies=BROWSER_LIMIT)
def confirm_link(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    confirm: Annotated[str, Form(max_length=64)],
    decision: Annotated[str, Form(max_length=16)],
) -> Response:
    """The confirmation page's answer (TEMPA-212): only from Tempa's own page, in the browser of the sign-in
    (its cookie), with the one-time value the page carries. Adds the login (`account.login_added`)."""
    if cross_site(request):
        return cross_site_page()
    pending = _read_state(request, settings)
    if (
        pending is None
        or pending.get("flow") != "link"
        or "login" not in pending
        or not hmac.compare_digest(str(pending.get("confirm", "")), confirm)
    ):
        return _expired(settings, drop=False)
    if decision != "add":
        return _back_to_logins(settings, link="cancelled")
    link = LinkRequest(**pending["link"])
    identity = pending_identity(pending["login"])
    bind_tenant(session, link.tenant_id)
    user = session.get(User, uuid.UUID(link.user_id))
    if user is None or str(user.account_id) != link.account_id:
        return _expired(settings)
    try:
        add_login(session, uuid.UUID(link.account_id), identity)
    except LoginError as exc:
        session.rollback()
        return _drop_state(
            page("Cannot add the login", f"<p>{html.escape(str(exc))}</p>", exc.status), settings
        )
    audit.record(
        session,
        tenant_id=link.tenant_id,
        actor=user.email,
        action=audit.Action.ACCOUNT_LOGIN_ADDED,
        target=link.account_id,
        details={"provider": identity.provider},
    )
    session.commit()
    log.info("login %s added to account %s", identity.provider, link.account_id)
    return _back_to_logins(settings, added=identity.provider)


# --- the token endpoint (tempa-web's server) ------------------------------------------------------------


def _user_json(user: User) -> dict[str, Any]:
    return {"id": str(user.id), "email": user.email, "name": user.name}


@router.post("/v1/auth/token", response_model=None)
def token(
    settings: SettingsDep,
    session: SessionDep,
    logins: LoginProvidersDep,
    grant_type: Annotated[str, Form()],
    code: Annotated[str | None, Form(max_length=4096)] = None,
    code_verifier: Annotated[str | None, Form(max_length=128)] = None,
    refresh_token: Annotated[str | None, Form(max_length=4096)] = None,
) -> dict[str, Any] | JSONResponse:
    """tempa-web's server redeems a login code (with its PKCE verifier) for a user access token and refresh
    token, and renews the access token with the refresh token until the sign-in ends. Every answer checks the
    user still exists in its tenant and the tenant is active.

    TEMPA-229: a login code works once on every replica (Postgres); the sign-in gets a server-side session
    (`sid`); every refresh gives a new refresh token and the old one stops working, and presenting an old one
    again ends the session (a copy is in use); a signed-out session refreshes no more."""
    if not logins and not settings.email_login_on():
        raise HTTPException(404, "Not Found")
    accepted: list[dict[str, Any]] = []

    def spend(jti: str, expires_at: int) -> bool:
        return user_sessions.spend_code(session, jti, expires_at)

    try:
        if grant_type == "authorization_code" and code:
            claims, accepted = redeem_login_code(settings, code, code_verifier or "", spend)
        elif grant_type == "refresh_token" and refresh_token:
            claims = verify_refresh_token(settings, refresh_token)
        else:
            return oauth_error("unsupported_grant_type", "use the authorization_code or refresh_token grant")
    except InvalidUserToken as exc:
        return oauth_error("invalid_grant", str(exc), 400 if grant_type == "authorization_code" else 401)
    bind_tenant(session, claims.tenant_id)
    try:
        ensure_active(session, claims.tenant_id)
    except TenantInactive as exc:
        return oauth_error("access_denied", str(exc), 403)
    user = session.get(User, claims.user_id)
    if user is None or user.tenant_id != claims.tenant_id or user.account_id != claims.account_id:
        return oauth_error("invalid_grant", "the user no longer exists", 401)
    # The tenant's login policy as it is now (TEMPA-067): a login it no longer allows, or no proven MFA where
    # it requires it, ends the sign-in; a shorter `session_hours` ends it earlier.
    effective = tenant_settings.load(session, settings, claims.tenant_id)
    if refused := login_refusal(effective.policy, claims.provider, claims.mfa):
        return oauth_error("invalid_grant", refused.message, 401)
    claims = claims.capped(effective.session_hours * 3600)
    try:
        if claims.session_id is None:
            # A new sign-in, or a refresh token from before TEMPA-229: the session starts here.
            claims = dataclasses.replace(
                claims, session_id=user_sessions.start(session, claims.session_expires_at)
            )
            refresh_id = user_sessions.rotate(session, claims.session_id or "", None)
        else:
            grace = timedelta(seconds=settings.refresh_grace_seconds)
            refresh_id = user_sessions.rotate(session, claims.session_id, claims.token_id, grace)
        body = issue_user_tokens(settings, claims, refresh_id=refresh_id)
    except (InvalidUserToken, user_sessions.SessionEnded) as exc:
        session.rollback()
        return oauth_error("invalid_grant", str(exc), 401)
    session.commit()
    return body | {
        "tenant": claims.tenant_id,
        "user": _user_json(user),
        "accepted": accepted,
        # When the sign-in ends (epoch seconds, TEMPA-067): tempa-web's session cookie ends with it.
        "session_expires_at": claims.session_expires_at,
    }


@router.post("/v1/auth/logout")
def logout(request: Request, settings: SettingsDep, session: SessionDep) -> dict[str, Any]:
    """Sign out of a Tempa-issued sign-in (TEMPA-229): tempa-web's server calls this with the session's access
    or refresh token before it drops its cookies. The session is revoked: its access tokens are refused at
    once and its refresh token renews nothing. A Microsoft sign-in has no Tempa session; tempa-web drops its
    cookies either way. 401 without a valid Tempa token."""
    token = bearer_token(request)
    try:
        claims = verify_user_token(settings, token)
    except InvalidUserToken:
        try:
            claims = verify_refresh_token(settings, token)
        except InvalidUserToken as exc:
            raise HTTPException(401, "not a Tempa sign-in token") from exc
    revoked = claims.session_id is not None and user_sessions.revoke(session, claims.session_id)
    session.commit()
    if revoked:
        log.info("sign-in session of user %s ended (signed out)", claims.user_id)
    return {"revoked": revoked}
