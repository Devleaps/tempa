"""OAuth 2.0 device authorization grant (RFC 8628) for `tempa login`, and device administration.

1. The CLI calls POST /v1/device/code and shows the user code and the verification URL.
2. The developer opens /device, enters the code, signs in with Entra (or Google or GitHub, TEMPA-062, which
   continue in `routes/signin.py`, or an e-mail link or code, TEMPA-063, `routes/email_signin.py`); the
   authorization is bound to them.
3. The CLI polls POST /v1/device/token until it receives a device-bound access token and refresh token,
   for the tenant the person confirmed on the page: a poll naming another `tenant` is refused (#579). A
   device token is always for exactly one tenant.

Which tenant the sign-in on the verification page approves the device for (TEMPA-113), first match wins:
the tenant asked for with the code (`tenant` on POST /v1/device/code, `tempa login --tenant`; the page names
it, and the person must belong there, hold an invite for a verified address there, or may join through its
verified domain), the tenant of the sign-in's Entra directory, then (`services/signin_tenant.py`, as for
Google and GitHub) the account's only tenant, or the one the person chooses on a page among their tenants.
"""

import hmac
import html
import logging
import secrets
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from tempa_api import audit, ratelimit
from tempa_api.auth.deps import require_any, revoked_message
from tempa_api.auth.entra import InvalidToken, entra_identity
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.oidc import CodeExchanger, EntraOidc, pkce_pair
from tempa_api.auth.principal import Path, Permission, Principal
from tempa_api.auth.providers import LoginProvider, get_login_providers
from tempa_api.auth.tokens import (
    hash_secret,
    issue_access_token,
    new_secret,
    new_user_code,
    normalize_user_code,
)
from tempa_api.auth.user_tokens import InvalidUserToken, decode_device_binding, encode_device_binding
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Device, DeviceAuthorization, RefreshToken, Tenant, User
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.routes.secrets import get_kek
from tempa_api.secret_store import KekProvider
from tempa_api.services import mcp_sign_in, tenant_settings
from tempa_api.services.accounts import SignInConflict
from tempa_api.services.demo import is_demo
from tempa_api.services.devices import device_of, parse_installation_id
from tempa_api.services.login_policy import LoginPolicy, mfa_proven_entra
from tempa_api.services.login_policy import refusal as login_refusal
from tempa_api.services.mcp_sign_in_http import OAuthHttp, OAuthHttpDep
from tempa_api.services.signin_tenant import entra_email_verified
from tempa_api.services.tenant_status import TenantInactive, ensure_active
from tempa_api.services.tree import node_paths
from tempa_api.services.users import principal_for, record_role_changes, sync_entra_user
from tempa_api.tenancy import NoTenant, is_tenant_id, outside_pin, tenant_for_entra

log = logging.getLogger(__name__)
router = APIRouter(tags=["device"])

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
SLOW_DOWN_STEP = 5


@lru_cache
def _oidc(tenant_id: str, client_id: str, client_secret: str, multi_tenant: bool) -> EntraOidc:
    return EntraOidc(tenant_id, client_id, client_secret, multi_tenant=multi_tenant)


def get_code_exchanger(settings: SettingsDep) -> CodeExchanger | None:
    """Entra for the device page, or None when it is not configured (Google or GitHub may be, TEMPA-062).
    With `TEMPA_ENTRA_MULTI_TENANT` it signs in through the `organizations` authority (TEMPA-061)."""
    if not (settings.entra_tenant_id and settings.entra_client_id and settings.entra_client_secret):
        return None
    return _oidc(
        settings.entra_tenant_id,
        settings.entra_client_id,
        settings.entra_client_secret,
        settings.entra_multi_tenant,
    )


def require_entra(exchanger: CodeExchanger | None) -> CodeExchanger:
    if exchanger is None:
        raise HTTPException(503, "Entra sign-in for the device page is not configured")
    return exchanger


ExchangerDep = Annotated[CodeExchanger | None, Depends(get_code_exchanger)]
LoginProvidersDep = Annotated[dict[str, LoginProvider], Depends(get_login_providers)]
DeviceRevoker = Annotated[Principal, Depends(require_any(Permission.DEVICE_REVOKE))]


MAX_CODE_ENTRIES = 5
"""How often one user code may be entered on /device before it is refused (TEMPA-235)."""


def now() -> datetime:
    return datetime.now(UTC)


def oauth_error(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status)


def verification_uri(settings: Settings) -> str:
    return f"{settings.public_url.rstrip('/')}/device"


def callback_uri(settings: Settings) -> str:
    return f"{settings.public_url.rstrip('/')}/device/callback"


# --- 1. device code ------------------------------------------------------------------------------------


def ip_limited(name: ratelimit.IpLimit) -> Callable[[Request, Settings], None]:
    """Counts the request against its client address's `name` limit; 429 with Retry-After when it does not
    fit (TEMPA-056). Nobody is signed in yet on these endpoints, so the address is all there is to key on."""

    def dependency(request: Request, settings: SettingsDep) -> None:
        refusal = ratelimit.ip_refusal(request, settings, name)
        if refusal is not None:
            raise ratelimit.too_many(refusal)

    return dependency


@router.post("/v1/device/code", dependencies=[Depends(ip_limited("device_code"))], response_model=None)
def device_code(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    client_id: Annotated[str, Form()] = "tempa-cli",
    device_name: Annotated[str | None, Form()] = None,
    os: Annotated[str | None, Form()] = None,
    tenant: Annotated[
        str | None,
        Form(max_length=64, description="`tempa login --tenant`: approve the device for this tenant only"),
    ] = None,
    installation_id: Annotated[
        str | None,
        Form(
            max_length=64,
            description="the random UUID (version 4) of this installation of the CLI: the login replaces the "
            "same user's previous one there; absent from an older CLI",
        ),
    ] = None,
) -> dict[str, Any] | JSONResponse:
    requested = (tenant or "").strip() or None
    if requested is not None and not is_tenant_id(requested):
        return oauth_error("invalid_request", "tenant is not a tenant id")
    pinned = outside_pin(settings, requested)  # a dedicated installation serves one tenant (TEMPA-059)
    if pinned is not None:
        return oauth_error("invalid_request", pinned)
    try:
        installation = parse_installation_id(installation_id)
    except ValueError as exc:
        return oauth_error("invalid_request", str(exc))
    raw, digest = new_secret("tdc")
    auth = DeviceAuthorization(
        # Nobody has signed in yet, so there is no tenant: the sign-in on the verification page sets it.
        tenant_id=None,
        requested_tenant=requested,
        device_code_hash=digest,
        user_code=new_user_code(),
        device_name=(device_name or "")[:200] or None,
        os=(os or "")[:64] or None,
        installation_id=installation,
        # Shown on the confirmation page (TEMPA-211): where the code was asked for, not where it is used.
        requested_ip=ratelimit.client_address(request, settings.trusted_proxy_hops)[:64],
        expires_at=now() + timedelta(seconds=settings.device_code_ttl_seconds),
    )
    # A pending authorization has no tenant, so only the system context can write (and later find) it.
    with system_context(session, "device authorization: new code"):
        session.add(auth)
        session.commit()
    uri = verification_uri(settings)
    return {
        "device_code": raw,
        "user_code": auth.user_code,
        "verification_uri": uri,
        "verification_uri_complete": f"{uri}?user_code={auth.user_code}",
        "expires_in": settings.device_code_ttl_seconds,
        "interval": auth.interval,
    } | ({"tenant": requested} if requested else {})


# --- 2. verification page ------------------------------------------------------------------------------


# The Tempa mark (docs/Tempa-visuals/mark/svg/tempa-mark-red.svg). The favicon files are served by tempa-web
# on the same host.
MARK = (
    '<svg class="mark" viewBox="0 0 100 70" aria-hidden="true"><g fill="#FF4648">'
    '<rect x="0" y="0" width="100" height="10"/><rect x="30" y="15" width="70" height="10"/>'
    '<rect x="55" y="30" width="20" height="10"/><rect x="45" y="45" width="40" height="10"/>'
    '<rect x="30" y="60" width="70" height="10"/></g></svg>'
)


def page(title: str, body: str, status: int = 200, *, head: str = "") -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">{head}
<title>{html.escape(title)} · Tempa</title>
<link rel="icon" href="/favicon.ico" sizes="48x48"><link rel="icon" href="/favicon.svg" type="image/svg+xml">
<meta name="theme-color" content="#282E24">
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:28rem;margin:4rem auto;padding:0 1rem;color:#111;
background:#fff}}@media(prefers-color-scheme:dark){{body{{color:#eee;background:#111}}}}
.mark{{display:block;height:1.75rem;width:auto}}
input,button{{font:inherit;padding:.5rem .75rem}}input{{letter-spacing:.2em;text-transform:uppercase}}
.err{{color:#b00020}}.provider,.tenant{{display:block;width:100%;margin-top:.5rem;text-align:left}}
label.also{{display:block;margin-top:.75rem}}
input.addr{{display:block;width:100%;box-sizing:border-box;letter-spacing:normal;text-transform:none}}</style></head><body>{MARK}<h1>{html.escape(title)}</h1>{body}</body></html>""",
        status_code=status,
    )


def code_form(user_code: str = "", error: str | None = None) -> str:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""{err}<p>Enter the code shown by <code>tempa login</code> in your terminal.</p>
<form method="post" action="/device"><input name="user_code" value="{html.escape(user_code)}"
 placeholder="XXXX-XXXX" autocomplete="off" autofocus required>
<button type="submit">Continue</button></form>"""


def _pending(session: Session, user_code: str) -> DeviceAuthorization | None:
    auth = session.scalar(
        select(DeviceAuthorization).where(DeviceAuthorization.user_code == normalize_user_code(user_code))
    )
    if auth is None or auth.status != "pending" or auth.expires_at < now():
        return None
    return auth


def page_refused(request: Request, settings: Settings) -> HTMLResponse | None:
    """The /device pages' limit per client address (TEMPA-056), answered as a page a browser can show."""
    refusal = ratelimit.ip_refusal(request, settings, "device_page")
    if refusal is None:
        return None
    response = page(
        "Too many requests",
        f"<p>Too many sign-in attempts from your network. Try again in {refusal.retry_after} seconds.</p>",
        429,
    )
    response.headers["Retry-After"] = str(refusal.retry_after)
    return response


BIND_COOKIE = "tempa_device"
"""The device binding (TEMPA-211): which device authorization this browser entered the code for on Tempa's own
device page. Signed (`auth/user_tokens.py`), httpOnly, SameSite=Lax, for the whole host: the sign-in callbacks
(`/device/callback`, `/v1/auth/*`) and the confirmation (`/device/confirm`) read it."""


def cross_site(request: Request) -> bool:
    """Browsers say where a request comes from in `Sec-Fetch-Site`, across redirects. Another site may not
    start a device sign-in or confirm a device in a visitor's browser (TEMPA-211); a request without the
    header (an old browser, a script) is let through, the binding and the confirmation still apply."""
    return request.headers.get("sec-fetch-site", "").lower() == "cross-site"


def cross_site_page() -> HTMLResponse:
    return page(
        "Sign-in refused",
        "<p>Another website tried to connect a device in your name. Nothing was connected.</p>"
        "<p>To connect your own device, run <code>tempa login</code> and enter its code on this page.</p>",
        403,
    )


def bind_browser(response: Response, settings: Settings, auth: DeviceAuthorization) -> None:
    """This browser entered the code: it alone may sign in for it and confirm the device (TEMPA-211)."""
    ttl = int((auth.expires_at - now()).total_seconds())
    response.set_cookie(
        BIND_COOKIE,
        encode_device_binding(settings, str(auth.id), ttl),
        max_age=max(ttl, 1),
        path="/",
        secure=settings.public_url.startswith("https://"),
        httponly=True,
        samesite="lax",
    )


def browser_bound(request: Request, settings: Settings, auth_id: object) -> bool:
    """Whether this browser entered the code of device authorization `auth_id` on the device page."""
    value = request.cookies.get(BIND_COOKIE)
    if not value:
        return False
    try:
        return hmac.compare_digest(decode_device_binding(settings, value), str(auth_id))
    except InvalidUserToken:
        return False


def unbound_page() -> HTMLResponse:
    return page(
        "Sign-in refused",
        "<p>This sign-in was not started on this browser's device page, so it cannot connect a device. "
        "Nothing was connected.</p><p>To connect your own device, run <code>tempa login</code> and enter its "
        "code at <code>/device</code> in this browser.</p>",
        403,
    )


@router.get("/device", response_class=HTMLResponse)
def device_page(
    request: Request, settings: SettingsDep, user_code: Annotated[str, Query()] = ""
) -> HTMLResponse:
    return page_refused(request, settings) or page("Connect a device", code_form(user_code))


def provider_form(user_code: str, providers: list[tuple[str, str]], *, email: bool = False) -> str:
    """The sign-in choice after the code (TEMPA-062): one button per configured login, and with the e-mail
    sign-in (TEMPA-063) an address field that asks for a link and code."""
    code = html.escape(normalize_user_code(user_code))
    buttons = "".join(
        f'<form method="post" action="/device"><input type="hidden" name="user_code" value="{code}">'
        f'<input type="hidden" name="provider" value="{html.escape(name)}">'
        f'<button type="submit" class="provider">Sign in with {html.escape(label)}</button></form>'
        for name, label in providers
    )
    if email:
        action = html.escape(f"/v1/auth/email/start?{urlencode({'device': normalize_user_code(user_code)})}")
        buttons += (
            f'<form method="post" action="{action}"><p>{"Or get" if providers else "Get"} a sign-in link by '
            'e-mail:</p><input class="addr" type="email" name="email" placeholder="you@company.com" '
            'autocomplete="email" required><button type="submit" class="provider">E-mail me a sign-in link'
            "</button></form>"
        )
    return f"<p>Code <code>{code}</code>. Sign in with the account you use for Tempa.</p>{buttons}"


def connecting(device: str, tenant_id: str) -> str:
    """Which device goes to which tenant, for a code that asked for one (`tempa login --tenant`, TEMPA-113).
    The tenant id as the code gave it, never the tenant's name (TEMPA-235): before sign-in anyone can make a
    code for any id, so the page must not tell whether a tenant exists or what it is called."""
    return (
        f"<p>Connecting <strong>{html.escape(device)}</strong> to "
        f"<strong>{html.escape(tenant_id)}</strong>.</p>"
        "<p>Sign in with the account you use there. Only a member of this tenant can connect a device to "
        "it.</p>"
    )


def confirm_form(user_code: str) -> str:
    """With Entra as the only login, the button that continues to it after `connecting`."""
    return (
        f'<form method="post" action="/device"><input type="hidden" name="user_code" '
        f'value="{html.escape(normalize_user_code(user_code))}"><input type="hidden" name="provider" '
        'value="entra"><button type="submit" class="provider">Sign in</button></form>'
    )


@router.post("/device", response_model=None)
def device_submit(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    exchanger: ExchangerDep,
    logins: LoginProvidersDep,
    user_code: Annotated[str, Form()],
    provider: Annotated[str | None, Form(max_length=32)] = None,
) -> HTMLResponse | RedirectResponse:
    """With Entra as the only login, straight on to Entra (as before TEMPA-062). With Google or GitHub
    configured too, the page first asks which login to use; Google and GitHub continue at
    `/v1/auth/<provider>/start` (`routes/signin.py`). A code that asked for a tenant (TEMPA-113) first says
    which tenant the device is for."""
    if refused := page_refused(request, settings):
        return refused
    if cross_site(request):
        # Another site posting a code here would sign the visitor in for the attacker's device (TEMPA-211).
        return cross_site_page()
    with system_context(session, "device authorization: enter code"):
        auth = _pending(session, user_code)
        if auth is None:
            return page("Connect a device", code_form(user_code, "That code is unknown or has expired."), 400)
        auth.entries += 1
        if auth.entries > MAX_CODE_ENTRIES:
            # One code is entered once or twice by its owner; many entries are someone else trying it
            # (TEMPA-235). Refused for good: `tempa login` makes a new one.
            auth.status = "denied"
            session.commit()
            return page(
                "Connect a device",
                code_form("", "That code was entered too often. Run tempa login again."),
                400,
            )
        session.commit()  # counted whatever happens next
    response = _next_step(session, settings, exchanger, logins, auth, user_code, provider)
    bind_browser(response, settings, auth)
    return response


def _next_step(
    session: Session,
    settings: Settings,
    exchanger: CodeExchanger | None,
    logins: dict[str, LoginProvider],
    auth: DeviceAuthorization,
    user_code: str,
    provider: str | None,
) -> HTMLResponse | RedirectResponse:
    """After a code was entered: the choice of login, the tenant it is for, or on to the login."""
    requested = auth.requested_tenant
    intro = connecting(auth.device_name or "your device", requested) if requested is not None else ""
    email = settings.email_login_on()
    if provider is None and (logins or email):
        choices = ([("entra", "Microsoft")] if exchanger is not None else []) + [
            (p.name, p.label) for p in logins.values()
        ]
        return page("Connect a device", intro + provider_form(user_code, choices, email=email))
    if provider is None and requested is not None:
        return page("Connect a device", intro + confirm_form(user_code))
    if provider is not None and provider != "entra":
        if provider not in logins:
            raise HTTPException(404, "unknown sign-in provider")
        query = urlencode({"device": normalize_user_code(user_code)})
        return RedirectResponse(f"/v1/auth/{provider}/start?{query}", status_code=303)
    entra = require_entra(exchanger)
    with system_context(session, "device authorization: enter code"):
        verifier, challenge = pkce_pair()
        auth.oidc_state = secrets.token_urlsafe(24)
        auth.oidc_nonce = secrets.token_urlsafe(24)
        auth.pkce_verifier = verifier
        session.commit()
    url = entra.authorize_url(
        redirect_uri=callback_uri(settings),
        state=auth.oidc_state,
        nonce=auth.oidc_nonce,
        code_challenge=challenge,
    )
    return RedirectResponse(url, status_code=303)


def refused_page(message: str, status: int = 403) -> HTMLResponse:
    return page("Sign-in refused", f"<p>{html.escape(message)}</p>", status)


@router.get("/device/callback", response_class=HTMLResponse)
def device_callback(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    exchanger: ExchangerDep,
    state: str = "",
    code: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> Response:
    if refused := page_refused(request, settings):
        return refused
    entra = require_entra(exchanger)
    with system_context(session, "device authorization: sign-in callback"):
        auth = session.scalar(select(DeviceAuthorization).where(DeviceAuthorization.oidc_state == state))
        if not state or auth is None or auth.status != "pending" or auth.expires_at < now():
            return page(
                "Sign-in failed",
                "<p>This sign-in link has expired. Run <code>tempa login</code> again.</p>",
                400,
            )
        if not browser_bound(request, settings, auth.id):
            # Microsoft's answer for a code entered in another browser (TEMPA-211): someone sent this browser
            # their sign-in link. It stays pending and is not cancelled: that would let them deny real logins.
            return unbound_page()
        if error or not code:
            auth.status = "denied"
            session.commit()
            reason = html.escape(error_description or error or "no code returned")
            return page("Sign-in cancelled", f"<p>The device was not connected: {reason}</p>", 400)
    try:
        claims = entra.exchange(
            code=code,
            redirect_uri=callback_uri(settings),
            code_verifier=auth.pkce_verifier or "",
            nonce=auth.oidc_nonce or "",
        )
    except InvalidToken as exc:
        return page("Sign-in failed", f"<p>{html.escape(str(exc))}</p>", 400)
    requested = auth.requested_tenant
    mfa = mfa_proven_entra(claims.auth_methods, claims.auth_contexts, settings.entra_mfa_auth_contexts)
    try:
        tenant_id = tenant_for_entra(session, settings, claims.tenant_id)
    except NoTenant as exc:
        if exc.ambiguous:
            # Stays pending: the developer may still sign in with an account of a connected directory.
            return refused_page(str(exc))
        # A directory no tenant claims (Microsoft for any organisation, TEMPA-061): the tenant is chosen as
        # for a Google or GitHub login (memberships, verified domain; a choice page for several), without the
        # directory's groups.
        verified = entra_email_verified(session, claims, directory_tenant=None)
        login = entra_identity(claims, email_verified=verified, mfa=mfa)
        return _continue_elsewhere(session, settings, auth, login, unassigned=None if requested else exc)
    if requested is not None and requested != tenant_id:
        # Asked for another tenant than the directory's (TEMPA-113): the person's tenant there, or a refusal.
        verified = entra_email_verified(session, claims, directory_tenant=tenant_id)
        login = entra_identity(claims, email_verified=verified, mfa=mfa)
        return _continue_elsewhere(session, settings, auth, login)
    bind_tenant(session, tenant_id)  # the user and their roles are synced inside their tenant
    try:
        ensure_active(session, tenant_id)
    except TenantInactive as exc:
        # Stays pending, like an unknown directory: nobody signs in to a suspended organisation (TEMPA-055).
        return refused_page(str(exc))
    if policy_refused := tenant_settings.login_refusal(session, settings, tenant_id, "entra", mfa):
        # Stays pending as well: the person may still sign in with a login the tenant allows (TEMPA-067).
        return refused_page(str(policy_refused))
    verified = entra_email_verified(session, claims, directory_tenant=tenant_id)
    try:
        user, changes = sync_entra_user(session, tenant_id, claims, email_verified=verified)
    except SignInConflict as exc:
        return refused_page(str(exc), 409)
    record_role_changes(session, user, changes)
    session.flush()
    return approve_authorization(session, settings, auth, user, provider="entra", mfa=mfa)


def _continue_elsewhere(
    session: Session,
    settings: Settings,
    auth: DeviceAuthorization,
    login: ProviderIdentity,
    *,
    unassigned: NoTenant | None = None,
) -> Response:
    """An Entra sign-in on the device page whose tenant is not simply its directory's: the code asked for
    another tenant (TEMPA-113), or the directory belongs to none (TEMPA-061). The tenant is chosen in the one
    order every login uses (`services/signin_tenant.py`): the tenant asked for, else the account's
    memberships (a choice page for several), else a verified domain. Imported here: routes.signin builds on
    this module."""
    from tempa_api.routes.signin import continue_sign_in

    pending: dict[str, Any] = {"provider": "entra", "flow": "device", "device": str(auth.id)}
    if auth.requested_tenant is not None:
        pending["tenant"] = auth.requested_tenant
    return continue_sign_in(session, settings, pending, login, unassigned=unassigned)


def deny_authorization(session: Session, auth_id: str | None) -> None:
    """The sign-in for a device code was refused for good (TEMPA-113: not a member of the tenant the code
    asked for): the CLI's next poll gets `access_denied` instead of waiting for the code to expire."""
    auth = pending_authorization(session, auth_id=auth_id)
    if auth is None:
        return
    with system_context(session, "device authorization: refuse"):
        auth.status = "denied"
        auth.requested_ip = auth.confirm_hash = None
        session.commit()


def approve_authorization(
    session: Session, settings: Settings, auth: DeviceAuthorization, user: User, *, provider: str, mfa: bool
) -> HTMLResponse:
    """Bind a pending authorization to the person who signed in on the page, in their tenant (Entra here,
    Google and GitHub in `routes/signin.py`), and ask them to confirm the device (TEMPA-211): only a POST from
    the confirmation page, in the browser that entered the code, approves it (`confirm_device`); the CLI's
    next poll then collects the tokens. The login (`provider`, `mfa`) goes on to the device, for the tenant's
    login policy at every refresh (TEMPA-067)."""
    token = secrets.token_urlsafe(32)
    # The authorization still has no tenant until this update gives it one; it stays pending until confirmed.
    with system_context(session, "device authorization: signed in"):
        auth.tenant_id = user.tenant_id
        auth.user_id = user.id
        auth.login_provider = provider
        auth.login_mfa = mfa
        auth.confirm_hash = hash_secret(token)
        auth.oidc_state = None
        session.commit()
    tenant = session.get(Tenant, user.tenant_id)  # the session is bound to the user's tenant: its own row
    principal = principal_for(session, settings, user, via="device", config_roles=provider == "entra")
    offer = mcp_sign_in.missing(session, settings, principal)
    return page("Connect this device?", confirmation(auth, user, tenant, token, offer))


def also_connect(offer: list[mcp_sign_in.PerUser]) -> str:
    """The step that chains into signing in to the per-user MCP endpoints the person has not connected
    (TEMPA-283), ticked by default."""
    if not offer:
        return ""
    names = " and ".join(
        html.escape(f"{e.description} ({e.name})" if e.description else e.name) for e in offer
    )
    return (
        f'<label class="also"><input type="checkbox" name="connect" value="1" checked> Also connect {names}: '
        "sign in there once, so your coding agent sees what you may see.</label>"
    )


def confirmation(
    auth: DeviceAuthorization,
    user: User,
    tenant: Tenant | None,
    token: str,
    offer: list[mcp_sign_in.PerUser] | None = None,
) -> str:
    """What the person confirms (TEMPA-211): which device asked, from where and when, for which tenant; and
    whether to go on to the MCP servers they sign in to themselves (TEMPA-283)."""
    name = html.escape(auth.device_name or "An unnamed device")
    system = f" ({html.escape(auth.os)})" if auth.os else ""
    where = html.escape(tenant.name if tenant is not None else user.tenant_id)
    asked = auth.created_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") if auth.created_at else "just now"
    hidden = (
        f'<input type="hidden" name="authorization" value="{auth.id}">'
        f'<input type="hidden" name="token" value="{html.escape(token)}">'
    )
    return (
        f"<p>You are signed in as <strong>{html.escape(user.email)}</strong>.</p>"
        f"<p>Connect <strong>{name}</strong>{system} to <strong>{where}</strong>?</p>"
        f"<p>Code <code>{html.escape(auth.user_code)}</code>, requested from "
        f"<code>{html.escape(auth.requested_ip or 'an unknown address')}</code> at {html.escape(asked)}.</p>"
        '<p class="err"><strong>Only continue if you just ran <code>tempa login</code> yourself</strong> and '
        "your terminal shows this code. If someone sent you a link or asked you to enter a code, cancel: the "
        "device would act as you in Tempa.</p>"
        f'<form method="post" action="/device/confirm">{hidden}<input type="hidden" name="decision" '
        f'value="approve"><button type="submit" class="provider">Connect this device</button>'
        f"{also_connect(offer or [])}</form>"
        f'<form method="post" action="/device/confirm">{hidden}<input type="hidden" name="decision" '
        'value="deny"><button type="submit" class="provider">Cancel</button></form>'
    )


@router.post("/device/confirm", response_model=None)
def confirm_device(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    kek: Annotated[KekProvider | None, Depends(get_kek)],
    http: OAuthHttpDep,
    authorization: Annotated[str, Form(max_length=64)],
    token: Annotated[str, Form(max_length=128)],
    decision: Annotated[str, Form(max_length=16)],
    connect: Annotated[str | None, Form(max_length=8)] = None,
) -> Response:
    """The confirmation page's answer (TEMPA-211). Approves only from Tempa's own page, in the browser that
    entered the code (the binding cookie), with the one-time token that page carries: another site cannot
    post it, and nobody else who entered the code can confirm someone else's sign-in."""
    if refused := page_refused(request, settings):
        return refused
    if cross_site(request):
        return cross_site_page()
    auth = pending_authorization(session, auth_id=authorization)
    if auth is None:
        return page(
            "Sign-in failed", "<p>This code has expired. Run <code>tempa login</code> again.</p>", 400
        )
    if not browser_bound(request, settings, auth.id):
        return unbound_page()
    if auth.confirm_hash is None or not hmac.compare_digest(auth.confirm_hash, hash_secret(token)):
        return page(
            "Sign-in refused",
            "<p>This confirmation does not belong to the latest sign-in for the code. Nothing was connected."
            "</p>",
            403,
        )
    approved = decision == "approve"
    with system_context(session, "device authorization: confirm"):
        auth.status = "approved" if approved else "denied"
        auth.confirm_hash = None
        auth.requested_ip = None
        session.commit()
    name = html.escape(auth.device_name or "your device")
    if not approved or auth.tenant_id is None:
        response = page("Device not connected", f"<p>{name} was not connected. You can close this tab.</p>")
    else:
        bind_tenant(session, auth.tenant_id)  # the person's own tenant: its name and their address
        tenant = session.get(Tenant, auth.tenant_id)
        user = session.get(User, auth.user_id) if auth.user_id else None
        where = html.escape(tenant.name if tenant is not None else auth.tenant_id)
        email = html.escape(user.email if user is not None else "you")
        connected = f"<p>{name} is now signed in as <strong>{email}</strong> in <strong>{where}</strong>.</p>"
        if connect and user is not None:
            # Chains on into the MCP servers the person signs in to themselves (TEMPA-283).
            principal = principal_for(
                session, settings, user, via="device", config_roles=auth.login_provider == "entra"
            )
            response = device_chain(
                session, kek, http, settings, principal, secrets.token_urlsafe(32), before=connected
            )
        else:
            response = page(
                "Device connected", f"{connected}<p>You can close this tab and return to your terminal.</p>"
            )
    secure = settings.public_url.startswith("https://")
    response.delete_cookie(BIND_COOKIE, path="/", secure=secure, httponly=True)
    return response


# --- connecting MCP servers right after `tempa login` (TEMPA-283) -----------------------------------------


def connections_link(settings: Settings) -> str:
    url = html.escape(f"{settings.web_url.rstrip('/')}{mcp_sign_in.CONNECTIONS_PAGE}")
    return f'<a href="{url}">Me, MCP servers</a> in Tempa'


def set_connect_binding(response: Response, settings: Settings, value: str) -> None:
    """The connect flow's browser binding (`mcp_sign_in.CONNECT_COOKIE`), read only at the callback."""
    response.set_cookie(
        mcp_sign_in.CONNECT_COOKIE,
        value,
        max_age=int(mcp_sign_in.STATE_TTL.total_seconds()),
        path=mcp_sign_in.CALLBACK_PATH,
        secure=settings.public_url.startswith("https://"),
        httponly=True,
        samesite="lax",
    )


def clear_connect_binding(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        mcp_sign_in.CONNECT_COOKIE,
        path=mcp_sign_in.CALLBACK_PATH,
        secure=settings.public_url.startswith("https://"),
        httponly=True,
    )


def onward(url: str, before: str, label: str) -> HTMLResponse:
    """Straight on to the authorization server: a refresh rather than a redirect after the form, so the page's
    `form-action` policy does not have to name every server; a link in case the refresh is blocked."""
    target = html.escape(url)
    return page(
        f"Connecting {label}",
        f"{before}<p>Connecting <strong>{html.escape(label)}</strong>: your browser goes on to sign in there."
        f'</p><p><a href="{target}">Continue to {html.escape(label)}</a></p>',
        head=f'<meta http-equiv="refresh" content="0;url={target}">',
    )


def device_chain(
    session: Session,
    kek: KekProvider | None,
    http: OAuthHttp,
    settings: Settings,
    principal: Principal,
    binding: str,
    *,
    before: str,
) -> HTMLResponse:
    """The next per-user endpoint the person has not connected, or one "All set" page. `binding` is the
    browser's connect cookie, the same for the whole chain."""
    todo = mcp_sign_in.missing(session, settings, principal)
    if not todo:
        response = page(
            "All set", f"{before}<p>All set. You can close this tab and return to your terminal.</p>"
        )
        clear_connect_binding(response, settings)
        return response
    target = todo[0]
    label = target.description or target.name
    try:
        url = mcp_sign_in.start(
            session, kek, http, settings, principal, target.name, mcp_sign_in.binding_hash(binding), "device"
        )
    except mcp_sign_in.SignInError as exc:
        session.rollback()
        log.warning("mcp sign-in: tenant %s: cannot start %s (%s)", principal.tenant_id, target.name, exc)
        return page(
            "Not connected",
            f"{before}<p>{html.escape(label)} could not be connected now: {html.escape(str(exc))}</p>"
            f"<p>Connect it later from {connections_link(settings)}. You can close this tab.</p>",
        )
    session.commit()
    response = onward(url, before, label)
    set_connect_binding(response, settings, binding)
    return response


def pending_authorization(
    session: Session, *, user_code: str | None = None, auth_id: str | None = None
) -> DeviceAuthorization | None:
    """A device authorization still waiting for its sign-in, by user code or id, for the Google and GitHub
    sign-in (TEMPA-062): it has no tenant until someone signs in, so the lookup is in the system context."""
    with system_context(session, "device authorization: provider sign-in"):
        if user_code is not None:
            return _pending(session, user_code)
        try:
            key = uuid.UUID(str(auth_id))
        except ValueError:
            return None
        auth = session.get(DeviceAuthorization, key)
        if auth is None or auth.status != "pending" or auth.expires_at < now():
            return None
        return auth


# --- 3. token ------------------------------------------------------------------------------------------


def device_login_ends(policy: LoginPolicy, logged_in_at: datetime) -> datetime | None:
    """When a device login ends under the tenant's `device_days` (TEMPA-067); None: no end of its own (each
    refresh token lives `TEMPA_REFRESH_TOKEN_TTL_DAYS`, renewed on every use)."""
    return logged_in_at + timedelta(days=policy.device_days) if policy.device_days else None


def _tokens(
    settings: Settings,
    session: Session,
    device: Device,
    user: User,
    *,
    policy: LoginPolicy | None = None,
    logged_in_at: datetime | None = None,
) -> dict[str, Any]:
    """The device's access token and a new refresh token; with the tenant's `policy` (TEMPA-067) the refresh
    token ends no later than `device_days` after `logged_in_at`. The demo (dev only) passes no policy."""
    refresh_raw, refresh_hash = new_secret("trt")
    expires = now() + timedelta(days=settings.refresh_token_ttl_days)
    ends = device_login_ends(policy, logged_in_at) if policy and logged_in_at else None
    if ends is not None:
        expires = min(expires, ends)
    session.add(RefreshToken(device_id=device.id, token_hash=refresh_hash, expires_at=expires))
    return {
        "access_token": issue_access_token(
            settings, user_id=user.id, device_id=device.id, tenant_id=user.tenant_id
        ),
        "token_type": "Bearer",
        "expires_in": settings.access_token_ttl_seconds,
        "refresh_token": refresh_raw,
        "device_id": str(device.id),
        "tenant": user.tenant_id,  # the CLI keeps one login per tenant (TEMPA-066)
        "user": {"id": str(user.id), "email": user.email, "name": user.name},
    }


@router.post("/v1/device/token", response_model=None)
def device_token(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    grant_type: Annotated[str, Form()],
    device_code: Annotated[str | None, Form()] = None,
    refresh_token: Annotated[str | None, Form()] = None,
    tenant: Annotated[
        str | None,
        Form(
            max_length=64,
            description="device_code grant: the tenant confirmed on the page; another one is refused (#579)",
        ),
    ] = None,
) -> dict[str, Any] | JSONResponse:
    refusal = ratelimit.ip_refusal(request, settings, "device_token")
    if refusal is not None:
        # 429 with RFC 8628's slow_down in the body: a polling CLI of any version backs off and keeps polling.
        response = oauth_error(
            "slow_down", f"too many requests from your network, retry in {refusal.retry_after} s", 429
        )
        response.headers["Retry-After"] = str(refusal.retry_after)
        return response
    if grant_type == DEVICE_GRANT and device_code:
        return _device_code_grant(settings, session, device_code, (tenant or "").strip() or None)
    if grant_type == "refresh_token" and refresh_token:
        return _refresh_grant(settings, session, refresh_token)
    return oauth_error("unsupported_grant_type", "use the device_code or refresh_token grant")


def _inactive(session: Session, tenant_id: str) -> JSONResponse | None:
    """The token endpoint's answer for a suspended tenant, or one being deleted (TEMPA-055), else None."""
    try:
        ensure_active(session, tenant_id)
    except TenantInactive as exc:
        return oauth_error("access_denied", str(exc), 403)
    return None


def _device_code_grant(
    settings: Settings, session: Session, device_code: str, tenant: str | None = None
) -> dict[str, Any] | JSONResponse:
    """The device is logged in to the tenant the person confirmed on the page, never another (#579). `tenant`
    (`tempa login --tenant`, which also names it with the code, TEMPA-113) only repeats that tenant; a poll
    naming another is refused and spends the code. Choosing here (TEMPA-066) let a client that holds the code
    pick a tenant the person never saw on the page."""
    current = now()
    # Polling: the authorization has no tenant until someone signs in on the verification page.
    with system_context(session, "device authorization: code polling"):
        # Locked until this poll commits: two polls after the approval log in one device, not two.
        auth = session.scalar(
            select(DeviceAuthorization)
            .where(DeviceAuthorization.device_code_hash == hash_secret(device_code))
            .with_for_update()
        )
        if auth is None:
            return oauth_error("invalid_grant", "unknown device code")
        if auth.status == "consumed":
            return oauth_error("invalid_grant", "this device code was already used")
        if auth.expires_at < current:
            return oauth_error("expired_token", "the code expired, run tempa login again")
        if auth.status == "denied":
            return oauth_error("access_denied", "the sign-in was cancelled or refused in the browser")
        if auth.status == "pending":
            too_fast = (
                auth.last_poll_at is not None
                and (current - auth.last_poll_at).total_seconds() < auth.interval
            )
            auth.last_poll_at = current
            if too_fast:
                auth.interval += SLOW_DOWN_STEP
                session.commit()
                return oauth_error("slow_down", f"poll at most every {auth.interval} seconds")
            session.commit()
            return oauth_error("authorization_pending", "waiting for the sign-in in the browser")
    if auth.tenant_id is None or auth.user_id is None:
        return oauth_error("invalid_grant", "the sign-in did not give this device a tenant")
    target = auth.tenant_id
    if tenant is not None and tenant != target:
        # Only the tenant the person confirmed on the page (#579), even one they also belong to: spent.
        with system_context(session, "device authorization: not the confirmed tenant"):
            auth.status = "denied"
            session.commit()
        return oauth_error(
            "access_denied",
            f"you confirmed this device for {target}, not {tenant}; run 'tempa login --tenant {tenant}' "
            f"and connect the device to {tenant} on the page",
        )
    bind_tenant(session, target)  # approved: the rest happens inside the tenant the device is for
    if inactive := _inactive(session, target):  # TEMPA-055
        return inactive
    user = session.get(User, auth.user_id)
    if user is None or user.tenant_id != target:
        return oauth_error("invalid_grant", "the user no longer exists")
    policy = tenant_settings.load(session, settings, target).policy
    if refused := login_refusal(policy, auth.login_provider, bool(auth.login_mfa)):
        # The tenant the device is for does not let this login in (TEMPA-067), also after --tenant.
        auth.status = "denied"  # the authorization is the tenant's now: no system context needed
        session.commit()
        return oauth_error("access_denied", str(refused))
    device = Device(
        user_id=user.id,
        name=auth.device_name,
        os=auth.os,
        last_seen_at=current,
        login_provider=auth.login_provider,
        login_mfa=auth.login_mfa,
        installation_id=auth.installation_id,
    )
    replaced = _logins_to_replace(session, user, auth.installation_id)
    if replaced:
        for reported in REPORTED:  # the same machine: what it last reported, until its next heartbeat
            setattr(device, reported, getattr(replaced[0], reported))
    session.add(device)
    session.flush()
    auth.status = "consumed"
    body = _tokens(settings, session, device, user, policy=policy, logged_in_at=current)
    audit.record(
        session,
        tenant_id=user.tenant_id,
        actor=user.email,
        action=audit.Action.DEVICE_LOGIN,
        target=str(device.id),
        channel="cli",
        details={"device_name": device.name, "os": device.os}
        | ({"requested_tenant": auth.requested_tenant} if auth.requested_tenant else {}),
    )
    for previous in replaced:
        end_login(session, previous)
        audit.record(
            session,
            tenant_id=user.tenant_id,
            actor=user.email,
            action=audit.Action.DEVICE_REPLACE,
            target=str(previous.id),
            channel="cli",
            details={"user": user.email, "device_name": previous.name, "replaced_by": str(device.id)},
        )
    session.commit()  # the new login and the end of the previous one, or neither
    return body


REPORTED = (
    "cli_version",
    "harness",
    "harness_version",
    "profile_version",
    "cache_age_seconds",
    "account_kind",
    "account_signal",
    "training_attested_at",
    "training_attested_cli",
)
"""What a heartbeat reports about the machine rather than about the login."""


def _logins_to_replace(session: Session, user: User, installation_id: uuid.UUID | None) -> list[Device]:
    """The logins a new one on this installation replaces, the last seen first, locked until the commit: only
    this user's (who just signed in, and is of one tenant), and only by installation ID, never by name."""
    if installation_id is None:
        return []
    # One login at a time per user: two at once on one installation would each miss the other's row.
    session.execute(select(User.id).where(User.id == user.id).with_for_update(key_share=True))
    return list(
        session.scalars(
            select(Device)
            .where(
                Device.user_id == user.id,
                Device.installation_id == installation_id,
                Device.revoked_at.is_(None),
            )
            .order_by(Device.last_seen_at.desc().nulls_last())
            .with_for_update(key_share=True)
        )
    )


def _refresh_grant(settings: Settings, session: Session, raw: str) -> dict[str, Any] | JSONResponse:
    # The refresh token is all the caller presents: find whose it is before the tenant is known.
    unknown = oauth_error("invalid_grant", "refresh token is unknown or expired, run tempa login", 401)
    with system_context(session, "refresh token lookup"):
        is_presented = RefreshToken.token_hash == hash_secret(raw)
        device_id = session.scalar(select(RefreshToken.device_id).where(is_presented))
        if device_id is None:
            return unknown
        # One refresh at a time per device: the lock on its row is held until this request commits, so a
        # second request with the same token (or one of its generation) reads what the first one did.
        device = session.scalar(select(Device).where(Device.id == device_id).with_for_update(key_share=True))
        if device is None:
            return oauth_error("invalid_grant", "unknown device", 401)
        token = session.scalar(select(RefreshToken).where(is_presented))
        if token is None or token.expires_at < now():
            return unknown
        owner = session.get(User, device.user_id)
        if owner is None:
            return oauth_error("invalid_grant", "the user no longer exists", 401)
    bind_tenant(session, owner.tenant_id)
    if inactive := _inactive(session, owner.tenant_id):
        # 403, not 401: the CLI keeps its login and its cached profile, and works again on reactivation.
        return inactive
    if device.revoked_at is not None:
        return oauth_error("invalid_grant", revoked_message(device), 401)
    if token.used_at is not None and not _spent_just_now(settings, session, token):
        # A rotated token came back: someone has a copy. Drop every refresh token of this device.
        session.execute(delete(RefreshToken).where(RefreshToken.device_id == device.id))
        session.commit()
        return oauth_error("invalid_grant", "refresh token was already used; run tempa login again", 401)
    # The tenant's login policy as it is now (TEMPA-067): a login it no longer allows, or no proven MFA where
    # it requires it, ends the device's login here; so does `device_days` since the device logged in.
    policy = tenant_settings.load(session, settings, owner.tenant_id).policy
    if refused := login_refusal(policy, device.login_provider, bool(device.login_mfa)):
        return oauth_error("invalid_grant", f"{refused} Run 'tempa login' again.", 401)
    ends = device_login_ends(policy, device.created_at)
    if ends is not None and ends <= now():
        return oauth_error(
            "invalid_grant",
            f"This Tempa organisation asks devices to log in again every {policy.device_days} days. "
            "Run 'tempa login'.",
            401,
        )
    if token.used_at is None:
        # Spend the device's whole generation: the presented token and any issued next to it in the grace
        # window. Whoever still holds one of those is found out when they present it after the window.
        session.execute(
            update(RefreshToken)
            .where(RefreshToken.device_id == device.id, RefreshToken.used_at.is_(None))
            .values(used_at=now())
        )
    body = _tokens(settings, session, device, owner, policy=policy, logged_in_at=device.created_at)
    session.commit()
    return body


def _spent_just_now(settings: Settings, session: Session, token: RefreshToken) -> bool:
    """A spent refresh token that still gets tokens (`TEMPA_REFRESH_GRACE_SECONDS`): it is of the device's
    last rotation, which happened within the grace window. The CLI refreshed twice at once, or gave up on a
    slow answer and never saved it. A token of an earlier rotation, or this one later, is reuse."""
    if token.used_at is None:
        return False
    last_rotation = session.scalar(
        select(func.max(RefreshToken.used_at)).where(RefreshToken.device_id == token.device_id)
    )
    grace = timedelta(seconds=settings.refresh_grace_seconds)
    return token.used_at == last_rotation and now() - token.used_at <= grace and grace > timedelta(0)


# --- device administration ------------------------------------------------------------------------------


def device_home(session: Session, tenant_id: str, user: User) -> Path:
    """Where a device sits in the tree for scoping: its owner's default team, else the tenant."""
    if user.default_node_id is not None:
        path = node_paths(session, tenant_id).get(user.default_node_id)
        if path:
            return path
    return (tenant_id,)


def device_json(device: Device, user: User, home: Path) -> dict[str, Any]:
    return {
        "id": str(device.id),
        "name": device.name,
        "user": user.email,
        "node": home[-1],
        "os": device.os,
        "cli_version": device.cli_version,
        "harness": device.harness,
        "harness_version": device.harness_version,
        "profile_version": device.profile_version,
        "cache_age_seconds": device.cache_age_seconds,
        "last_seen_at": device.last_seen_at.isoformat() if device.last_seen_at else None,
        "revoked_at": device.revoked_at.isoformat() if device.revoked_at else None,
        # The Claude account kind of the last session and the training attestation (TEMPA-132).
        "account_kind": device.account_kind,
        "account_signal": device.account_signal,
        "training_attested_at": (
            device.training_attested_at.isoformat() if device.training_attested_at else None
        ),
        "demo": is_demo(user),  # a fictional demo user (TEMPA-040)
    }


class RevokeDevice(BaseModel):
    logins: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    """More logins of the same device to end, as listed under it. Needed for the ones that are only grouped
    with it by hostname (an older CLI): the server does not end those unless the caller names them."""


@router.post("/v1/devices/{device_id}/revoke")
def revoke_device(
    device_id: uuid.UUID,
    principal: DeviceRevoker,
    session: SessionDep,
    body: RevokeDevice | None = None,
) -> dict[str, Any]:
    """Revoke a device, by the id of any of its logins: that login ends, with every other login of its user on
    the same installation and the ones named in `logins`."""
    device = session.get(Device, device_id)
    user = session.get(User, device.user_id) if device else None
    if device is None or user is None or user.tenant_id != principal.tenant_id:
        raise HTTPException(404, "no such device")
    home = device_home(session, principal.tenant_id, user)
    if not principal.can(Permission.DEVICE_REVOKE, home):
        raise HTTPException(403, "outside your part of the tree")
    revoke(session, principal, device, user, home, audit.Action.DEVICE_REVOKE, body.logins if body else ())
    return device_json(device, user, home)


def revoke(
    session: Session,
    principal: Principal,
    device: Device,
    user: User,
    home: Path,
    action: audit.Action,
    also: Sequence[uuid.UUID] = (),
) -> None:
    """End a device's logins: `device` itself, its user's other logins on the same installation, and `also`,
    which must be listed under the same device (422). Each is recorded once; a revoked one stays as it is."""
    rows = session.scalars(select(Device).where(Device.user_id == user.id)).all()
    listed = device_of(rows, device.id)
    under = listed.logins if listed else ()
    if not {login.id for login in under}.issuperset(also):
        raise HTTPException(422, "logins: not all of them are logins of this device")
    for login in under:
        same = device.installation_id is not None and login.installation_id == device.installation_id
        if login.revoked_at is not None or not (login.id == device.id or same or login.id in also):
            continue
        end_login(session, login)
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            actor=principal.actor,
            action=action,
            target=str(login.id),
            node=home,
            details={"user": user.email, "device_name": login.name},
        )
    session.commit()


def end_login(session: Session, login: Device) -> None:
    """Its access token is refused from now on and its refresh tokens are gone, so it cannot get a new one.
    The caller records and commits."""
    login.revoked_at = now()
    session.flush()  # the row first: a refresh under way holds it, and the token it adds must go too
    session.execute(delete(RefreshToken).where(RefreshToken.device_id == login.id))
