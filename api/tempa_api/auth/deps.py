"""FastAPI dependencies: authenticate the caller and check node-scoped permissions."""

import base64
import dataclasses
import json
from collections.abc import Callable
from datetime import UTC
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from tempa_api import audit, providers, ratelimit
from tempa_api.auth import mcp_oauth
from tempa_api.auth.entra import EntraVerifier, InvalidToken, entra_identity, looks_like_jwt
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.principal import Path, Permission, Principal
from tempa_api.auth.tokens import InvalidDeviceToken, is_device_token, verify_access_token
from tempa_api.auth.user_tokens import InvalidUserToken, is_user_token, verify_user_token
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Device, User
from tempa_api.db.rls import bind_tenant
from tempa_api.providers import TenantAction
from tempa_api.services import config_tokens, tenant_settings, user_sessions
from tempa_api.services.accounts import SignInConflict, member_in, sign_in
from tempa_api.services.login_policy import mfa_proven_entra
from tempa_api.services.mcp_oauth import check_grant
from tempa_api.services.memberships import not_admitted
from tempa_api.services.signin_tenant import Choose, Enter, choose_tenant, entra_email_verified
from tempa_api.services.tenant_status import TenantInactive, ensure_active
from tempa_api.services.users import group_roles_apply, principal_for, record_role_changes, sync_entra_user
from tempa_api.tenancy import (
    NoTenant,
    bootstrap_applies,
    is_operator,
    is_tenant_id,
    outside_pin,
    tenant_for_entra,
)


@lru_cache
def _verifier(tenant_id: str, audiences: tuple[str, ...], multi_tenant: bool) -> EntraVerifier:
    return EntraVerifier(tenant_id, list(audiences), multi_tenant=multi_tenant)


def get_entra_verifier(settings: SettingsDep) -> EntraVerifier | None:
    """Entra access tokens: the installation's own directory, or any organisation with
    `TEMPA_ENTRA_MULTI_TENANT` (TEMPA-061)."""
    if not settings.entra_tenant_id or not settings.entra_audiences:
        return None
    return _verifier(settings.entra_tenant_id, tuple(settings.entra_audiences), settings.entra_multi_tenant)


def unauthorized(message: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, message, headers={"WWW-Authenticate": "Bearer"})


def bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise unauthorized("missing bearer token")
    return token.strip()


def revoked_message(device: Device) -> str:
    when = device.revoked_at.astimezone(UTC).date().isoformat() if device.revoked_at else "earlier"
    return f"This device was revoked on {when}. Run 'tempa login' to connect it again."


def _device_principal(token: str, settings: Settings, session: Session) -> Principal:
    try:
        claims = verify_access_token(settings, token)
    except InvalidDeviceToken as exc:
        raise unauthorized(f"invalid device token: {exc}") from exc
    # The token is ours and verified, so its tenant is the request's: look the device up inside it. A device
    # or user of another tenant is simply not there (row-level security, TEMPA-051).
    bind_tenant(session, claims.tenant_id)
    refuse_inactive(session, claims.tenant_id)
    device = session.get(Device, claims.device_id)
    if device is None or device.user_id != claims.user_id:
        raise unauthorized("unknown device")
    if device.revoked_at is not None:
        raise unauthorized(revoked_message(device))
    user = session.get(User, claims.user_id)
    if user is None:
        raise unauthorized("unknown user")
    if user.tenant_id != claims.tenant_id:
        # The token's tenant is the request's tenant; it must be the one the device's user lives in.
        raise unauthorized("device token is for another tenant")
    # The tenant's login policy is checked when the device logs in and at every refresh (TEMPA-067).
    principal = principal_for(
        session,
        settings,
        user,
        via="device",
        device_id=device.id,
        config_roles=group_roles_apply(
            settings, device.login_provider, user.tenant_id
        ),  # TEMPA-212, TEMPA-336
    )
    return dataclasses.replace(
        principal, login_provider=device.login_provider, login_mfa=bool(device.login_mfa)
    )


def refuse_login(
    session: Session, settings: Settings, tenant_id: str, provider: str | None, mfa: bool
) -> None:
    """403 when the tenant's login policy (TEMPA-067) does not let this login in: a provider it does not
    allow, or no proven MFA where it requires it. The session is bound to `tenant_id` already."""
    refused = tenant_settings.login_refusal(session, settings, tenant_id, provider, mfa)
    if refused is not None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(refused))


def _user_principal(
    token: str, settings: Settings, session: Session, *, tenant: str | None, join: bool
) -> Principal:
    """A Tempa-issued user access token (a Google or GitHub sign-in, TEMPA-062). Like a device token it is
    ours, so its tenant is the request's: the user is looked up inside it and must still belong to the account
    the sign-in resolved. Another tenant (`X-Tempa-Tenant`, or an invite's) works as for an Entra login: the
    same account's user there, or joining by invite. Never an operator, and no role sync (there are no
    groups)."""
    try:
        claims = verify_user_token(settings, token)
    except InvalidUserToken as exc:
        raise unauthorized(f"invalid user token: {exc}") from exc
    if claims.session_id is not None:
        # Signed out (or a refresh token copy was used): the session's tokens stop at once (TEMPA-229).
        try:
            user_sessions.ensure_active(session, claims.session_id)
        except user_sessions.SessionEnded as exc:
            raise unauthorized(str(exc)) from exc
    if tenant is not None and tenant != claims.tenant_id:
        login = ProviderIdentity(
            provider=claims.provider,
            subject=claims.identity,
            email=claims.email,
            email_verified=False,
            mfa=claims.mfa,
        )
        return _switched_principal(session, settings, login, tenant, claims.tenant_id, join=join)
    bind_tenant(session, claims.tenant_id)
    refuse_inactive(session, claims.tenant_id)
    # Every request: a policy change applies within the hour of an access token at the latest (TEMPA-067).
    refuse_login(session, settings, claims.tenant_id, claims.provider, claims.mfa)
    user = session.get(User, claims.user_id)
    if user is None or user.tenant_id != claims.tenant_id or user.account_id != claims.account_id:
        raise unauthorized("unknown user")
    principal = principal_for(
        session, settings, user, config_roles=group_roles_apply(settings, claims.provider, user.tenant_id)
    )
    return dataclasses.replace(principal, login_provider=claims.provider, login_mfa=claims.mfa)


MCP_CHANNELS = frozenset({"mcp", "mcp-auth"})
"""The channels of the Tempa MCP server's own in-process calls (set only by `mcp_server.ChannelMiddleware`
when the request carries the server's internal key): its tools ("mcp") and its check of every `/mcp` request
("mcp-auth"). MCP access tokens are accepted there and nowhere else (TEMPA-092)."""


def _mcp_principal(token: str, settings: Settings, session: Session, *, tenant: str | None) -> Principal:
    """A Tempa MCP access token (TEMPA-092), only on `/mcp`: its audience is the MCP endpoint (RFC 8707), its
    tenant the request's, its grant must still stand (revocation applies at once), and its user must still
    belong to the account that consented. Bound to that one tenant: the connection moves with the
    `switch_tenant` tool (TEMPA-093), which ends this token. Never an operator or a bootstrap admin, like
    every login that is not the installation's own Entra directory."""
    if audit.current_channel.get() not in MCP_CHANNELS:
        raise unauthorized("this token is for the Tempa MCP server (/mcp) only")
    try:
        claims = mcp_oauth.verify_access_token(settings, token)
    except mcp_oauth.InvalidMcpToken as exc:
        raise unauthorized(f"invalid MCP token: {exc}") from exc
    if tenant is not None and tenant != claims.tenant_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"This MCP connection is signed in to tenant {claims.tenant_id}, not {tenant}. Use the "
            "switch_tenant tool, or connect again and choose that tenant.",
        )
    bind_tenant(session, claims.tenant_id)
    refuse_inactive(session, claims.tenant_id)
    # The grant: not revoked, within its lifetime, and its login still allowed by the tenant's login policy
    # (TEMPA-067: 403, as for a web sign-in's request).
    grant = check_grant(session, settings, claims)
    if grant.forbidden:
        raise HTTPException(status.HTTP_403_FORBIDDEN, grant.reason)
    if not grant.ok or grant.grant is None:
        raise unauthorized(grant.reason)
    user = session.get(User, claims.user_id)
    if user is None or user.tenant_id != claims.tenant_id or user.account_id != claims.account_id:
        raise unauthorized("unknown user")
    principal = principal_for(
        session,
        settings,
        user,
        config_roles=group_roles_apply(settings, grant.grant.provider, user.tenant_id),
    )
    return dataclasses.replace(
        principal, login_provider=grant.grant.provider, login_mfa=grant.grant.login_mfa
    )


def _config_token_principal(token: str, session: Session, *, tenant: str | None) -> Principal:
    """A config token for CI (TEMPA-083): the tenant it names, looked up inside that tenant (row-level
    security), never another tenant and never on the MCP server. Its principal may only read, draft and
    publish the config (`principal.TOKEN_ROLES`)."""
    if audit.current_channel.get() in MCP_CHANNELS:
        raise unauthorized("a config token is for the config API, not the Tempa MCP server")
    owner = config_tokens.tenant_of(token)
    if owner is None:
        raise unauthorized("invalid config token: unknown, revoked or expired")
    if tenant is not None and tenant != owner:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, f"This config token is for tenant {owner}, not {tenant}."
        )
    bind_tenant(session, owner)
    refuse_inactive(session, owner)
    try:
        principal = config_tokens.principal(session, owner, token)
    except config_tokens.TokenError as exc:
        raise unauthorized(exc.message) from None
    session.commit()  # its last use
    return principal


TENANT_HEADER = "X-Tempa-Tenant"
"""The tenant a request asks to work in (TEMPA-066). Optional: without it a request works in the tenant its
login belongs to. tempa-web sends the tenant the person chose in its switcher; MCP clients may send it too."""


def requested_tenant(request: Request) -> str | None:
    """The `X-Tempa-Tenant` header, or None; 400 for something that cannot be a tenant id."""
    value = request.headers.get(TENANT_HEADER, "").strip()
    if not value:
        return None
    if not is_tenant_id(value):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{TENANT_HEADER} is not a tenant id")
    return value


def not_a_member(tenant_id: str) -> HTTPException:
    return HTTPException(
        status.HTTP_403_FORBIDDEN,
        f"You are not a member of tenant {tenant_id}. Ask one of its admins for an invite.",
    )


Verifier = Annotated[EntraVerifier | None, Depends(get_entra_verifier)]


def get_principal(
    request: Request, settings: SettingsDep, session: SessionDep, verifier: Verifier
) -> Principal:
    """Device tokens (the CLI), Entra access tokens (tempa-web and admin tools), Tempa user access tokens
    (tempa-web after a Google or GitHub sign-in, TEMPA-062) or, on the MCP server's own calls only, MCP access
    tokens (TEMPA-092).

    Binds the request's database session to the caller's tenant (`rls.bind_tenant`): from here on every
    transaction of the request sees that tenant's rows only. The tenant is the login's own, or the one the
    request names in `X-Tempa-Tenant` when the person's account has a user there (TEMPA-066; 403 otherwise).

    A call the Tempa MCP server makes for one of its tools (channel "mcp", set only by the server itself)
    counts against the tenant's `mcp` rate limit (TEMPA-056): every tool runs as exactly one such call.
    """
    principal = authenticate(request, settings, session, verifier, tenant=requested_tenant(request))
    if audit.current_channel.get() == "mcp":
        ratelimit.enforce_tenant(request, session, settings, "mcp", tenant=principal.tenant_id, device=None)
    return principal


def authenticate(
    request: Request,
    settings: Settings,
    session: Session,
    verifier: EntraVerifier | None,
    *,
    tenant: str | None = None,
    join: bool = False,
    allow_pending: bool = False,
) -> Principal:
    """The caller, working in `tenant` when given, else in the tenant their login belongs to.

    Someone not admitted to the tenant yet (TEMPA-216: a domain join waiting for approval, an invite link they
    have not accepted) is refused with 403 and why, except where `allow_pending` (accepting an invite).

    Switching (TEMPA-066) never trusts the request: the account behind the verified login must have a user in
    `tenant` (403 otherwise), and only then is the session bound to it. `join` is for accepting an invite
    whose token selected `tenant`: the person may not be a member yet, so sign-in creates or links their user
    there (`sign_in`). A device token is bound to the one tenant it was issued for: another tenant is 403.

    A dedicated installation (TEMPA-059) works in its pinned tenant only: a request that names another tenant
    is 403 before anything is looked up, and so is a login that belongs to another one.
    """
    refuse_outside_pin(settings, tenant)
    principal = _authenticate(request, settings, session, verifier, tenant=tenant, join=join)
    refuse_outside_pin(settings, principal.tenant_id)
    if not allow_pending and principal.via != "config_token":
        user = session.get(User, principal.user_id)
        refused = not_admitted(session, user) if user is not None else None
        if refused is not None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, refused.message)
    return principal


def shared_installation_only(settings: SettingsDep) -> None:
    """404 where the tenant lifecycle (TEMPA-321) creates no tenants, for what only several tenants have:
    creating tenants, partner tenants and their clients, directory requests, signup allowances. Community runs
    one tenant; with the cloud provider a dedicated installation (TEMPA-059) does. Use as a route or router
    dependency."""
    tenant_action_allowed(settings, "create")


def tenant_action_allowed(settings: Settings, action: TenantAction) -> None:
    """404 when this installation's tenant lifecycle (TEMPA-321) has no such action."""
    refusal = providers.active().tenants.refusal(settings, action)
    if refusal is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, refusal)


def refuse_outside_pin(settings: Settings, tenant: str | None) -> None:
    """403 for another tenant than a dedicated installation's pinned one (TEMPA-059)."""
    refused = outside_pin(settings, tenant)
    if refused is not None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, refused)


def _authenticate(
    request: Request,
    settings: Settings,
    session: Session,
    verifier: EntraVerifier | None,
    *,
    tenant: str | None,
    join: bool,
) -> Principal:
    token = bearer_token(request)
    if config_tokens.is_config_token(token):
        return _config_token_principal(token, session, tenant=tenant)
    if not looks_like_jwt(token):
        raise unauthorized("unknown token type")
    if is_device_token(settings, token):
        principal = _device_principal(token, settings, session)
        if tenant is not None and tenant != principal.tenant_id:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"This device is logged in to tenant {principal.tenant_id}, not {tenant}. "
                f"Run 'tempa login --tenant {tenant}'.",
            )
        return principal
    if is_user_token(settings, token):
        return _user_principal(token, settings, session, tenant=tenant, join=join)
    if mcp_oauth.is_mcp_token(settings, token):
        return _mcp_principal(token, settings, session, tenant=tenant)
    if verifier is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Entra ID login is not configured")
    try:
        claims = verifier.verify(token)
    except InvalidToken as exc:
        raise unauthorized(f"invalid token: {exc}") from exc
    unassigned: NoTenant | None = None
    try:
        own: str | None = tenant_for_entra(session, settings, claims.tenant_id)
    except NoTenant as exc:
        if tenant is None and exc.ambiguous:
            raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc  # misconfigured: never guess
        own, unassigned = None, exc  # the person may be a member elsewhere (or join)
    if tenant is None:
        refuse_outside_pin(settings, own)  # before the user is created or synced there (TEMPA-059)
    verified = entra_email_verified(session, claims, directory_tenant=own)
    mfa = mfa_proven_entra(claims.auth_methods, claims.auth_contexts, settings.entra_mfa_auth_contexts)
    if own is not None and (tenant is None or tenant == own):
        bind_tenant(session, own)  # the rest of the request sees this tenant only
        refuse_inactive(session, own)
        refuse_login(session, settings, own, "entra", mfa)  # before anything is created (TEMPA-067)
        try:
            user, changes = sync_entra_user(session, own, claims, email_verified=verified)
        except SignInConflict as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        record_role_changes(session, user, changes)
        session.commit()
        bootstrap = bootstrap_applies(settings, tenant_id=own, directory=claims.tenant_id)
        principal = principal_for(session, settings, user, groups=claims.groups, bootstrap=bootstrap)
        operator = is_operator(settings, tenant_id=own, directory=claims.tenant_id, email=user.email)
        # One phished password must not reach every tenant (TEMPA-173): an operator proves MFA.
        refused = OPERATOR_MFA_REFUSAL if operator and settings.operator_mfa_required() and not mfa else None
        return dataclasses.replace(
            principal,
            operator=operator and refused is None,
            operator_refused=refused,
            auth_contexts=claims.auth_contexts,
            login_provider="entra",
            login_mfa=mfa,
        )
    login = entra_identity(claims, email_verified=verified, mfa=mfa)
    if tenant is None:
        assert unassigned is not None
        tenant, join = unassigned_tenant(session, login, unassigned), True
        refuse_outside_pin(settings, tenant)
    return _switched_principal(session, settings, login, tenant, own, join=join)


def unassigned_tenant(session: Session, login: ProviderIdentity, unassigned: NoTenant) -> str:
    """The tenant a sign-in from an Entra directory no tenant claims works in, when the request names none
    (TEMPA-061, Microsoft for any organisation): chosen like a Google or GitHub login's
    (`signin_tenant.choose_tenant`: the account's memberships, else the tenant whose verified domain the
    login's verified e-mail may join). Several memberships: the first active one; the person switches with
    `X-Tempa-Tenant` (tempa-web's switcher). None: 403, and nothing is created. Never a new tenant, and the
    directory stays unassigned (operators assign directories)."""
    choice = choose_tenant(session, login)
    if isinstance(choice, Enter):
        return choice.tenant_id
    if isinstance(choice, Choose):
        active = [t for t in choice.tenants if t.status == "active"]
        return (active or list(choice.tenants))[0].tenant_id
    raise HTTPException(status.HTTP_403_FORBIDDEN, f"{unassigned} {choice.message}")


def refuse_inactive(session: Session, tenant_id: str) -> None:
    """403 for every request of a suspended tenant, or of one being deleted (TEMPA-055)."""
    try:
        ensure_active(session, tenant_id)
    except TenantInactive as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc


def _switched_principal(
    session: Session, settings: Settings, login: ProviderIdentity, tenant: str, own: str | None, *, join: bool
) -> Principal:
    """The person in another of their tenants. Their directory's groups are not that tenant's: the roles there
    are the ones granted in Tempa (or by an accepted invite), and the config/Entra sync does not run. A
    suspended tenant (or one being deleted) cannot be switched into or joined: 403 with its message
    (TEMPA-055). Never an operator: that flag is for a sign-in to the home tenant from its own directory."""
    user = member_in(session, tenant, login=login)
    if user is None and not join:
        raise not_a_member(tenant)
    bind_tenant(session, tenant)
    refuse_inactive(session, tenant)  # before anything is created there
    # That tenant's login policy, also for joining it by invite (TEMPA-067).
    refuse_login(session, settings, tenant, login.provider, login.mfa)
    if user is None:
        try:
            # Creates or links the user in the invite's tenant; pending until a role admits them (TEMPA-216).
            user = sign_in(session, login, tenant, admitted=False).user
        except SignInConflict as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        session.commit()
    principal = principal_for(
        session, settings, user, signin_tenant=own, config_roles=login.provider == "entra"
    )
    principal = dataclasses.replace(principal, login_provider=login.provider, login_mfa=login.mfa)
    # A login whose directory has no tenant (TEMPA-113) has no tenant of its own: `signin_tenant` stays None,
    # so tempa-web keeps naming the tenant on every request instead of falling back to "the login's own".
    return principal if own is not None else dataclasses.replace(principal, signin_tenant=None)


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def rate_limited(name: ratelimit.TenantLimit) -> Callable[[Request, Principal, Settings, Session], None]:
    """Counts the request against the caller's tenant's `name` limit (and its device's, for decide and
    profile); 429 with Retry-After when it does not fit (TEMPA-056). Use as a route dependency."""

    def dependency(
        request: Request, principal: PrincipalDep, settings: SettingsDep, session: SessionDep
    ) -> None:
        device = str(principal.device_id) if principal.device_id is not None else None
        ratelimit.enforce_tenant(request, session, settings, name, tenant=principal.tenant_id, device=device)

    return dependency


def forbidden(message: str = "outside your part of the tree") -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, message)


OPERATOR_MFA_REFUSAL = (
    "Operator actions need a sign-in with multi-factor authentication, and this Microsoft sign-in did not "
    "prove one (no 'mfa' in its amr claim, no trusted authentication context). Sign out, then sign in again "
    "with your second factor."
)


def require_operator(principal: PrincipalDep) -> Principal:
    """The installation's operators only (TEMPA-055): everyone else, tenant owners included, gets 403. An
    operator whose sign-in did not prove MFA (TEMPA-173) gets 403 with the fix."""
    if principal.operator_refused is not None:
        raise forbidden(principal.operator_refused)
    if not principal.operator:
        raise forbidden("only the installation's operators may do this")
    return principal


OperatorDep = Annotated[Principal, Depends(require_operator)]


def step_up_challenge(context: str) -> str:
    """The `WWW-Authenticate` claims challenge asking Entra for authentication context `context` (Microsoft's
    "claims challenge" for Conditional Access authentication contexts)."""
    claims = {"access_token": {"acrs": {"essential": True, "value": context}}}
    encoded = base64.b64encode(json.dumps(claims, separators=(",", ":")).encode()).decode()
    return f'Bearer error="insufficient_claims", claims="{encoded}"'


def require_operator_step_up(operator: OperatorDep, settings: SettingsDep) -> Principal:
    """Deleting or exporting a tenant (TEMPA-173): with `TEMPA_OPERATOR_STEP_UP_AUTH_CONTEXT` set, the sign-in
    must also have satisfied that authentication context (a step-up with a fresh second factor). 403 rather
    than 401: the sign-in itself is valid, and tempa-web reads 401 as signed out."""
    context = settings.operator_step_up_auth_context
    if context is None or context in operator.auth_contexts:
        return operator
    raise HTTPException(
        status.HTTP_403_FORBIDDEN,
        f"Deleting or exporting a tenant needs a step-up sign-in (Entra authentication context {context}). "
        f"Sign out, then sign in again at /login?step_up={context} and confirm with your second factor.",
        headers={"WWW-Authenticate": step_up_challenge(context)},
    )


StepUpOperatorDep = Annotated[Principal, Depends(require_operator_step_up)]


def device_withheld(permission: Permission) -> HTTPException:
    """403 for a device token on what only a browser sign-in may do (TEMPA-238), saying where to do it."""
    return forbidden(
        f"A device login (tempa login) cannot use {permission}: do this in Tempa in your browser, signed in "
        "with your own account."
    )


def check(principal: Principal, permission: Permission, path: Path) -> None:
    if principal.withheld(permission):
        raise device_withheld(permission)
    if not principal.can(permission, path):
        raise forbidden()


def require_any(permission: Permission) -> Callable[[Principal], Principal]:
    """The caller must hold the permission somewhere; endpoints then filter or check per node."""

    def dependency(principal: PrincipalDep) -> Principal:
        if principal.withheld(permission):
            raise device_withheld(permission)
        if not principal.scopes(permission):
            raise forbidden(f"you need {permission} on some node")
        return principal

    return dependency
