"""E-mail sign-in for tempa-web and the device page (TEMPA-063): a one-time link and code by mail.

The fourth login in the TEMPA-062 framework (`routes/signin.py`): the same pending sign-in cookie, tenant
choice, `sign_in` and finish (a login code for tempa-web, the device approval for the device page). Only the
proof differs: instead of a provider's callback, the person shows they own the mailbox
(`auth/email_login.py`).

1. **Ask** `POST /v1/auth/email/start` with the form field `email`, and in the query what a provider start
   takes (tempa-web's `state` and `code_challenge`, optional `tenant` and `invite`; or the device page's
   `device`). `GET` shows the address form for the same query. The answer is always the same page ("If the
   address can sign in, a link and code are on their way") with a field for the code; a mail is only sent
   when the address can reach a tenant (`choose_tenant` finds one: a membership, an invite, a domain join), in
   the background, so the answer takes as long either way. The pending sign-in, with the request's id, goes
   into the signed cookie for 15 minutes.
2. **Prove** `GET /v1/auth/email/callback?token=` (the link, in the same browser) or
   `POST /v1/auth/email/code` (the code, typed into that page). Then the tenant is chosen and the sign-in
   finishes as for Google.

Off (404, not listed) unless `Settings.email_login_on()`: SMTP, or the console in development with
`TEMPA_EMAIL_LOGIN_DEV`. Rate limits (TEMPA-056): requests per client address and per e-mail address, codes
and links per client address and codes per e-mail address; besides the database's lockout per request and per
address (`auth/email_login.py`).
"""

import html
import logging
from collections import Counter
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from tempa_api import ratelimit
from tempa_api.auth import email_login
from tempa_api.auth.user_tokens import encode_state
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.mail import MailError, MailTransport, MailTransportDep, OutgoingMail
from tempa_api.providers import signup_open
from tempa_api.routes.device import page
from tempa_api.routes.signin import (
    COOKIE_PATH,
    STATE_COOKIE,
    _read_state,
    continue_sign_in,
    new_pending,
    unbound_device,
)
from tempa_api.services.signin_tenant import Refused, choose_tenant

log = logging.getLogger(__name__)

OUTCOMES: Counter[str] = Counter()
"""Requests per outcome since the process started (`sent`, `unreachable`): logged instead of addresses."""
COOKIE_SECONDS = email_login.TTL_SECONDS + 5 * 60
"""The sign-in cookie outlives the link a little, so a link used at minute 14 still finds it."""


def email_login_on(settings: SettingsDep) -> None:
    """Every e-mail sign-in route: 404 unless the e-mail sign-in is offered."""
    if not settings.email_login_on():
        raise HTTPException(404, "Not Found")


router = APIRouter(tags=["sign-in"], dependencies=[Depends(email_login_on)])


def _cross_site(request: Request) -> HTMLResponse | None:
    """The forms post from Tempa's own pages only (tempa-web's login page, through its 307, or the device
    page). Another site making a browser ask for a link would bind that browser to the request: the person who
    then clicks the mailed link would sign in there, or approve the other site's device. Browsers say where a
    request comes from in `Sec-Fetch-Site`, across redirects; one without it is let through. The link itself
    is a cross-site navigation from the mail (webmail) and is not checked."""
    if request.headers.get("sec-fetch-site", "").lower() != "cross-site":
        return None
    return page("Sign-in refused", "<p>Start the sign-in on Tempa's own sign-in page.</p>", 403)


def _too_many(refusal: ratelimit.Refusal | None) -> HTMLResponse | None:
    if refusal is None:
        return None
    response = page(
        "Too many requests",
        f"<p>Too many sign-in attempts. Try again in {refusal.retry_after} seconds.</p>",
        429,
    )
    response.headers["Retry-After"] = str(refusal.retry_after)
    return response


def _set_cookie(response: Response, settings: Settings, pending: dict[str, Any]) -> Response:
    response.set_cookie(
        STATE_COOKIE,
        encode_state(settings, pending, ttl=COOKIE_SECONDS),
        max_age=COOKIE_SECONDS,
        path=COOKIE_PATH,
        secure=settings.public_url.startswith("https://"),
        httponly=True,
        samesite="lax",
    )
    return response


def _restart(pending: dict[str, Any] | None, settings: Settings) -> str:
    if pending is not None and pending.get("flow") == "device":
        return "<p>Run <code>tempa login</code> again to start over.</p>"
    if pending is not None and pending.get("flow") == "mcp":
        return "<p>Start connecting again from your application.</p>"
    login = html.escape(f"{settings.web_url.rstrip('/')}/login")
    return f'<p><a href="{login}">Back to the sign-in page</a></p>'


def address_form(query: str, error: str | None = None, value: str = "") -> str:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    action = html.escape(f"/v1/auth/email/start?{query}")
    return (
        f"{err}<p>Enter your e-mail address. Tempa sends you a link and a code to sign in with.</p>"
        f'<form method="post" action="{action}"><input class="addr" type="email" name="email" '
        f'value="{html.escape(value)}" placeholder="you@company.com" autocomplete="email" autofocus required>'
        '<button type="submit" class="provider">E-mail me a sign-in link</button></form>'
    )


def code_form(address: str, error: str | None = None) -> str:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return (
        f"{err}<p>If <strong>{html.escape(address)}</strong> can sign in to Tempa, a link and a code are on "
        "their way. The link works in this browser for 15 minutes.</p>"
        "<p>Reading the mail on another device? Enter the 6-digit code here.</p>"
        '<form method="post" action="/v1/auth/email/code"><input name="code" inputmode="numeric" '
        'pattern="[0-9 -]{6,8}" maxlength="8" placeholder="123456" autocomplete="one-time-code" required>'
        '<button type="submit">Sign in</button></form>'
    )


def _query(
    state: str | None,
    code_challenge: str | None,
    tenant: str | None,
    invite: str | None,
    device: str | None,
    mcp: str | None = None,
    signup: str | None = None,
) -> str:
    values = {"state": state, "code_challenge": code_challenge, "tenant": tenant, "invite": invite}
    values |= {"device": device, "mcp": mcp, "signup": signup}
    return urlencode({k: v for k, v in values.items() if v is not None})


StateQ = Annotated[str | None, Query(max_length=128)]
ChallengeQ = Annotated[str | None, Query(max_length=64)]
TenantQ = Annotated[str | None, Query(max_length=64)]
InviteQ = Annotated[str | None, Query(max_length=200)]
DeviceQ = Annotated[str | None, Query(max_length=16)]
McpQ = Annotated[str | None, Query(max_length=4096)]
SignupQ = Annotated[str | None, Query(max_length=1)]
"""`1`: the person came to sign up (TEMPA-105)."""


@router.get("/v1/auth/email/start", response_model=None)
def start_form(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    state: StateQ = None,
    code_challenge: ChallengeQ = None,
    tenant: TenantQ = None,
    invite: InviteQ = None,
    device: DeviceQ = None,
    mcp: McpQ = None,
    signup: SignupQ = None,
) -> HTMLResponse:
    """The address form, for the same start as a provider's."""
    if refused := _too_many(ratelimit.ip_refusal(request, settings, "signin")):
        return refused
    pending = new_pending(
        session, "email", state, code_challenge, tenant, invite, device, mcp=mcp, settings=settings
    )
    if isinstance(pending, HTMLResponse):
        return pending
    query = _query(state, code_challenge, tenant, invite, device, mcp, signup)
    return page("Sign in with e-mail", address_form(query))


@router.post("/v1/auth/email/start", response_model=None)
def start(
    request: Request,
    background: BackgroundTasks,
    settings: SettingsDep,
    session: SessionDep,
    transport: MailTransportDep,
    email: Annotated[str, Form(max_length=320)] = "",
    state: StateQ = None,
    code_challenge: ChallengeQ = None,
    tenant: TenantQ = None,
    invite: InviteQ = None,
    device: DeviceQ = None,
    mcp: McpQ = None,
    signup: SignupQ = None,
) -> Response:
    """Ask for a link and code. The same answer whether or not the address can sign in."""
    if refused := _cross_site(request) or _too_many(ratelimit.ip_refusal(request, settings, "email_request")):
        return refused
    pending = new_pending(
        session,
        "email",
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
    if refused := unbound_device(request, settings, pending):  # TEMPA-211
        return refused
    address = email_login.normalise(email)
    if address is None:
        query = _query(state, code_challenge, tenant, invite, device, mcp, signup)
        error = "That is not an e-mail address."
        return page("Sign in with e-mail", address_form(query, error, email[:320]), 400)
    if refused := _too_many(ratelimit.address_refusal(request, settings, "email_request", address)):
        return refused
    choice = choose_tenant(
        session,
        email_login.identity(address),
        requested=pending.get("tenant"),
        invited=pending.get("invited"),
    )
    # Someone signing up (TEMPA-105) has no tenant yet: the mail is what proves the address.
    signing_up = bool(pending.get("signup")) and signup_open(settings)
    deliver = transport is not None and (signing_up or not isinstance(choice, Refused))
    issued = email_login.issue(session, settings, address, deliver=deliver)
    OUTCOMES["sent" if deliver else "unreachable"] += 1
    log.info(
        "e-mail sign-in requested: %s (since start: sent=%d unreachable=%d)",
        "mail queued" if deliver else "no tenant reachable, no mail",
        OUTCOMES["sent"],
        OUTCOMES["unreachable"],
    )
    if deliver and transport is not None:
        background.add_task(_deliver, transport, sign_in_mail(settings, pending, address, issued), settings)
    pending |= {"email_login": str(issued.id), "address": address}
    return _set_cookie(page("Check your e-mail", code_form(address)), settings, pending)


def sign_in_mail(
    settings: Settings, pending: dict[str, Any], address: str, issued: email_login.Issued
) -> OutgoingMail:
    link = f"{settings.public_url.rstrip('/')}/v1/auth/email/callback?{urlencode({'token': issued.token})}"
    purposes = {
        "device": "connect a device to Tempa (tempa login)",
        "mcp": "connect an application to Tempa (MCP)",
    }
    purpose = purposes.get(str(pending.get("flow")), "sign in to Tempa")
    until = issued.expires_at.strftime("%H:%M")
    return OutgoingMail(
        to=address,
        subject="Your Tempa sign-in link",
        body=(
            f"Someone, hopefully you, asked to {purpose} with this address.\n\n"
            f"Sign in with this link, in the browser where you asked for it:\n{link}\n\n"
            f"Or enter this code on that page: {issued.code}\n\n"
            f"The link and the code work once, until {until} UTC.\n\n"
            "Did not ask for this? Ignore this mail: nobody can sign in without the link or the code. Never "
            "share the code with anyone, also not with someone who says they are from Tempa.\n"
        ),
    )


def _deliver(transport: MailTransport, mail: OutgoingMail, settings: Settings) -> None:
    """After the answer is sent: a failure is logged without the address, the person just asks again."""
    try:
        transport.send(mail, settings.mail_from)
    except MailError as exc:
        log.warning("e-mail sign-in: the mail could not be sent: %s", exc)


def _email_pending(request: Request, settings: Settings) -> dict[str, Any] | None:
    pending = _read_state(request, settings)
    if pending is None or pending.get("provider") != "email" or "email_login" not in pending:
        return None
    return pending


def _proven(pending: dict[str, Any]) -> dict[str, Any]:
    """The pending sign-in without the request's details, for the tenant choice and finish."""
    return {k: v for k, v in pending.items() if k not in ("email_login", "address")}


@router.post("/v1/auth/email/code", response_model=None)
def enter_code(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    code: Annotated[str, Form(max_length=16)],
) -> Response:
    """The code from the mail, typed into the page of the browser that asked."""
    if refused := _cross_site(request) or _too_many(ratelimit.ip_refusal(request, settings, "email_code")):
        return refused
    pending = _email_pending(request, settings)
    if pending is None:
        return page(
            "Sign-in failed", f"<p>{html.escape(email_login.EXPIRED)}</p>{_restart(None, settings)}", 400
        )
    address = str(pending.get("address", ""))
    if refused := _too_many(ratelimit.address_refusal(request, settings, "email_code", address)):
        return refused
    try:
        proven = email_login.redeem_code(session, settings, str(pending["email_login"]), code)
    except email_login.WrongCode as exc:
        return page("Check your e-mail", code_form(address, str(exc)), 400)
    except email_login.Refused as exc:
        return page("Sign-in failed", f"<p>{html.escape(str(exc))}</p>{_restart(pending, settings)}", 400)
    log.info("e-mail sign-in: code accepted")
    return continue_sign_in(session, settings, _proven(pending), email_login.identity(proven))


@router.get("/v1/auth/email/callback", response_model=None)
def callback(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    token: Annotated[str, Query(max_length=128)] = "",
) -> Response:
    """The link from the mail. Signs in only in the browser that asked; elsewhere it stays valid."""
    if refused := _too_many(ratelimit.ip_refusal(request, settings, "email_code")):
        return refused
    pending = _email_pending(request, settings)
    request_id = str(pending["email_login"]) if pending is not None else None
    try:
        proven = email_login.redeem_link(session, token, request_id)
    except email_login.OtherBrowser as exc:
        return page("Open the link where you asked for it", f"<p>{html.escape(str(exc))}</p>", 400)
    except email_login.Refused as exc:
        return page("Sign-in failed", f"<p>{html.escape(str(exc))}</p>{_restart(pending, settings)}", 400)
    assert pending is not None  # a link only signs in with its own browser's cookie
    log.info("e-mail sign-in: link accepted")
    return continue_sign_in(session, settings, _proven(pending), email_login.identity(proven))
